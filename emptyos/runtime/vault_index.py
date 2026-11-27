"""Vault Index — in-memory metadata cache for vault markdown files.

In-memory metadata cache: full scan on startup, incremental updates on
vault:changed events. Apps query the index instead of scanning vault files.

Storage: plain Python dicts in memory. A copy is saved under ``data/`` so the
boot scan re-reads only notes whose size or mtime changed (see _load_saved_index);
the vault stays the source of truth and the saved copy can be deleted freely.

Usage:
    vault_index = kernel.services.get("vault_index")
    results = vault_index.find(tags=["job-application"], status="interview")
    vault_index.update_properties("path/to/note.md", {"status": "offer"})
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import stat as _stat
import time
from pathlib import Path
from typing import TYPE_CHECKING

# The frontmatter parser used to live here too, as a near-verbatim copy of the
# SDK's. They drifted three separate ways — empty scalars by position, quoted
# empties, and where the block ends — each found only after the previous fix.
# One implementation now, top-level so this module can reach it without
# importing `emptyos.sdk` (which would run its package __init__ and pull in
# base_app). The private aliases are kept because this module's four internal
# call sites and the tests use them.
from emptyos.frontmatter import fm_end as _fm_end  # noqa: F401
from emptyos.frontmatter import parse_frontmatter as _parse_fm  # noqa: F401

if TYPE_CHECKING:
    from emptyos.kernel import Kernel

logger = logging.getLogger(__name__)

# macOS marks an iCloud/cloud "dataless" placeholder — a real file whose content
# has been evicted to the cloud — with this st_flags bit. Reading such a file
# triggers a SYNCHRONOUS materialize (download); when iCloud is slow/offline that
# read() blocks indefinitely with no exception. The flag is macOS/BSD-only; on
# Windows/Linux os.stat has no st_flags, so `getattr(..., 0)` makes this a no-op.
_SF_DATALESS = 0x40000000


def _read_may_block(stat_res) -> bool:
    """True if reading this file could BLOCK indefinitely instead of erroring.

    The vault scan is a boot gate: a single file whose ``read()`` hangs wedges
    the whole daemon before it binds :9000. Two classes hang rather than raise —
    and neither is caught by a try/except around the read:

      • non-regular files (FIFO/socket/device) — read() waits on a writer/device
      • macOS dataless iCloud placeholders — read() triggers a cloud materialize

    Both are skipped by the scan; the periodic rescan re-picks a placeholder once
    it has been downloaded. Ordinary read *errors* (permissions, bad encoding)
    still fall through to the reader's own try/except — those raise, so they're
    already safe.
    """
    if not _stat.S_ISREG(stat_res.st_mode):
        return True
    return bool(getattr(stat_res, "st_flags", 0) & _SF_DATALESS)


def _has_newline(sv: str) -> bool:
    return "\n" in sv or "\r" in sv


def _yaml_quote_oneline(sv: str) -> str:
    """Escape a value into a double-quoted YAML scalar on ONE physical line.

    Escapes backslash and `"` (so the quoting is well-formed) and collapses
    `\\n`/`\\r` to their escape sequences. `_parse_fm` is line-based, so a
    multi-line scalar lets any writer of user-controlled text inject or truncate
    frontmatter keys (a `\\n` opens a new `key: value` line; a bare `---` closes
    the block early). Values holding a newline are already unparseable today, so
    escaping them is strictly a fix. Escape order matters: backslash first, or
    the escapes we add get re-escaped.
    """
    sv = sv.replace("\\", "\\\\").replace('"', '\\"')
    sv = sv.replace("\r\n", "\\n").replace("\r", "\\r").replace("\n", "\\n")
    return f'"{sv}"'


def _yaml_flow_scalar(v) -> str:
    """A single value as a YAML flow scalar — quoted only when it must be,
    so plain numbers/words stay unquoted inside a flow map/sequence."""
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    sv = str(v)
    if sv == "" or _has_newline(sv) or any(c in sv for c in ":#{}[]|>&*?!,\"'"):
        return _yaml_quote_oneline(sv)
    return sv


def _yaml_flow(v) -> str:
    """Recursively render a Python value as one-line YAML flow syntax
    (``{k: v, ...}`` / ``[a, b, ...]``) — the nested-value counterpart to
    the scalar/list handling below.

    Used for a dict-valued frontmatter field (e.g. the geo.md ``geo:``
    block: ``{type: MultiPoint, coordinates: [[lon, lat], ...]}``).
    Flow style keeps the whole value on ONE physical line, preserving
    `_serialize_fm`'s "one key = one physical line" invariant instead of
    needing a block-style multi-line mapping.
    """
    if isinstance(v, dict):
        return "{" + ", ".join(f"{k}: {_yaml_flow(vv)}" for k, vv in v.items()) + "}"
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_yaml_flow(vv) for vv in v) + "]"
    return _yaml_flow_scalar(v)


def _serialize_fm(fm: dict) -> str:
    """Convert dict to YAML frontmatter block.

    Quoting rule for string values:
    - Contains a newline (`\\n` / `\\r`) → escaped onto one line, double-quoted.
      Checked FIRST: the one-line invariant outranks the other rules, because a
      value that spans lines is an injection vector, not just ugly.
    - No special chars → bare (no quoting needed)
    - Contains `"` (e.g. JSON-in-frontmatter for lessons_json,
      attribute_schema, paragraphs_json) → single-quoted YAML so embedded
      double quotes don't need escaping. Single quotes inside are escaped
      with `''` per YAML spec.
    - Other special chars (`: # { } [ ] | > & * ? ! ,`) → double-quoted.

    Invariant: one key emits exactly one physical line (plus one line per list
    item, or the single flow-style line for a dict value — see `_yaml_flow`).
    Pinned by tests/test_unit_vault_fm_injection.py.

    A dict value (e.g. the geo.md `geo:` block) is rendered as one-line YAML
    flow syntax via `_yaml_flow` — NOT `str(v)`. Before this, `str({...})`
    produced Python's dict repr (single-quoted keys, no real YAML structure),
    which the parser reads back as an opaque STRING rather than a mapping —
    silently breaking every app following the geo.md `geo:` block convention
    the moment it round-tripped through a read.
    """
    lines = ["---"]
    for k, v in fm.items():
        if v is None:
            continue
        if isinstance(v, list):
            lines.append(f"{k}:")
            for item in v:
                si = str(item)
                lines.append(f"  - {_yaml_quote_oneline(si) if _has_newline(si) else si}")
        elif isinstance(v, dict):
            lines.append(f"{k}: {_yaml_flow(v)}")
        elif isinstance(v, (int, float, bool)):
            lines.append(f"{k}: {v}")
        else:
            sv = str(v)
            if sv == "":
                continue
            if _has_newline(sv):
                sv = _yaml_quote_oneline(sv)
            elif '"' in sv:
                # Single-quoted YAML — embedded ' → '' per YAML spec.
                sv = "'" + sv.replace("'", "''") + "'"
            elif any(c in sv for c in ":#{}[]|>&*?!,"):
                sv = f'"{sv}"'
            lines.append(f"{k}: {sv}")
    lines.append("---")
    return "\n".join(lines)


def _current_task() -> object | None:
    """The running asyncio task, or None when called from a worker thread."""
    try:
        return asyncio.current_task()
    except RuntimeError:
        return None


class _NoteLock(asyncio.Lock):
    """An asyncio.Lock that remembers which task holds it.

    Plain ``asyncio.Lock.locked()`` says *a* task holds the lock, not *which*.
    The sync-mutator race detector needs that distinction: a write issued from
    inside the holder's own ``async with`` block is correct usage, while a write
    arriving from a different task (or a worker thread) while the lock is held
    is the interleaving hazard we want to surface.
    """

    def __init__(self) -> None:
        super().__init__()
        self.owner: object | None = None

    async def acquire(self) -> bool:
        acquired = await super().acquire()
        self.owner = _current_task()
        return acquired

    def release(self) -> None:
        self.owner = None
        super().release()


# The vault-structure contract (written and enforced by
# scripts/check_vault_structure.py, which owns this path as CONTRACT_REL). The
# index reads two lists from it, both vault-relative dirs:
#
# - `[retention]` keys: the vault's backup dirs, pre-edit copies of live notes
#   kept for a TTL. Left out of the index. A copy keeps its original tags, so
#   indexed it duplicates the note it copies in every query (314 `kb` copies on
#   2026-11-09, which kb and search were each filtering by hand).
# - `[index] frontmatter_only`: dirs whose notes are indexed from their
#   frontmatter alone (tags, properties, name), with no `##` section list, so the
#   boot scan reads only the head of each file. For bulk raw material such as
#   conversation transcripts: 5,308 of them were 467 MB of the scan on
#   2026-11-09, and their largest frontmatter was 13 KB.
#
# Both keep the scan short, and :9000 does not bind until it finishes.
STRUCTURE_CONTRACT_REL = "30_Resources/EmptyOS/_vault-structure.toml"

# How much of a frontmatter-only note is read. A frontmatter block that has not
# closed by then falls back to a full read, so this trades speed, never
# correctness. Measured 2026-11-09 over the 7,850 notes in the vault's listed
# dirs: frontmatter p99 1.2 KB, max 13 KB; a 16 KB head reads 88 MB of their
# 617 MB (64 KB would read 198 MB).
_FRONTMATTER_HEAD_BYTES = 16 * 1024


def _read_frontmatter_head(path: Path) -> str | None:
    """The start of a note, enough to parse its frontmatter, read as
    ``read_text`` would read it. ``None`` when the frontmatter block has not
    closed within the head (the caller then reads the whole file)."""
    import codecs

    with open(path, "rb") as fh:
        raw = fh.read(_FRONTMATTER_HEAD_BYTES)
    truncated = len(raw) == _FRONTMATTER_HEAD_BYTES
    # Strict UTF-8 like read_text. Only a head that stops short of the end of
    # the file may end in half a character; a whole file is decoded in full,
    # so a bad byte anywhere in it is refused as read_text would refuse it.
    text = codecs.getincrementaldecoder("utf-8")().decode(raw, final=not truncated)
    # read_text's universal newlines.
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if not truncated:
        return text
    # The cut can land mid-line: a partial "----" or "--- x" would read as the
    # closing line. Judge only complete lines; if the block has not closed among
    # them, read the whole file.
    complete = text[: text.rfind("\n") + 1]
    if text.startswith("---") and _fm_end(complete) < 0:
        return None
    return complete


# ── Saved index ──
#
# The boot scan used to open and read every note on every start, and :9000 does
# not bind until it finishes. Its time was bimodal for one unchanged vault
# (syslog, 2026-11-06..14, ~31,400 notes): 6-14 s when the OS still had the
# files cached, 170-237 s when it did not, which is any boot after a reboot or
# after memory pressure evicted them. Walking the tree is cheap either way
# (1.5 s for rglob + stat, measured 2026-11-14); the reads are the cost. So
# each entry is saved with the size and mtime it was built from, and the next
# boot re-reads only notes whose size or mtime differ.
#
# What an entry holds depends on more than the note: the parser, the entry
# shape, and whether the note sits in a frontmatter-only dir. All of that is in
# the key, and a saved index with a different key is ignored whole. The code
# part of the key is a hash of this file and the parser's, so a change to
# either costs one full scan instead of serving entries the old code built.
#
# Known limit: a note replaced by different content of the same size AND the
# same mtime (a copy that preserves timestamps) is not seen, at boot or by the
# 30 s rescan, until it changes again. The racy window below covers the
# ordinary way to get there, a write landing in the same clock tick as a read.
_SAVED_INDEX_REL = ("vault_index", "index.json")

# A note modified this close to (or after) the start of the scan that saved it
# may have been written again within the same mtime tick after it was read, so
# its saved entry is not trusted and the next boot reads it. 2 s is the
# coarsest mtime granularity in common use (FAT/exFAT); NTFS and ext4 are far
# finer. Same rule as git's "racily clean" index entries.
_RACY_WINDOW_S = 2.0


def _str_list(value) -> bool:
    return isinstance(value, list) and all(isinstance(v, str) for v in value)


def _entry_usable(rel: str, entry) -> bool:
    """True when a saved entry has exactly the shape _build_entry produces for
    ``rel``. The scan and every reader assume that shape (tags are dict keys),
    so anything else is read from disk instead."""
    return (
        isinstance(entry, dict)
        and entry.get("path") == rel
        and all(isinstance(entry.get(k), str) for k in ("name", "folder", "ext"))
        and type(entry.get("size")) is int
        and type(entry.get("modified")) is float
        and _str_list(entry.get("tags"))
        and _str_list(entry.get("sections"))
        and isinstance(entry.get("properties"), dict)
        and all(isinstance(v, str) or _str_list(v) for v in entry["properties"].values())
    )


def _code_fingerprint() -> str:
    import emptyos.frontmatter as _fm_module

    digest = hashlib.sha256()
    for src in (__file__, _fm_module.__file__):
        digest.update(Path(src).read_bytes())
    return digest.hexdigest()


def _load_saved_index(path: Path, key: dict) -> dict[str, dict]:
    """The usable entries of the saved index at ``path``: ``{}`` when there is
    none, it cannot be read, or it was written under a different key; otherwise
    every entry of the expected shape that is outside the racy window. Never
    raises: a note with no entry here is read from disk, which is always
    correct."""
    try:
        with open(path, encoding="utf-8") as fh:
            saved = json.load(fh)
        if saved.get("key") != key:
            return {}
        trusted_before = float(saved["scan_started"]) - _RACY_WINDOW_S
        return {
            rel: entry
            for rel, entry in saved["entries"].items()
            if _entry_usable(rel, entry) and entry["modified"] < trusted_before
        }
    except Exception:
        return {}


def _write_saved_index(
    path: Path, key: dict, scan_started: float, entries: dict[str, dict]
) -> bool:
    """Write the saved index through a temp file and a rename, so a daemon
    killed mid-write leaves the previous copy, never half of a new one. One
    daemon owns a data dir, so the temp name is fixed and a leftover from a
    killed boot is overwritten by the next one."""
    tmp = path.with_name(path.name + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"key": key, "scan_started": scan_started, "entries": entries}, fh)
        os.replace(tmp, path)
        return True
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        return False


def _contract_dirs(keys) -> tuple[str, ...]:
    dirs = []
    for key in keys:
        rel = str(key).replace("\\", "/").strip("/")
        if rel and ".." not in rel.split("/"):
            dirs.append(rel)
    return tuple(dirs)


def load_index_dirs(vault: Path) -> tuple[tuple[str, ...], tuple[str, ...], str | None]:
    """``(backup_dirs, frontmatter_only_dirs, error)`` from the structure
    contract, as vault-relative POSIX prefixes matched case-sensitively (like the
    scanner). Read once at boot: an edit takes effect on restart. No contract is
    ``((), (), None)``. An unreadable section yields nothing for that list plus
    an error, so the index reads everything in full rather than guess."""
    import tomllib

    path = vault / STRUCTURE_CONTRACT_REL
    if not path.is_file():
        return (), (), None
    try:
        # Same guard as the scan: this read runs before :9000 binds, and a
        # cloud-evicted file would block it rather than raise.
        if _read_may_block(path.stat()):
            return (), (), "contract file is not available locally (cloud placeholder)"
        with open(path, "rb") as fh:
            contract = tomllib.load(fh)
    except Exception as e:  # malformed TOML, permissions, encoding
        return (), (), f"{type(e).__name__}: {e}"

    errors = []
    retention = contract.get("retention") or {}
    if isinstance(retention, dict):
        backup = _contract_dirs(retention)
    else:
        backup = ()
        errors.append("[retention] is not a table")
    index = contract.get("index") or {}
    listed = index.get("frontmatter_only", []) if isinstance(index, dict) else None
    if isinstance(listed, list) and all(isinstance(x, str) for x in listed):
        frontmatter_only = _contract_dirs(listed)
    else:
        frontmatter_only = ()
        errors.append("[index] frontmatter_only is not a list of folder paths")
    return backup, frontmatter_only, "; ".join(errors) or None


class VaultIndex:
    """In-memory vault metadata index."""

    # Dirs from the structure contract (see load_index_dirs). Class defaults so
    # an index built without start() (tests) reads everything in full.
    _backup_dirs: tuple[str, ...] = ()
    _frontmatter_only_dirs: tuple[str, ...] = ()

    def __init__(self, kernel: Kernel):
        self.kernel = kernel
        self._vault: Path | None = None
        # path → {name, folder, ext, size, modified, properties: dict, tags: list}
        self._files: dict[str, dict] = {}
        self._by_tag: dict[str, set[str]] = {}
        # Each _index_one stamps the note with a rising number, so a rescan
        # can tell a note indexed while its walk ran from a stale entry.
        self._index_seq = 0
        self._indexed_at: dict[str, int] = {}
        # Kernel-singleton locks stay separate from indexes so a rescan cannot
        # replace a lock currently held by a writer.
        self._note_locks: dict[str, _NoteLock] = {}
        # Count of files the last scan skipped because reading them would block
        # (non-regular or macOS dataless placeholders). Surfaced at boot so a
        # cloud-evicted vault isn't silently under-indexed.
        self._skipped_blocking = 0
        # Notes the last full scan left out because they sit in a backup dir.
        self._skipped_backup = 0
        # Notes the last full scan indexed from frontmatter-only dirs.
        self._frontmatter_only_count = 0
        # Saved index (see _load_saved_index). No data dir means no saved copy.
        self._saved_path: Path | None = None
        self._saved_key: dict = {}
        # Notes the last full scan took from the saved index / read from disk.
        self._reused_count = 0
        self._read_count = 0
        self._save_failed = False

    # ── Lifecycle ──

    async def start(self):
        self._vault = self.kernel.config.notes_path
        if not self._vault or not self._vault.exists():
            logger.warning("[VaultIndex] No vault path — index disabled")
            return

        (
            self._backup_dirs,
            self._frontmatter_only_dirs,
            contract_error,
        ) = load_index_dirs(self._vault)
        if contract_error:
            try:
                self.kernel.syslog.warn(
                    "vault_index",
                    f"could not use {STRUCTURE_CONTRACT_REL} ({contract_error}); "
                    "each list it could not read is treated as empty: its backup "
                    "dirs are indexed and its frontmatter-only dirs are read in full",
                )
            except Exception:
                pass

        data_dir = getattr(self.kernel.config, "data_dir", None)
        if data_dir:
            try:
                self._saved_key = {
                    "vault": str(self._vault),
                    "frontmatter_only": list(self._frontmatter_only_dirs),
                    "code": _code_fingerprint(),
                }
                self._saved_path = Path(data_dir).joinpath(*_SAVED_INDEX_REL)
            except Exception:
                self._saved_path = None

        t0 = time.time()
        count = await self._full_scan()
        elapsed = round((time.time() - t0) * 1000)
        logger.info("[VaultIndex] Indexed %d files in %dms", count, elapsed)
        # Also to syslog. The logger line above reaches no output (no logging
        # handler is configured), and this scan runs before :9000 binds, so a
        # slow boot was invisible: 4.5 min on 2026-11-09 with nothing recorded.
        skipped = (
            f"; left out {self._skipped_backup} in backup dirs ({', '.join(self._backup_dirs)})"
            if self._skipped_backup
            else ""
        )
        if self._frontmatter_only_count:
            skipped += f"; {self._frontmatter_only_count} in frontmatter-only dirs"
        if self._saved_path is not None:
            skipped += (
                f"; read {self._read_count} from disk, "
                f"took {self._reused_count} unchanged from the saved index"
            )
        try:
            self.kernel.syslog.info(
                "vault_index",
                f"indexed {count} files in {elapsed}ms (boot waits for this scan){skipped}",
            )
        except Exception:
            pass
        if self._save_failed:
            try:
                self.kernel.syslog.warn(
                    "vault_index",
                    f"could not save the index to {self._saved_path}; "
                    "the next boot will read every note again",
                )
            except Exception:
                pass
        if self._skipped_blocking:
            # Loud, not silent: these notes exist but weren't indexed because
            # reading them would have hung the boot (usually iCloud-evicted
            # placeholders). They'll be picked up by the periodic rescan once
            # their content is present locally.
            logger.warning(
                "[VaultIndex] skipped %d file(s) whose read would block "
                "(non-regular or cloud-dataless placeholders) — not indexed "
                "until materialized locally",
                self._skipped_blocking,
            )
            try:
                self.kernel.syslog.warn(
                    "vault_index",
                    f"skipped {self._skipped_blocking} unreadable-without-blocking "
                    "file(s) during scan (likely iCloud-evicted); not indexed yet",
                )
            except Exception:
                pass

        self.kernel.events.on("vault:changed", self._on_vault_changed)

        # Periodic rescan to catch missed filesystem events (Windows quirk)
        self._rescan_task = asyncio.ensure_future(self._periodic_rescan())

    def stop(self):
        self._files.clear()
        self._by_tag.clear()
        if hasattr(self, "_rescan_task") and self._rescan_task:
            self._rescan_task.cancel()

    # ── Scanning ──

    async def _full_scan(self) -> int:
        if not self._vault:
            return 0
        files, by_tag = await asyncio.to_thread(self._scan_all)
        # Atomic loop-thread swap: readers see a complete old or new index.
        self._files = files
        self._by_tag = by_tag
        return len(files)

    def _scan_all(self) -> tuple[dict[str, dict], dict[str, set[str]]]:
        """Build fresh indexes without mutating live state (thread-safe)."""
        files: dict[str, dict] = {}
        by_tag: dict[str, set[str]] = {}
        self._skipped_blocking = 0
        self._skipped_backup = 0
        self._frontmatter_only_count = 0
        self._reused_count = 0
        self._read_count = 0
        if not self._vault:
            return files, by_tag
        scan_started = time.time()
        saved = _load_saved_index(self._saved_path, self._saved_key) if self._saved_path else {}
        for f in self._vault.rglob("*.md"):
            rel_path = f.relative_to(self._vault)
            if any(part.startswith(".") for part in rel_path.parts):
                continue
            rel = str(rel_path).replace("\\", "/")
            if self._in_backup_dir(rel):
                self._skipped_backup += 1
                continue
            known = saved.get(rel)
            entry = self._build_entry(rel, f, known)
            if entry is None:
                continue
            if entry is known:
                self._reused_count += 1
            else:
                self._read_count += 1
            if self._in_dirs(rel, self._frontmatter_only_dirs):
                self._frontmatter_only_count += 1
            files[rel] = entry
            for tag in entry.get("tags", []):
                by_tag.setdefault(tag, set()).add(rel)
        # Saved only here, at the end of a full scan: still on the scan thread,
        # with `files` not live yet, every entry is exactly what the disk (or
        # the last such save) produced. Live entries are handed to callers by
        # find(), so a save taken from them could write an app's in-memory edit
        # into the next boot. A note that changes while the daemon runs is read
        # again at the next boot instead. Skipped when the saved copy already
        # holds exactly these entries.
        self._save_failed = False
        if self._saved_path and (self._read_count or len(saved) != len(files)):
            self._save_failed = not _write_saved_index(
                self._saved_path, self._saved_key, scan_started, files
            )
        return files, by_tag

    @staticmethod
    def _normalize_rel(rel_path: str | Path) -> str:
        return str(rel_path).replace("\\", "/").lstrip("/")

    def note_lock(self, rel_path: str | Path) -> _NoteLock:
        """Return the kernel-wide lock for one normalized vault note path."""
        key = self._normalize_rel(rel_path)
        lock = self._note_locks.get(key)
        if lock is None:
            lock = _NoteLock()
            self._note_locks[key] = lock
        return lock

    def _build_entry(self, rel_path: str, abs_path: Path, known: dict | None = None) -> dict | None:
        """``known``: this note's entry from the saved index, returned as-is
        (the same object) when the note's size and mtime still match it."""
        try:
            stat_res = abs_path.stat()
        except Exception:
            return None
        # Skip files whose read() would BLOCK (not error) — they'd wedge the
        # scan (a boot gate). See _read_may_block. stat() itself never
        # materializes content, so probing the flag here is cheap + safe.
        if _read_may_block(stat_res):
            self._skipped_blocking += 1
            return None
        if (
            known is not None
            and known["size"] == stat_res.st_size
            and known["modified"] == stat_res.st_mtime
        ):
            return known
        frontmatter_only = self._in_dirs(rel_path, self._frontmatter_only_dirs)
        try:
            content = _read_frontmatter_head(abs_path) if frontmatter_only else None
            if content is None:  # not a listed dir, or the block outran the head
                content = abs_path.read_text(encoding="utf-8")
        except Exception:
            return None

        fm = _parse_fm(content)
        folder = str(Path(rel_path).parent).replace("\\", "/")
        if folder == ".":
            folder = ""

        tags = fm.pop("tags", [])
        if isinstance(tags, str):
            tags = [t.strip() for t in tags.split(",") if t.strip()]

        # Extract section names from body (## headers). A frontmatter-only note
        # has none by design: its body was never read.
        sections = []
        if frontmatter_only:
            content = ""
        body_start = _fm_end(content)
        body = content[body_start + 3 :] if body_start > 0 else content
        for line in body.split("\n"):
            if line.startswith("## ") and not line.startswith("### "):
                sections.append(line[3:].strip())

        return {
            "path": rel_path,
            "name": Path(rel_path).stem,
            "folder": folder,
            "ext": Path(rel_path).suffix,
            "size": stat_res.st_size,
            "modified": stat_res.st_mtime,
            "properties": fm,
            "tags": tags,
            "sections": sections,
        }

    def _remove(self, rel_path: str) -> dict | None:
        """Remove one path from both metadata indexes."""
        old = self._files.pop(rel_path, None)
        if old:
            for tag in old.get("tags", []):
                paths = self._by_tag.get(tag)
                if paths is None:
                    continue
                paths.discard(rel_path)
                if not paths:
                    self._by_tag.pop(tag, None)
        return old

    def _in_dirs(self, rel_path: str, dirs: tuple[str, ...]) -> bool:
        if not dirs:
            return False
        # Case-sensitive, like scripts/check_vault_structure.py: one key must
        # name the same dir for both readers of the contract.
        rel = self._normalize_rel(rel_path)
        return any(rel == d or rel.startswith(d + "/") for d in dirs)

    def _in_backup_dir(self, rel_path: str) -> bool:
        return self._in_dirs(rel_path, self._backup_dirs)

    def _index_one(self, rel_path: str, abs_path: Path):
        # Every write, vault:changed and rescan path comes through here, so a
        # backup copy written after boot stays out too.
        if self._in_backup_dir(rel_path):
            return
        entry = self._build_entry(rel_path, abs_path)
        if entry is None:
            return
        self._remove(rel_path)
        self._files[rel_path] = entry
        self._index_seq += 1
        self._indexed_at[rel_path] = self._index_seq
        for tag in entry.get("tags", []):
            self._by_tag.setdefault(tag, set()).add(rel_path)

    def index_file(self, rel_path: str):
        if not self._vault:
            return
        # Match the full and periodic scans: hidden app notes stay out of
        # search even when the watcher delivers a direct file event.
        if any(part.startswith(".") for part in Path(rel_path).parts):
            self._remove(rel_path)
            return
        abs_path = self._contained(rel_path)
        if abs_path is not None and abs_path.exists():
            self._index_one(rel_path, abs_path)
        else:
            self._remove(rel_path)

    def _walk_mtimes(self) -> dict[str, tuple[Path, float]]:
        """Walk the vault once: {rel_path: (abs_path, mtime)}. Pure IO — reads
        only self._vault (immutable after start), touches NO self._files, so it
        is safe to run on an asyncio.to_thread worker. The rglob+stat over
        thousands of files is the every-30s cost that must stay off the loop."""
        out: dict[str, tuple[Path, float]] = {}
        if not self._vault:
            return out
        for f in self._vault.rglob("*.md"):
            rel_path = f.relative_to(self._vault)
            if any(part.startswith(".") for part in rel_path.parts):
                continue
            rel = str(rel_path).replace("\\", "/")
            if self._in_backup_dir(rel):
                continue
            try:
                mtime = f.stat().st_mtime
            except OSError:
                continue
            out[rel] = (f, mtime)
        return out

    def _apply_scan(self, walk: dict[str, tuple[Path, float]], since: int | None = None) -> int:
        """Reconcile a _walk_mtimes() snapshot against self._files. MUST run on
        the event-loop thread — it mutates self._files (via _index_one / del),
        which loop-thread readers like find() iterate, so it cannot run
        concurrently on a worker thread. Only changed files are re-read.
        ``since``: the _index_seq read before the walk started; a note
        indexed after that is kept even though the walk missed it."""
        updated = 0
        for rel, (f, mtime) in walk.items():
            existing = self._files.get(rel)
            if not existing or existing["modified"] < mtime:
                self._index_one(rel, f)
                updated += 1
        for rel in list(self._files.keys()):
            if rel in walk:
                continue
            # The walk ran on a thread while the loop kept serving: a note
            # indexed meanwhile (create_note, a vault:changed event) is not in
            # the walk. Dropping it would hide a note that exists for up to
            # 30 s, and a caller that looks a note up before creating one
            # would create a second. Anything older the walk missed is gone,
            # or a key the walk does not produce (a wrong-case or backslash key).
            if since is not None and self._indexed_at.get(rel, 0) > since:
                continue
            self._remove(rel)
            updated += 1
        return updated

    def _incremental_scan(self) -> int:
        """Re-index files whose mtime has changed since last index. Returns count of updated files."""
        if not self._vault:
            return 0
        return self._apply_scan(self._walk_mtimes())

    async def _periodic_rescan(self):
        """Rescan vault every 30s to catch missed filesystem events."""
        while True:
            await asyncio.sleep(30)
            try:
                # rglob+stat off the loop; dict mutation back on the loop.
                since = self._index_seq
                walk = await asyncio.to_thread(self._walk_mtimes)
                updated = self._apply_scan(walk, since)
                if updated:
                    logger.info("[VaultIndex] Periodic rescan: %d files updated", updated)
            except Exception as e:
                logger.warning("[VaultIndex] Rescan error: %s", e)

    async def _on_vault_changed(self, event):
        path = event.data.get("path", "")
        change = event.data.get("change", "")
        if not path or not path.endswith(".md"):
            return
        if change == "deleted":
            self._remove(path)
        else:
            self.index_file(path)

    # ── Query ──

    @staticmethod
    def _tag_matches(query: str, entry_tags: list[str]) -> bool:
        """Hierarchical tag match using the prefix-with-slash convention.

        Query "person" matches entry tags "person", "people/friend" won't.
        Query "people" matches "people", "people/friend", "people/family".
        Exact match or prefix-with-slash — never substring.
        """
        prefix = query + "/"
        return any(t == query or t.startswith(prefix) for t in entry_tags)

    def find(
        self, tags: list[str] | None = None, folder: str | None = None, **properties
    ) -> list[dict]:
        """Find files matching tags and/or frontmatter properties.

        Tag matching is hierarchical: querying "place" also matches notes tagged
        "place/restaurant", "place/sydney", etc. — a note tagged
        `place/restaurant` IS a place.
        """
        if tags:
            candidates: set[str] | None = None
            for query in tags:
                prefix = query + "/"
                matched: set[str] = set()
                for indexed_tag, paths in self._by_tag.items():
                    if indexed_tag == query or indexed_tag.startswith(prefix):
                        matched.update(paths)
                candidates = matched if candidates is None else candidates & matched
                if not candidates:
                    return []
            # sorted(): set iteration order varies with PYTHONHASHSEED, and the
            # pre-index implementation returned stable scan order. Callers that
            # take results[0] must not get a different note run-to-run. Only the
            # matched subset is sorted, not the whole index.
            entries = (self._files[path] for path in sorted(candidates) if path in self._files)
        else:
            entries = self._files.values()

        results = []
        for entry in entries:
            if folder is not None and entry["folder"] != folder:
                continue
            if properties:
                props = entry.get("properties", {})
                if not all(self._prop_eq(props.get(k), v) for k, v in properties.items()):
                    continue
            results.append(entry)
        return results

    @staticmethod
    def _prop_eq(stored, query) -> bool:
        """Compare a query value against a frontmatter property.

        `_parse_fm` stores every YAML scalar as a string ("true", "5", ...), so
        a plain `stored == str(query)` silently fails for booleans: a caller
        passing `published=True` produces "True" but frontmatter holds "true".
        Booleans are matched case-insensitively against true/false; everything
        else keeps the original exact-string comparison (no behaviour change for
        the existing string/int callers).
        """
        if isinstance(query, bool):
            return str(stored).strip().lower() == ("true" if query else "false")
        return stored == str(query)

    def get_properties(self, path: str) -> dict:
        entry = self._files.get(path)
        return dict(entry["properties"]) if entry else {}

    def get_tags(self, path: str) -> list[str]:
        entry = self._files.get(path)
        return list(entry["tags"]) if entry else []

    def sections_indexed(self, path: str) -> bool:
        """False for a note in a frontmatter-only dir: its `##` list is empty
        because its body was never read, not because it has no headings."""
        return not self._in_dirs(path, self._frontmatter_only_dirs)

    def files_in_folder(self, folder: str) -> list[dict]:
        return [e for e in self._files.values() if e["folder"] == folder]

    def tag_counts(self) -> dict[str, int]:
        counts = {tag: len(paths) for tag, paths in self._by_tag.items()}
        return dict(sorted(counts.items(), key=lambda x: -x[1]))

    def file_count(self) -> int:
        return len(self._files)

    # ── Write ──

    def _warn_if_note_locked(self, rel_path: str) -> None:
        """Expose sync-mutator races until these APIs can become awaitable.

        Warns only when *another* task holds the note's lock. A write issued
        from inside the holder's own ``async with self.note_lock(path)`` block
        is the correct pattern — warning on it would flag every app we already
        fixed and drown the signal. Peeks at the registry rather than calling
        ``note_lock``, which would allocate (and permanently retain) a lock for
        every note ever written.
        """
        lock = self._note_locks.get(self._normalize_rel(rel_path))
        if lock is None or not lock.locked():
            return
        if lock.owner is not None and lock.owner is _current_task():
            return  # self-held: this write is inside its own critical section
        syslog = getattr(self.kernel, "syslog", None)
        if syslog:
            syslog.warn(
                "vault_index",
                "vault write while another task holds the note lock — race candidate",
                data={"path": self._normalize_rel(rel_path)},
            )

    def update_properties(self, rel_path: str, updates: dict):
        """Update frontmatter properties in a vault note and re-index."""
        if not self._vault:
            return
        abs_path = self._contained(rel_path)
        if abs_path is None or not abs_path.exists():
            return
        self._warn_if_note_locked(rel_path)

        content = abs_path.read_text(encoding="utf-8")
        fm = _parse_fm(content)
        fm.update(updates)

        if content.startswith("---"):
            end = _fm_end(content)
            body = content[end + 3 :] if end > 0 else "\n" + content
        else:
            body = "\n" + content

        abs_path.write_text(_serialize_fm(fm) + body, encoding="utf-8")
        self._index_one(rel_path, abs_path)

    def append_to_section(self, rel_path: str, section: str, text: str):
        """Append text to a ## section in a vault note and re-index."""
        if not self._vault:
            return
        abs_path = self._contained(rel_path)
        if abs_path is None or not abs_path.exists():
            return
        self._warn_if_note_locked(rel_path)

        content = abs_path.read_text(encoding="utf-8")
        header = f"## {section}"
        if header in content:
            lines = content.split("\n")
            insert_idx = None
            in_section = False
            for i, line in enumerate(lines):
                if line.strip() == header:
                    in_section = True
                    continue
                if in_section:
                    if line.strip().startswith("##"):
                        insert_idx = i
                        break
                    if line.strip():
                        insert_idx = i + 1
            if insert_idx is None:
                insert_idx = len(lines)
            lines.insert(insert_idx, text)
            content = "\n".join(lines)
        else:
            content = content.rstrip() + f"\n\n{header}\n{text}\n"

        abs_path.write_text(content, encoding="utf-8")
        self._index_one(rel_path, abs_path)

    def create_note(self, rel_path: str, frontmatter: dict, body: str):
        """Create a new vault note with frontmatter and body, then index it."""
        if not self._vault:
            return
        abs_path = self._contained(rel_path)
        if abs_path is None:
            # Raise rather than no-op: this call CREATES directories, so a
            # silent skip would look like a successful write to the caller.
            # Checked BEFORE the lock warning — no point reporting on a lock
            # for a path we are about to refuse outright.
            raise ValueError(f"path escapes the vault root: {rel_path!r}")
        self._warn_if_note_locked(rel_path)
        abs_path.parent.mkdir(parents=True, exist_ok=True)
        abs_path.write_text(_serialize_fm(frontmatter) + "\n\n" + body, encoding="utf-8")
        self._index_one(rel_path, abs_path)

    def abs_path(self, rel_path: str) -> Path | None:
        if not self._vault:
            return None
        return self._contained(rel_path)

    def _contained(self, rel_path: str) -> Path | None:
        """Join ``rel_path`` under the vault root, or None if it escapes.

        Every write here takes a vault-RELATIVE path that apps build from ids
        arriving on HTTP path params and request bodies. A raw ``..`` in one
        of those escaped the vault entirely: a confirmed traversal wrote and
        deleted files outside it. This is the platform choke-point — apps
        should still reject bad ids at their own boundary (that gives the
        user a decent error), but nothing gets to leave the vault by
        forgetting to.

        Uses normpath, NOT resolve(): the threat is a textual ``..``, and
        resolve() would additionally follow symlinks, breaking the legitimate
        case of a user symlinking a folder into their own vault.
        """
        if not self._vault:
            return None
        root = os.path.normpath(str(self._vault))
        joined = os.path.normpath(os.path.join(root, str(rel_path)))
        if joined != root and not joined.startswith(root + os.sep):
            return None
        return Path(joined)

    # ── Data Contracts ──

    def reconcile(
        self,
        folder: str,
        expected_tags: list[str] | None = None,
        expected_fields: list[str] | None = None,
    ) -> dict:
        """Check notes in a folder against expected frontmatter structure.

        Returns a report of what's missing — does NOT modify any files.
        Use enrich() to actually add missing tags/fields.

        Args:
            folder: vault folder to check (e.g. "30_Resources/Books")
            expected_tags: tags every note should have (e.g. ["book"])
            expected_fields: frontmatter keys every note should have (e.g. ["title", "type"])

        Returns:
            {total, compliant, gaps: [{path, missing_tags, missing_fields}]}
        """
        files = [
            e
            for e in self._files.values()
            if e["folder"] == folder or e["folder"].startswith(folder + "/")
        ]
        if not files:
            return {"total": 0, "compliant": 0, "gaps": [], "folder": folder}

        gaps = []
        for entry in files:
            missing_tags = []
            missing_fields = []
            if expected_tags:
                for tag in expected_tags:
                    if tag not in entry.get("tags", []):
                        missing_tags.append(tag)
            if expected_fields:
                props = entry.get("properties", {})
                for field in expected_fields:
                    if field not in props:
                        missing_fields.append(field)
            if missing_tags or missing_fields:
                gaps.append(
                    {
                        "path": entry["path"],
                        "name": entry["name"],
                        "missing_tags": missing_tags,
                        "missing_fields": missing_fields,
                    }
                )

        return {
            "total": len(files),
            "compliant": len(files) - len(gaps),
            "pct": round((len(files) - len(gaps)) / len(files) * 100) if files else 0,
            "gaps": gaps,
            "folder": folder,
        }

    def enrich(
        self, rel_path: str, add_tags: list[str] | None = None, defaults: dict | None = None
    ) -> bool:
        """Add missing tags and default field values to a vault note.

        Only adds — never overwrites existing values. Safe to run repeatedly.

        Args:
            rel_path: path to the note
            add_tags: tags to add if not already present
            defaults: {field: default_value} — only set if field is missing

        Returns:
            True if the note was modified, False if already compliant.
        """
        if not self._vault:
            return False
        abs_path = self._contained(rel_path)
        if abs_path is None or not abs_path.exists():
            return False
        self._warn_if_note_locked(rel_path)

        content = abs_path.read_text(encoding="utf-8")
        fm = _parse_fm(content)
        changed = False

        # Add missing tags
        if add_tags:
            existing_tags = fm.get("tags", [])
            if isinstance(existing_tags, str):
                existing_tags = [t.strip() for t in existing_tags.split(",") if t.strip()]
            for tag in add_tags:
                if tag not in existing_tags:
                    existing_tags.append(tag)
                    changed = True
            if changed:
                fm["tags"] = existing_tags

        # Add default field values (only if missing)
        if defaults:
            for key, default_val in defaults.items():
                if key not in fm:
                    fm[key] = default_val
                    changed = True

        if not changed:
            return False

        # Rewrite frontmatter, preserve body
        if content.startswith("---"):
            end = _fm_end(content)
            body = content[end + 3 :] if end > 0 else "\n" + content
        else:
            body = "\n" + content

        abs_path.write_text(_serialize_fm(fm) + body, encoding="utf-8")
        self._index_one(rel_path, abs_path)
        return True
