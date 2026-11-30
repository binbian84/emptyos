"""File-index search providers — instant filename/path discovery, per OS.

The `search` capability's `"files"` domain does near-instant filename/path
lookups via each platform's native file index. Opt-in via
``self.search(q, domain="files")`` — NOT in the default chain, because the
default mode means "files whose *content* matches" (grep) whereas these match
the *name/path*. Different queries, so this lives in its own domain exactly
like Semble's ``"code"`` domain.

One shared base (`IndexedFileSearchProvider`) owns everything that's identical
across platforms — fail-closed root scoping, the content-mode fall-through,
the parse/post-filter/dedupe pipeline, the health shape. Each OS subclass
supplies only its binary name(s), an availability probe, and the argv builder:

| OS      | Backend            | Index        | Install                          |
|---------|--------------------|--------------|----------------------------------|
| Windows | Everything (es.exe)| live (MFT)   | voidtools CLI tools              |
| macOS   | mdfind (Spotlight) | live (OS)    | built-in                         |
| Linux   | fd                 | live (walk)  | `apt install fd-find` (fd/fdfind)|

Three deliberate restraints, shared by all backends:

1. **Filename/path only, never content.** A ``mode="content"`` call raises so
   the capability chain falls through to grep — the right tool for content.
2. **Scoped to allowed_roots, fail-closed.** A whole-machine index (Everything,
   Spotlight) is scoped both at the query level *and* post-filtered against
   ``allowed_roots`` so it can never leak filenames outside the user's
   vault/repo. With no roots the provider reports unavailable.
3. **No network surface.** We never use Everything's HTTP server (it exposes
   every indexed file for download by default). Local CLI/IPC only.

When the backend binary is missing or the OS doesn't match, ``available()``
returns False and the chain falls through to grep — the same graceful-
enhancement pattern as Semble / Playwright.

Every hit carries ``size`` / ``mtime`` / ``is_dir`` read from the filesystem
(``None`` when the file vanished between the index and the stat — absent, not
zero), and ``sort="modified" | "size" | "name"`` orders the result. Everything
sorts in the index, so with no ``glob`` (and a plain-extension ``type``, which
it filters itself) and no folder excluded, its top N are the true top N. An
active ``exclude`` list is a post-filter like any other, so it too is served
from the fetched window. Everywhere else the order
covers only the fetched window: 20 x ``limit`` lines per run, at most 2000 —
per root on Everything and mdfind, in total on fd (one run for all roots).

Selected by platform in setup.py; only the matching provider is registered.
"""

from __future__ import annotations

import asyncio
import fnmatch
import os
import re
import shutil
import stat
import sys
from pathlib import Path
from typing import Any

from emptyos.capabilities import Provider


# This repo's own runtime folders: machine output nobody looks for by name.
# `clients/*/build` is the mobile client's build output at any depth under
# `clients/` (fnmatch's `*` crosses `/`); a `docs/build` is left alone.
# `.tmp*` and `.codex-tmp` are scratch folders test runs and tools leave at the root.
REPO_RUNTIME_DIRS = ("data", "dist", "sandbox-*", "dogfood", "clients/*/build",
                     ".tmp*", ".codex-tmp")


def _absolute(folder: str) -> str:
    """`folder` as an absolute forward-slash path. The repo root arrives as the
    config file's parent, which is `.` when the daemon was started with a
    relative config path — and a pattern built on `.` matches no real folder."""
    try:
        full = Path(folder).resolve().as_posix()
    except (OSError, ValueError):
        full = str(folder).replace("\\", "/")
    # The result is the fixed part of an fnmatch pattern: a `[`, `?` or `*` in
    # the machine's own path must match itself.
    return re.sub(r"([\[?*])", r"[\1]", full)


