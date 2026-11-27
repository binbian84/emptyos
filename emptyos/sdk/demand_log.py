"""Demand log — append-only record of low/empty-confidence retrievals.

Inspired by Raj Navakoti's Demand-Driven Context talk
(2026-05-05 Raj Navakoti - Demand-driven context.md): every agent failure
is data. When BaseApp.search() or BaseApp.vault_query() comes back empty,
or self.think(with_confidence=True) self-rates below threshold, we append
one line here. A periodic classifier over the log buckets entries into
clean / stale / duplicated / missing / tribal and feeds the journal as
#vault-gap tasks.

JSONL on purpose — grep-able, tail-able, no schema migration cost. SQLite
earns its keep when we need indexed queries; the log is append-mostly,
scan-rarely.

Bounded. Every empty vault query appends a row, so the log grew without
limit: 40.5 MB and 257k rows by 2026-11-28, 95% of them `vault_query`, and
`summarize` (run by every integrity audit) parsed all of it. Past MAX_BYTES
the oldest rows are dropped until the rows fill at most half of it (the
rollup line comes on top). Two things survive a trim:

- every demand row (one that names `missing` items, or any
  `unmet_dependency`), since those are what `top_missing` and
  `recent_unmet_dependencies` are built from, and
- the all-time counts: dropped rows are added to a rollup kept as the first
  line, `{"_rollup": {...}}`, which `summarize` adds back. One file, so a
  trim is a single atomic replace: a crash leaves the old file or the new
  one, never a log whose rollup and rows disagree.

A trim writes only after reading the whole file. A garbled line (a torn
write, a run of NUL bytes) is skipped like any malformed line, but a read
that fails partway leaves the file untouched, because writing what was read
so far would delete every row after the failure.

File: {data_dir}/demand_log.jsonl
"""

from __future__ import annotations

import json
import threading
from collections import Counter
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from emptyos.runtime.atomic_io import atomic_write_text
from emptyos.sdk.utils import now_iso

LOG_FILENAME = "demand_log.jsonl"

# Trim past this size, down to half of it. At ~157 bytes a row (measured on
# the live log, 2026-11-28) that keeps the newest ~27k rows; days in November
# 2026 ran from 6 to 14,199 rows, so anywhere from two days to months of raw
# rows. The counts stay all-time either way.
MAX_BYTES = 8 * 1024 * 1024

_ROLLUP_KEY = "_rollup"

# Appends and trims in this process take turns, so a row appended during a
# trim is not lost. Another process appending at the same moment can still
# lose its row (or make the replace fail, which is retried on a later
# append): acceptable for telemetry.
_lock = threading.Lock()

# After a trim that failed, or could not get under MAX_BYTES because the rows
# it must keep fill it, the size the log must reach before the next attempt.
# A trim parses the whole file, and append runs on the caller's thread (often
# the event loop), so retrying on every append would make each one that slow.
_retry_at: dict[str, int] = {}


