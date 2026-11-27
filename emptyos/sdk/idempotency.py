"""Do a request once, however many times it is sent.

A phone that is offline keeps what the user entered and sends it later; a slow network loses
the answer and the phone sends again. Either way the same request can arrive twice, and a
route that adds something would add it twice.

A route declared ``@web_route("POST", ..., idempotent=True)`` is protected here: the caller
sends an ``Idempotency-Key`` header, and a second request with the same key gets the first
one's answer back without the route running again. A request without the header runs as it
always did.

"The same request" means the same key sent to the same address (path and query, as sent, not
the route's pattern) with the same body, against the same vault. The same key with a
different body is refused, since replaying an answer for a request the caller did not make
would be a lie.

What is remembered: the answer of a request that succeeded. An answer carrying ``"error"``,
a response that is not plain JSON, or an exception is not remembered, because nothing was
done and the caller may send the same key again once the cause is fixed.

The ledger is one JSON file per app under ``data/idempotency/``, so a repeat that arrives
after the daemon restarted is still recognised. It holds the answers themselves, which for a
route that echoes what was added means a copy of that text outside the vault; entries are
dropped after ``KEEP_DAYS``.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from emptyos.runtime.atomic_io import atomic_write_text

HEADER = "Idempotency-Key"
KEEP_DAYS = 14
MAX_ENTRIES = 2000
# The body is read whole to bind the key to it; a route that takes more than this is not one
# a queued form should be sending.
MAX_BODY_BYTES = 1024 * 1024

_KEY = re.compile(r"^[A-Za-z0-9_-]{8,128}$")


def valid_key(raw: str | None) -> str | None:
    """The key as sent when it is one, else None. Anything else is not trusted as a key."""
    if not isinstance(raw, str):
        return None
    return raw if raw.isascii() and _KEY.fullmatch(raw) else None


def body_digest(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


class Refused(Exception):
    """The request cannot be handled as asked. ``status`` is the HTTP status to answer with.

    Refusals are errors on the wire, not 200s: a caller that reads only the status must not
    take one for the thing having been done.
    """

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class _KeyReused(Exception):
    """The key was used before with a different request."""


class Ledger:
    """What one app's protected routes have already answered, by key.

    ``scope`` names what the answers are about (the vault). A ledger file that outlives a
    change of vault does not answer for the new one.
    """

    def __init__(self, path: Path, *, scope: str = "", now: Callable[[], float] = time.time) -> None:
        self.path = path
        self.scope = scope
        self._now = now
        self._entries: dict[str, dict] | None = None
        # slot -> [lock, how many requests hold or wait for it]
        self._locks: dict[str, list] = {}
        self._file_lock = asyncio.Lock()

    def _read(self) -> dict[str, dict]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            # No ledger yet, or an unreadable one: start empty. A request repeated across
            # that loss runs again, which is the behaviour without this module.
            return {}
        if not isinstance(raw, dict):
            return {}
        return {k: v for k, v in raw.items() if isinstance(k, str) and isinstance(v, dict)}

    async def _load(self) -> dict[str, dict]:
        if self._entries is None:
            loaded = await asyncio.to_thread(self._read)
            if self._entries is None:  # another request may have loaded it meanwhile
                self._entries = loaded
        return self._entries

    def _prune(self, entries: dict[str, dict]) -> None:
        cutoff = self._now() - KEEP_DAYS * 86400
        for key in [k for k, v in entries.items() if not isinstance(v.get("at"), (int, float)) or v["at"] < cutoff]:
            del entries[key]
        if len(entries) > MAX_ENTRIES:
            for key in sorted(entries, key=lambda k: entries[k]["at"])[: len(entries) - MAX_ENTRIES]:
                del entries[key]

    def _slot(self, address: str, key: str) -> str:
        # A key means something only for the address it was sent to, in the vault it was sent about.
        return f"{self.scope}\n{address}\n{key}"

    async def recall(self, address: str, key: str, digest: str) -> Any | None:
        """The remembered answer, or None. Raises for the same key with a different body."""
        entry = (await self._load()).get(self._slot(address, key))
        if entry is None:
            return None
        if entry.get("body") != digest:
            raise _KeyReused(key)
        return entry.get("answer")

    async def remember(self, address: str, key: str, digest: str, answer: Any) -> None:
        async with self._file_lock:
            entries = await self._load()
            entries[self._slot(address, key)] = {"at": self._now(), "body": digest, "answer": answer}
            self._prune(entries)
            # Serialised and written off the event loop: the file holds every remembered answer.
            await asyncio.to_thread(self._write, dict(entries))

    def _write(self, entries: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(self.path, json.dumps(entries, ensure_ascii=False))

    def claim(self, address: str, key: str) -> asyncio.Lock:
        """The lock for one key, counted: it is kept for as long as any request holds or waits
        for it, so a third request can never be handed a second lock for the same key."""
        slot = self._slot(address, key)
        held = self._locks.get(slot)
        if held is None:
            held = self._locks[slot] = [asyncio.Lock(), 0]
        held[1] += 1
        return held[0]

    def unclaim(self, address: str, key: str) -> None:
        slot = self._slot(address, key)
        held = self._locks.get(slot)
        if held is None:
            return
        held[1] -= 1
        if held[1] <= 0:
            del self._locks[slot]


def is_failure(answer: Any) -> bool:
    """An in-band failure: the route says it did not do the thing."""
    return isinstance(answer, dict) and "error" in answer


async def once(
    ledger: Ledger,
    address: str,
    raw_key: str | None,
    body: bytes,
    run: Callable[[], Awaitable[Any]],
) -> tuple[Any, bool]:
    """Run ``run`` unless this key already has an answer. Returns ``(answer, replayed)``.

    No header means no protection asked for. A header that is not a usable key raises
    :class:`Refused`: a caller that sent one believes it is protected, and must not be told
    so falsely.
    """
    if raw_key is None:
        return await run(), False
    key = valid_key(raw_key)
    if key is None:
        raise Refused(400, f"{HEADER} must be 8 to 128 letters, digits, '-' or '_'")
    if len(body) > MAX_BODY_BYTES:
        raise Refused(413, f"a request sent with {HEADER} may not exceed {MAX_BODY_BYTES} bytes")
    digest = body_digest(body)
    lock = ledger.claim(address, key)
    try:
        async with lock:
            try:
                known = await ledger.recall(address, key, digest)
            except _KeyReused:
                raise Refused(409, f"this {HEADER} was already used for a different request") from None
            if known is not None:
                return known, True
            answer = await run()
            # Only a plain JSON answer can be given back later; anything else (a file, a
            # stream, an error response) is passed on and the request is not remembered.
            if isinstance(answer, (dict, list)) and not is_failure(answer):
                await ledger.remember(address, key, digest, answer)
            return answer, False
    finally:
        ledger.unclaim(address, key)