def resolve_exclude(configured, *, tokens: dict, repo_root: str = "") -> list[str]:
    """The exclude list a provider is built with, from `[capabilities.search.files]`.

    ``configured`` unset (None) → the default folder names plus the repo's own
    runtime folders. A list REPLACES all of that — ``[]`` hides nothing — and an
    entry may open with a root token (``"repo/data"``), expanded from ``tokens``.
    """
    if configured is None:
        out = list(IndexedFileSearchProvider.DEFAULT_EXCLUDE)
        if repo_root:
            out += [f"{_absolute(repo_root)}/{d}" for d in REPO_RUNTIME_DIRS]
        return out
    out = []
    if isinstance(configured, str):
        configured = [configured]
    for entry in configured or []:
        head, sep, rest = str(entry).replace("\\", "/").partition("/")
        base = tokens.get(head)
        out.append(f"{_absolute(base)}/{rest}" if (sep and base) else str(entry))
    return out


class IndexedFileSearchProvider(Provider):
    """Base for filename/path index search. Subclass per OS.

    Shares the ``GrepSearchProvider.execute`` kwarg shape so callers don't
    branch. Filters the index can't express (``context``) are accepted and
    ignored; ``type`` (extension) and ``glob`` are applied as uniform
    post-filters so semantics are identical across all backends. Always local
    (``is_cloud`` is False via the ``Provider`` default with no ``host``).

    Subclass contract:
        _platforms            tuple of sys.platform prefixes this backend runs on
        _binary_names         tuple of executable names to look for on PATH
        _label                human name for messages
        _platform_reason      health reason when the OS doesn't match
        _missing_binary_reason  health reason when the binary isn't found
        _unreachable_reason   health reason when the binary is present but the
                              index/service isn't reachable (probe-based backends)
        _build_runs(...)      argv list(s) to run for a query
        _probe_reachable(...) optional — defaults to True (binary present = ready)
    """

    name: str = "indexed-file-search"

    # Subclass overrides.
    _platforms: tuple[str, ...] = ()
    _binary_names: tuple[str, ...] = ()
    _label: str = "file index"
    _platform_reason: str = "Unsupported platform for this backend."
    _missing_binary_reason: str = "Search binary not found."
    _unreachable_reason: str = "Search backend not reachable."

    # True when the backend orders results itself, so the first N it returns
    # are the true first N. False = sort only covers the fetched window.
    _engine_sorts: bool = False
    # True when an empty query + a sort lists a root ("recently modified").
    _supports_browse: bool = False
    # True when a non-zero exit means the backend failed (not "no matches").
    # Set only where measured: es.exe exits 0 on no match, 8 with no service.
    _nonzero_exit_is_failure: bool = False

    _MAX_FETCH = 2000  # per-run cap on lines kept (memory bound: x roots)
    # sort name -> (result field, descending). "name" sorts on the basename.
    _SORTS = {"modified": ("mtime", True), "size": ("size", True), "name": ("", False)}

    # Folders left out of every result unless a caller asks otherwise. A name
    # pattern matches a folder at ANY depth below a root; an entry holding a
    # path separator is an absolute folder (glob) — the caller's own machine
    # state, added by setup. The names are version control, tool caches and
    # editor state, listed one by one: a blanket `.*` also hid folders people
    # do search (`.github`, a tool's rules folder). Measured 2026-11-14 on a
    # repo root: 129 of the 200 newest files were under `.git` or the daemon's
    # `data/`, and the first file a person would recognise came 17th.
    DEFAULT_EXCLUDE: tuple[str, ...] = (
        ".git", ".hg", ".svn", ".venv", ".tox", ".cache", ".gradle", ".idea", ".vscode",
        ".obsidian", ".trash", ".pytest_cache", ".mypy_cache", ".ruff_cache",
        ".stversions", ".stfolder",        # a file-sync tool's old copies and marker
        "__pycache__", "node_modules",
    )

    def __init__(self, binary_path: str = "", allowed_roots: list[str] | None = None,
                 timeout: float = 10.0, exclude: list[str] | None = None):
        self._binary_path_cfg = binary_path or ""
        patterns = [str(e).replace("\\", "/").rstrip("/").lower()
                    for e in (self.DEFAULT_EXCLUDE if exclude is None else exclude) if e]
        self._exclude_names = [p for p in patterns if "/" not in p]
        self._exclude_dirs = [p for p in patterns if "/" in p]
        self._roots: list[Path] = []
        for r in allowed_roots or []:
            if r:
                try:
                    self._roots.append(Path(r).resolve())
                except (OSError, ValueError):
                    continue
        self._timeout = float(timeout)
        self._binary: str | None = None
        self._available_cached: bool | None = None

    # ── platform / binary resolution ──────────────────────────────────────
    def _supported_platform(self) -> bool:
        return any(sys.platform.startswith(p) for p in self._platforms)

    def _resolve_binary(self) -> str | None:
        if self._binary is not None:
            return self._binary or None
        if self._binary_path_cfg and Path(self._binary_path_cfg).is_file():
            self._binary = self._binary_path_cfg
            return self._binary
        for n in self._binary_names:
            found = shutil.which(n)
            if found:
                self._binary = found
                return found
        self._binary = ""  # sentinel: looked, found nothing
        return None

    def _within_roots(self, p: Path) -> bool:
        """True when ``p`` resolves inside one of the allowed roots.

        No roots → False (fail-closed): an unscoped whole-machine index is
        exactly the leak these providers exist to prevent.
        """
        return self._place(p) is not None

    def _place(self, p: Path) -> tuple[Path, Path] | None:
        """``(resolved path, the allowed root it is under)``, or None when it is
        under no root. No roots → None (fail-closed)."""
        if not self._roots:
            return None
        try:
            rp = p.resolve()
        except (OSError, ValueError):
            return None
        for root in self._roots:
            try:
                rp.relative_to(root)
                return rp, root
            except ValueError:
                continue
        return None

    def _is_excluded(self, rp: Path, root: Path) -> bool:
        """True when a FOLDER between ``root`` and the file is on the exclude
        list. Only folders below the root are judged — a root that itself sits
        under a dot-folder is the user's stated choice — and never the file's
        own name, so `.gitignore` at a root is still found."""
        if not (self._exclude_names or self._exclude_dirs):
            return False
        folder = root
        for part in rp.relative_to(root).parts[:-1]:
            folder = folder / part
            name = part.lower()
            if any(fnmatch.fnmatchcase(name, pat) for pat in self._exclude_names):
                return True
            if self._exclude_dirs:
                full = folder.as_posix().lower()
                if any(fnmatch.fnmatchcase(full, pat) for pat in self._exclude_dirs):
                    return True
        return False

    @staticmethod
    def _extensions(type: str) -> frozenset[str]:
        """`type` as a set of lowercase dotted extensions. One extension or
        several, separated by `;` or `,`: "pdf", ".PDF", "doc;docx"."""
        parts = re.split(r"[;,\s]+", type or "")
        return frozenset("." + p.lstrip(".").lower() for p in parts if p.strip("."))

    # ── availability ──────────────────────────────────────────────────────
    async def available(self) -> bool:
        if self._available_cached is not None:
            return self._available_cached
        self._available_cached = await self._probe()
        return self._available_cached

    async def _probe(self) -> bool:
        if not self._supported_platform():
            return False
        if not self._roots:  # fail-closed: never search the whole machine
            return False
        binary = self._resolve_binary()
        if not binary:
            return False
        return await self._probe_reachable(binary)

    async def _probe_reachable(self, binary: str) -> bool:
        """Backend-specific liveness check. Default: binary present = ready.

        Everything overrides this to ping the running service over IPC.
        """
        return True

    async def health(self) -> dict:
        if await self.available():
            return {"available": True, "reason": None, "recovery": None}
        if not self._supported_platform():
            reason = self._platform_reason
        elif not self._roots:
            reason = "No allowed_roots configured — refusing to search machine-wide."
        elif not self._resolve_binary():
            reason = self._missing_binary_reason
        else:
            reason = self._unreachable_reason
        return {
            "available": False,
            "reason": reason,
            "recovery": {
                "kind": "config",
                "path": "emptyos.toml",
                "section": "[capabilities.search.files]",
            },
        }

    # ── execution ─────────────────────────────────────────────────────────
    def _build_runs(
        self, binary: str, query: str, scope_roots: list[Path],
        case_insensitive: bool, fetch_limit: int, *, sort: str = "", type: str = "",
        exclude: bool = False,
    ) -> list[list[str]]:
        """Return one or more argv lists to run. Each must print one path/line.

        ``sort`` / ``type`` / ``exclude`` are hints a backend may push into its
        engine; the base re-sorts and re-filters the merged result either way.
        """
        raise NotImplementedError

    def _engine_excludes(self, root: Path) -> tuple[list[str], bool]:
        """``(query terms that make the engine leave excluded folders out of a
        search under ``root``, whether those terms cover the whole list)``.

        The base engine pushes nothing down: ``([], False)`` whenever there is
        a list, so the caller fetches a wider window and filters it here.
        The filter in ``_postfilter`` always runs; this only decides how much
        has to be fetched for it to be left with a full page."""
        return [], not (self._exclude_names or self._exclude_dirs)

    def _engine_filters_type(self, type: str) -> bool:
        """Whether the engine itself returns only files of ``type`` (so the
        first N it returns are N matches). The base engine does not."""
        return False

    @staticmethod
    def _stat(path: str) -> dict:
        """size / mtime / is_dir for one path; all None when it can't be read."""
        try:
            st = os.stat(path)
        except (OSError, ValueError):
            return {"size": None, "mtime": None, "is_dir": None}
        is_dir = stat.S_ISDIR(st.st_mode)
        return {"size": None if is_dir else st.st_size, "mtime": st.st_mtime, "is_dir": is_dir}

    @classmethod
    def _annotate(cls, rows: list[dict]) -> list[dict]:
        return [{**r, **cls._stat(r["path"])} for r in rows]

    @classmethod
    def _sorted(cls, rows: list[dict], sort: str) -> list[dict]:
        """Order annotated rows. A row with no value for the field goes last."""
        field, descending = cls._SORTS[sort]
        if not field:
            return sorted(rows, key=lambda r: Path(r["path"]).name.lower())
        known = [r for r in rows if r.get(field) is not None]
        unknown = [r for r in rows if r.get(field) is None]
        known.sort(key=lambda r: r[field], reverse=descending)
        return known + unknown

    @staticmethod
    def _passes_glob(p: Path, glob: str) -> bool:
        try:
            return bool(p.match(glob))
        except ValueError:
            return False

    async def execute(
        self,
        *,
        query: str,
        path: str = "",
        mode: str = "files_with_matches",
        case_insensitive: bool = True,
        glob: str = "",
        type: str = "",
        context: int = 0,  # accepted, ignored (no content lines)
        limit: int = 200,
        patterns: list[str] | None = None,  # accepted, ignored (a content tally)
        per_file: int = 8,                  # accepted, ignored (a content tally)
        no_ignore: bool = False,            # accepted, ignored (these never honour a .gitignore)
        sort: str = "",
        paths: list[str] | None = None,
        include_excluded: bool = False,
        **kwargs: Any,
    ) -> list[dict]:
        """Find files by name. Beyond the grep-compatible kwargs:

        ``type`` — one extension or several (``"pdf"``, ``"doc;docx"``).
        ``sort`` — ``modified`` | ``size`` | ``name``.
        ``paths`` — search only these folders (each inside an allowed root);
        ``path`` is the single-folder form.
        ``include_excluded`` — also return files under an excluded folder.
        """
        # Validate inputs before shelling out, so a bad-mode / out-of-scope call
        # raises the *right* error (→ falls through to grep) even when the
        # backend binary isn't installed.

        # These indexes match paths, not content — content/regex is grep's job.
        if mode == "content":
            raise RuntimeError(f"{self.name}: content search unsupported (use grep)")

        sort = (sort or "").strip().lower()
        if sort and sort not in self._SORTS:
            raise RuntimeError(
                f"{self.name}: unknown sort {sort!r} (use {', '.join(sorted(self._SORTS))})"
            )

        q = (query or "").strip()
        # An empty query lists a root — only meaningful in a stated order, and
        # only on a backend whose engine can produce that order.
        if not q and not (sort and self._supports_browse):
            raise RuntimeError(f"{self.name}: empty query")

        # Flag-injection guard: a query starting with "-" could be smuggled into
        # a backend's argv as an option — fd's --exec/-x runs a command per match
        # (RCE), mdfind's -live spins forever (DoS). All three backends do
        # substring matching, so a leading "-" is droppable, not a lost capability
        # (search "foo", not "-foo", still finds "-foo.txt"). fd also gets a `--`
        # separator below as defense in depth.
        # es.exe also reads a "/"-prefixed argument as a switch (`/ad`, and its
        # `-exit` / `-save-settings` family answer to `/exit` too — measured:
        # `/version` prints the version instead of searching). The query is one
        # argv element, so only its first character can make it a switch.
        if q.startswith(("-", "/")):
            raise RuntimeError(
                f"{self.name}: query may not start with '-' or '/' (flag-injection guard)"
            )

        # Resolve scope. An explicit path kwarg must sit inside the allowed roots
        # (raise → fall through to grep, mirroring Semble's out-of-scope guard).
        wanted = [p for p in ([path] if path else []) + list(paths or []) if p]
        if wanted:
            scope_roots = []
            for one in wanted:
                target = Path(one).resolve()
                if not self._within_roots(target):
                    raise RuntimeError(
                        f"{self.name}: path {target} is outside allowed roots {self._roots}"
                    )
                scope_roots.append(target)
        else:
            scope_roots = list(self._roots)
        if not scope_roots:
            raise RuntimeError(f"{self.name}: no scope roots (refusing machine-wide search)")
        exclude = not include_excluded

        binary = self._resolve_binary()
        if not binary:
            raise RuntimeError(f"{self.name}: {self._label} binary not available")

        limit = max(1, int(limit))
        # type/glob are uniform post-filters, so when they're active we overfetch
        # from the index and truncate after — otherwise a post-filter could drop
        # results below `limit` that the engine cap already excluded.
        # A sort the engine can't do is applied here, over what was fetched —
        # so that needs the same overfetch.
        # Excluded folders are dropped here too, after the engine's cap: the
        # newest files of a repo root are mostly `.git` objects. Where the
        # engine can leave them out itself (`_engine_excludes`) the first N are
        # already real files; only a list it cannot fully express needs the
        # wider fetch.
        # (Engine-side terms are lowercase, so a case-sensitive search does not
        # use them and filters here.)
        excluding = exclude and not (
            case_insensitive and all(self._engine_excludes(r)[1] for r in scope_roots))
        # The engine's order by NAME is not the order used here to merge the
        # roots (it compares digits and punctuation differently), so a page cut
        # at its first N and re-sorted is not the first N. Measured 2026-11-14:
        # 30 of 60 rows differed; with the wider window, 2. A name order reads
        # the wider window, which narrows the mismatch without removing it.
        excluding = excluding or sort == "name"
        # An extension the engine filters itself leaves nothing for the filter
        # here to drop, so it needs no wider fetch (measured 2026-11-14: a
        # Type-only listing took 2.1-2.8 s through the daemon, against 0.4 s
        # for the same listing without a type).
        typed = bool(type) and not (case_insensitive and self._engine_filters_type(type))
        overfetch = typed or bool(glob) or bool(sort and not self._engine_sorts) or excluding
        fetch_limit = min(limit * 20, self._MAX_FETCH) if overfetch else limit

        runs = self._build_runs(
            binary, q, scope_roots, case_insensitive, fetch_limit, sort=sort, type=type,
            exclude=exclude,
        )

        async def one_run(argv: list[str]) -> list[str]:
            proc = None
            try:
                proc = await asyncio.create_subprocess_exec(
                    *argv,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=self._timeout)
            except (asyncio.TimeoutError, OSError) as e:
                raise RuntimeError(f"{self.name}: {self._label} call failed ({e})") from e
            finally:
                # A run that timed out, or was cancelled (a sibling failed, the
                # caller gave up), must not be left running — killed, then
                # reaped so its pipes are closed with it.
                if proc is not None and proc.returncode is None:
                    try:
                        proc.kill()
                    except ProcessLookupError:
                        pass
                    try:
                        await asyncio.wait_for(proc.wait(), timeout=2.0)
                    except (asyncio.TimeoutError, OSError):
                        pass
            # A failed run printed nothing; reading that as "no files match"
            # would hide a stopped index. Raise so the chain reports it.
            if self._nonzero_exit_is_failure and proc.returncode:
                raise RuntimeError(
                    f"{self.name}: {self._label} exited {proc.returncode} — is the index running?"
                )
            # Cap per run, never across runs: stopping after a full first root
            # would leave a later root's newer/larger files out of a sort.
            return stdout.decode(errors="replace").splitlines()[:fetch_limit]

        # One run per root, side by side (the roots are independent); the
        # results are joined in root order, as when they ran one after another.
        # `gather` alone would let the others run on after one fails: cancel
        # them, and wait until each has killed its process.
        tasks = [asyncio.ensure_future(one_run(argv)) for argv in runs]
        try:
            per_run = await asyncio.gather(*tasks)
        except BaseException:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        raw: list[str] = [line for lines in per_run for line in lines]

        # The filter resolves every fetched line (up to 2000 per root): off the loop.
        if not sort:
            rows = await asyncio.to_thread(
                self._postfilter, raw, type=type, glob=glob, limit=limit, exclude=exclude)
            # Metadata is a courtesy here: if the stats stall (an offline
            # network or cloud root), answer with the paths and unknown metadata.
            return await self._annotate_bounded(rows) or [
                {**r, "size": None, "mtime": None, "is_dir": None} for r in rows
            ]
        rows = await asyncio.to_thread(
            self._postfilter, raw, type=type, glob=glob, limit=max(len(raw), 1), exclude=exclude)
        annotated = await self._annotate_bounded(rows)
        if annotated is None and rows:  # can't order what couldn't be read
            raise RuntimeError(f"{self.name}: reading file dates timed out")
        return self._sorted(annotated or [], sort)[:limit]

    async def _annotate_bounded(self, rows: list[dict]) -> list[dict] | None:
        """Stat ``rows`` off the event loop; None when it outruns the timeout."""
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(self._annotate, rows), timeout=self._timeout
            )
        except asyncio.TimeoutError:
            return None

    def _postfilter(self, raw: list[str], *, type: str, glob: str, limit: int,
                    exclude: bool = True) -> list[dict]:
        """Parse raw path lines → scoped, filtered, deduped, capped.

        Pure given ``self._roots`` — the precise scope enforcement (engine-level
        scoping is coarse), the excluded-folder filter, extension + glob
        filtering, dedup, and final cap.
        """
        exts = self._extensions(type)
        out: list[dict] = []
        seen: set[str] = set()
        for line in raw:
            line = line.strip()
            if not line:
                continue
            p = Path(line)
            # A result is an absolute path. Anything else is tool chatter (a
            # count, a version) that would otherwise resolve against the cwd.
            if not p.is_absolute():
                continue
            placed = self._place(p)     # precise scope enforcement
            if placed is None:
                continue
            if exclude and self._is_excluded(*placed):
                continue
            if exts and p.suffix.lower() not in exts:
                continue
            if glob and not self._passes_glob(p, glob):
                continue
            key = str(p)
            if key in seen:
                continue
            seen.add(key)
            out.append({"path": key})
            if len(out) >= limit:
                break
        return out