def append(data_dir: Path, entry: dict[str, Any]) -> None:
    """Append one entry to demand_log.jsonl. Never raises — logging must
    not break the caller. `entry` is merged with {ts: now_iso()} if ts
    is not already set. Trims the log once it passes MAX_BYTES."""
    try:
        if "ts" not in entry:
            entry = {"ts": now_iso(), **entry}
        path = Path(data_dir) / LOG_FILENAME
        path.parent.mkdir(parents=True, exist_ok=True)
        with _lock:
            # "\n", not the platform's line end, so the byte counts _trim
            # works with are the file's own.
            with open(path, "a", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
            size = path.stat().st_size
            key = str(path)
            if size > max(MAX_BYTES, _retry_at.get(key, 0)):
                try:
                    size = _trim(path, MAX_BYTES // 2)
                except Exception:
                    pass
                if size > MAX_BYTES:
                    _retry_at[key] = size + MAX_BYTES // 4
                else:
                    _retry_at.pop(key, None)
    except Exception:
        pass


def _read_lines(path: Path) -> Iterator[bytes]:
    with open(path, "rb") as f:
        yield from f


def _whole_count(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _clean_rollup(value: Any) -> dict:
    """The rollup with anything that is not a non-negative count dropped, so
    a hand-edited or damaged first line can neither crash `summarize` nor
    make every later trim fail."""
    if not isinstance(value, dict):
        return {}
    out: dict = {"rows": _whole_count(value.get("rows"))}
    for key in ("by_kind", "by_app"):
        counts = value.get(key)
        out[key] = ({str(k): _whole_count(v) for k, v in counts.items() if _whole_count(v)}
                    if isinstance(counts, dict) else {})
    return out


def _load(path: Path, *, strict: bool = False) -> tuple[dict, list[tuple[str, dict]]]:
    """(rollup, [(line, entry), ...]) in file order. Skips malformed lines.

    Only a first line whose sole key is `_rollup` is the rollup; anything
    later is an ordinary entry, whatever its keys. Lines are decoded one at a
    time, so a garbled one is skipped rather than ending the read. A read
    that fails partway returns what it got, or raises when `strict` (a trim
    must never act on part of the file).
    """
    rollup: dict = {}
    rows: list[tuple[str, dict]] = []
    if not path.exists():
        return rollup, rows
    try:
        for n, raw in enumerate(_read_lines(path)):
            try:
                line = raw.decode("utf-8").strip()
                entry = json.loads(line) if line else None
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue
            if not isinstance(entry, dict):
                continue
            if n == 0 and list(entry) == [_ROLLUP_KEY]:
                rollup = _clean_rollup(entry[_ROLLUP_KEY])
                continue
            rows.append((line, entry))
    except Exception:
        if strict:
            raise
    return rollup, rows


def _is_demand(entry: dict) -> bool:
    """Rows a trim never drops: what the demand figures in summarize read."""
    return bool(entry.get("missing")) or entry.get("kind") == "unmet_dependency"


def _count(counts: dict, entry: dict) -> None:
    """Add one entry to rollup-shaped counts (the same keys summarize uses)."""
    counts["rows"] = counts.get("rows", 0) + 1
    by_kind = counts.setdefault("by_kind", {})
    kind = str(entry.get("kind") or "unknown")
    by_kind[kind] = by_kind.get(kind, 0) + 1
    app = entry.get("app")
    if app:
        by_app = counts.setdefault("by_app", {})
        by_app[str(app)] = by_app.get(str(app), 0) + 1


def _trim(path: Path, target: int) -> int:
    """Drop the oldest non-demand rows until the rows fill <= target bytes,
    folding each into the rollup. Returns the file's size afterwards.
    Raises, writing nothing, if the file cannot be read whole. Caller holds
    _lock."""
    rollup, rows = _load(path, strict=True)
    size = sum(len(line.encode("utf-8")) + 1 for line, _ in rows)
    keep = [True] * len(rows)
    for i, (line, entry) in enumerate(rows):
        if size <= target:
            break
        if _is_demand(entry):
            continue
        keep[i] = False
        size -= len(line.encode("utf-8")) + 1
        _count(rollup, entry)
    if all(keep):
        return path.stat().st_size
    lines = [json.dumps({_ROLLUP_KEY: rollup}, ensure_ascii=False)]
    lines += [line for (line, _), k in zip(rows, keep) if k]
    text = "\n".join(lines) + "\n"
    atomic_write_text(path, text)
    return len(text.encode("utf-8"))


def read_all(data_dir: Path) -> list[dict]:
    """Read every entry still in the log (not the rollup of trimmed ones).
    Skips malformed lines. Empty list if missing."""
    return [entry for _, entry in _load(Path(data_dir) / LOG_FILENAME)[1]]


def _within_window(ts: Any, cutoff: datetime) -> bool:
    """True if `ts` is at or after `cutoff`.

    Undated or unparseable entries count as in-window: an entry we can't date
    is more likely a young write than an ancient one, and dropping it would
    silently shrink the signal. Parses rather than string-compares, because
    the log is append-from-anywhere and a differing UTC offset would make
    lexicographic order lie.
    """
    if not ts:
        return True
    try:
        parsed = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return True
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed >= cutoff


def summarize(
    data_dir: Path, *, limit: int = 10, window_days: int | None = None
) -> dict[str, Any]:
    """Small aggregate view for growth tooling.

    The raw log stays JSONL for debugging; agents and audits need a compact
    summary that names repeated gaps instead of asking an LLM to scan every
    line. Returns only counts and recent samples, so it is cheap to include in
    integrity/reflect context.

    `window_days` bounds the **demand** figures (`top_missing`,
    `recent_unmet_dependencies`) to the recent past. Demand is a claim about
    what the system needs *now*, and the log is append-only with no eviction —
    so without a window a dependency resolved months ago keeps generating a
    "build this" growth signal forever (news-center did exactly that for seven
    weeks after its replacement shipped). Volume counters (`total`, `by_kind`,
    `by_app`) stay all-time: those are honest cumulative history.

    Default `None` = all-time; the recency policy belongs to the caller, not
    the log. The volume counters include rows a trim has dropped (the
    rollup), and `trimmed` says how many that is; the demand figures need no
    rollup, because a trim never drops a demand row (see `_is_demand`).
    """
    rollup, rows = _load(Path(data_dir) / LOG_FILENAME)
    entries = [entry for _, entry in rows]
    by_kind: Counter[str] = Counter(rollup.get("by_kind") or {})
    by_app: Counter[str] = Counter(rollup.get("by_app") or {})
    missing: Counter[str] = Counter()
    trimmed = int(rollup.get("rows") or 0)

    cutoff = (
        datetime.now(timezone.utc) - timedelta(days=window_days)
        if window_days is not None
        else None
    )
    fresh = (
        entries
        if cutoff is None
        else [e for e in entries if _within_window(e.get("ts"), cutoff)]
    )

    for entry in entries:
        kind = str(entry.get("kind") or "unknown")
        by_kind[kind] += 1
        app = entry.get("app")
        if app:
            by_app[str(app)] += 1

    for entry in fresh:
        for item in entry.get("missing") or []:
            missing[str(item)] += 1

    top_missing = [
        {"item": item, "count": count}
        for item, count in missing.most_common(limit)
    ]
    recent_unmet = [
        {
            "ts": entry.get("ts"),
            "app": entry.get("app"),
            "missing": entry.get("missing") or [],
        }
        for entry in reversed(fresh)
        if entry.get("kind") == "unmet_dependency"
    ][:limit]

    return {
        "total": len(entries) + trimmed,
        "trimmed": trimmed,
        "window_days": window_days,
        "by_kind": dict(by_kind.most_common(limit)),
        "by_app": dict(by_app.most_common(limit)),
        "top_missing": top_missing,
        "recent_unmet_dependencies": recent_unmet,
    }