class EverythingSearchProvider(IndexedFileSearchProvider):
    """Windows — voidtools Everything via `es.exe` (live NTFS/MFT index)."""

    name = "everything"
    _label = "Everything"
    _platforms = ("win32",)
    _binary_names = ("es", "es.exe")
    _platform_reason = "Everything is Windows-only (es.exe + the Everything service)."
    _missing_binary_reason = (
        "es.exe not found — install Everything's command-line tools from voidtools."
    )
    _unreachable_reason = "Everything service not reachable — is Everything running?"
    _engine_sorts = True
    _supports_browse = True
    _nonzero_exit_is_failure = True
    _ES_SORTS = {
        "modified": "date-modified-descending",
        "size": "size-descending",
        "name": "name-ascending",
    }

    # es.exe writes paths in the console code page and turns every character
    # outside it into `?`, so a name in another script comes back as a path
    # that does not exist: no size, no date, and it cannot be shown or opened.
    # Measured 2026-11-14 on a vault with Chinese note names: 134 of its 300
    # newest files. `-cp 65001` makes the output UTF-8. A build that does not
    # know the switch exits 6 ("Unknown switch"), which the probe below reads,
    # so such a build keeps working as before (with the lossy names).
    _UTF8_ARGS = ("-cp", "65001")
    _utf8_output = True

    async def _probe_reachable(self, binary: str) -> bool:
        # Query the *running* Everything instance over IPC; a non-zero exit
        # means it isn't indexed/reachable right now.
        async def version(*switches: str) -> int | None:
            """The exit code, or None when the call never finished."""
            try:
                proc = await asyncio.create_subprocess_exec(
                    binary, *switches, "-get-everything-version",
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                )
                await asyncio.wait_for(proc.communicate(), timeout=5.0)
                return proc.returncode
            except (asyncio.TimeoutError, OSError):
                return None

        with_switch = await version(*self._UTF8_ARGS)
        if with_switch == 0:
            self._utf8_output = True
            return True
        reachable = await version() == 0
        # Only a build that ANSWERED and refused the switch turns UTF-8 off; a
        # slow first call must not downgrade every later search.
        self._utf8_output = not (reachable and with_switch is not None)
        return reachable

    def _engine_excludes(self, root: Path) -> tuple[list[str], bool]:
        """A folder NAME becomes ``!*\\name\\*`` (that folder at any depth) and
        an absolute folder ``!d:\\repo\\data\\*``.

        The rule is that a term may never drop a file the filter would keep,
        so only an entry whose term means exactly what the filter means is
        handed over. Everything else stays with the filter and makes the
        answer "not the whole list":
        - a name that is not plain letters, digits, ``.``, ``_`` and ``-``: a
          wildcard in a name crosses ``\\`` in the engine (``a*b`` would drop
          ``a\\x\\b``) but not in the filter, and a space or operator would be
          read as query syntax — quoting does not survive the command line
          (measured: a quoted term excluded nothing, or everything);
        - a name that is also a folder ABOVE the searched one — the filter
          judges folders below the root only, the term would judge the whole
          path;
        - an absolute entry whose plain part (before its first wildcard) does
          not reach INTO the searched folder (`<root>/…`): an entry naming
          the root itself, a folder above it, or a wildcard at the root's own
          name would make the engine drop the whole root;
        - an absolute entry with a space, an escaped glob character (``[x]``)
          or anything else outside the safe set.
        An absolute entry that cannot match under ``root`` at all (another
        root's folder) is simply skipped."""
        root_low = root.as_posix().lower().rstrip("/")
        above = [seg for seg in root_low.split("/") if seg]
        terms, complete = [], True
        for name in self._exclude_names:
            if re.fullmatch(r"[a-z0-9._-]+", name) and name not in above:
                terms.append("!*\\" + name + "\\*")
            else:
                complete = False
        here = root_low + "/"
        for folder in self._exclude_dirs:
            fixed = re.split(r"[*?\[]", folder, maxsplit=1)[0]
            if not (here.startswith(fixed) or fixed.startswith(here)):
                continue                                  # another root's folder
            if fixed.startswith(here) and re.fullmatch(r"[a-z0-9._*?:/-]+", folder):
                terms.append("!" + folder.replace("/", "\\") + "\\*")
            else:
                complete = False
        return terms, complete

    def _engine_filters_type(self, type: str) -> bool:
        # Plain extensions travel as one `ext:a;b` term; anything else (a dot
        # inside, another character) is left to the filter.
        exts = [e[1:] for e in self._extensions(type)]
        return bool(exts) and all(re.fullmatch(r"[a-z0-9]+", e) for e in exts)

    def _build_runs(self, binary, query, scope_roots, case_insensitive, fetch_limit,
                    *, sort="", type="", exclude=False):
        # es.exe scopes with the `-path <dir>` flag (one dir each), so one run per
        # root — the base merges them. The `path:` query modifier / `<..>` grouping
        # silently returns nothing against a real es.exe, so `-path` is the only
        # reliable form. The base's _within_roots post-filter stays the precise
        # backstop. The query is a trailing positional; the execute() flag-injection
        # guard keeps a "-"-prefixed query from being parsed as an option.
        # `-sort` makes each root's first N the true first N; the base re-sorts
        # the merge. Plain extensions are pushed down as one `ext:a;b` term (the
        # form es.exe's own help shows) so the engine cap counts only matching
        # files; the base still post-filters.
        # An excluded folder becomes a `!<wildcard>` term (measured 2026-11-14:
        # 337 of a repo root's newest 400 files were excluded ones; with the
        # terms, none, in the same 0.1 s). A term always starts with `!`, so it
        # is never read as a switch.
        exts = sorted(e[1:] for e in self._extensions(type))
        pushdown = self._engine_filters_type(type)
        runs = []
        for r in scope_roots:
            cmd = [binary, *(self._UTF8_ARGS if self._utf8_output else ()),
                   "-n", str(fetch_limit), "-path", str(r)]
            # Terms are lowercase; under `-case` they would stop matching.
            if exclude and case_insensitive:
                cmd += self._engine_excludes(r)[0]
            if not case_insensitive:
                cmd.append("-case")  # es default is case-insensitive; -case = match case
            if sort in self._ES_SORTS:
                cmd += ["-sort", self._ES_SORTS[sort]]
            if pushdown:
                cmd.append("ext:" + ";".join(exts))
            if query:  # empty = list the root (browse)
                cmd.append(query)
            runs.append(cmd)
        return runs


class MdfindSearchProvider(IndexedFileSearchProvider):
    """macOS — `mdfind` (Spotlight, live OS-maintained index). Built-in."""

    name = "mdfind"
    _label = "mdfind"
    _platforms = ("darwin",)
    _binary_names = ("mdfind",)
    _platform_reason = "mdfind/Spotlight is macOS-only."
    _missing_binary_reason = "mdfind not found (it ships with macOS)."
    _unreachable_reason = "Spotlight not reachable."

    def _build_runs(self, binary, query, scope_roots, case_insensitive, fetch_limit,
                    *, sort="", type="", exclude=False):
        # `-onlyin` takes a single dir, so one run per root; the base merges them.
        # Spotlight is inherently case-insensitive, so case_insensitive is ignored.
        # No `-n` flag — the base keeps at most the fetch limit per run.
        # The query can't start with "-" (base execute() flag-injection guard), so
        # it can't be smuggled past `-name` as an mdfind option — no `--` needed
        # here (mdfind's `--` support is undocumented; relying on the base guard).
        return [[binary, "-onlyin", str(r), "-name", query] for r in scope_roots]


class FdSearchProvider(IndexedFileSearchProvider):
    """Linux — `fd` (live filesystem walk, always fresh). `apt install fd-find`.

    Debian/Ubuntu install the binary as ``fdfind`` (the ``fd`` name collides
    with another package), so both names are probed. Configured for coverage
    parity with the whole-machine indexers: ``--hidden --no-ignore`` so it
    surfaces the same files Everything/Spotlight would, rather than respecting
    ``.gitignore`` (which those backends don't know about).
    """

    name = "fd"
    _label = "fd"
    _platforms = ("linux",)
    _binary_names = ("fd", "fdfind")
    _platform_reason = "the fd backend is used on Linux here."
    _missing_binary_reason = "fd not found — install it (apt: fd-find → 'fdfind')."
    _unreachable_reason = "fd not runnable."

    def _build_runs(self, binary, query, scope_roots, case_insensitive, fetch_limit,
                    *, sort="", type="", exclude=False):
        cmd = [
            binary,
            "--max-results", str(fetch_limit),
            "--color", "never",
            "--fixed-strings",   # literal substring, not regex
            "--hidden",          # match Spotlight/Everything coverage
            "--no-ignore",       # don't honor .gitignore (the indexers don't either)
        ]
        cmd.append("--ignore-case" if case_insensitive else "--case-sensitive")
        cmd.append("--")  # stop option parsing — pattern + roots are positional
        cmd.append(query)
        cmd += [str(r) for r in scope_roots]  # fd accepts multiple search paths
        return [cmd]
