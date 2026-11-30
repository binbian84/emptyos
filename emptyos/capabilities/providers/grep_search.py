"""Grep search provider — ripgrep-backed, with content mode and filters."""

from __future__ import annotations

import asyncio
import re
import shutil
from pathlib import Path

from emptyos.capabilities import Provider

# path:lineno:text for match, path-lineno-text for context. On Windows the
# path itself contains a drive colon (`D:\...`), so we anchor on the
# `:<digits>:` or `-<digits>-` separator between path and line number.
_RG_LINE_RE = re.compile(r"^(?P<path>.+?)(?P<sep>[:\-])(?P<lineno>\d+)(?P=sep)(?P<text>.*)$")


class GrepSearchProvider(Provider):
    """Search files using ripgrep (rg) or grep.

    Three modes:
        mode="files_with_matches" (default) — returns [{"path": str}, ...]
        mode="content"                      — returns [{"path": str, "line_number": int, "text": str}, ...]
        mode="tally"                        — one pass for the fixed strings `patterns=[...]`; returns a
                                              header row {"tally": True} then [{"path": str, "matches":
                                              {matched text (casefolded): times}, "truncated": bool}, ...],
                                              one per matching file. `per_file` bounds the lines read per
                                              file. A run that fails, is too large or too slow, or has no
                                              ripgrep, answers [{"tally": False, "reason": str}] — it
                                              never raises.

    Filters (mode-agnostic):
        case_insensitive: bool = True   — rg -i
        glob: str = ""                  — rg --glob <pat>
        type: str = ""                  — rg --type <name>   (e.g. 'py', 'md')
        no_ignore: bool = False         — rg --no-ignore: read files a .gitignore leaves out
                                          (a vault kept in git ignores whole note folders)
        context: int = 0                — rg -C <n>  (content mode only)
        limit: int = 200                — cap on result count

    Falls back to `grep -rl` when ripgrep is unavailable (files mode only —
    `grep` doesn't give the same structured content output).
    """

    name = "grep"

    def __init__(self, base_path: str = ""):
        self.base_path = Path(base_path) if base_path else None
        self._cmd: str | None = None

    async def available(self) -> bool:
        if shutil.which("rg"):
            self._cmd = "rg"
            return True
        if shutil.which("grep"):
            self._cmd = "grep"
            return True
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
        context: int = 0,
        limit: int = 200,
        patterns: list[str] | None = None,
        per_file: int = 8,
        no_ignore: bool = False,
        **kwargs,
    ) -> list[dict]:
        search_path = path or (str(self.base_path) if self.base_path else ".")
        limit = max(1, int(limit))

        if self._cmd == "rg":
            cmd = ["rg"]
            if case_insensitive:
                cmd.append("-i")
            if glob:
                cmd += ["--glob", glob]
            if type:
                cmd += ["--type", type]
            if no_ignore:
                cmd.append("--no-ignore")

            if mode == "content":
                # --with-filename forces the path prefix even on single-file
                # searches, so our parser has a consistent shape.
                cmd += ["-n", "--no-heading", "--with-filename"]
                if context > 0:
                    cmd += ["-C", str(int(context))]
                cmd += ["--", query, search_path]
            elif mode == "tally":
                # ONE pass for several words: print each match's own text (`-o`)
                # with its line number, after its file (`-0` ends the path with
                # a NUL, since a path and a match may both hold a colon), so
                # the caller learns which words each file holds without a pass
                # per word. The words are fixed strings (`-F`), never regexes;
                # `--regexp=<p>` keeps one that starts with `-` a pattern.
                # `--max-count` bounds the LINES taken per file — the counts
                # are lower bounds, and a file that reached the bound says so.
                wanted = [p for p in (patterns or [query]) if p]
                if not wanted:          # with no pattern ripgrep would wait on stdin
                    return [dict(_TALLY_OK)]
                per_file = max(1, int(per_file))
                if len(wanted) == 1:
                    # One word needs no "which word": ripgrep counts it itself,
                    # one line per file — exact, and a fraction of the output.
                    cmd += ["-F", "--count-matches", "--with-filename", "-0",
                            f"--regexp={wanted[0]}", "--", search_path]
                    return await _run_tally(cmd, limit, per_file, counted=wanted[0])
                cmd += ["-F", "-o", "-0", "-n", "--no-heading", "--with-filename",
                        "--max-count", str(per_file)]
                cmd += [f"--regexp={p}" for p in wanted]
                cmd += ["--", search_path]
                return await _run_tally(cmd, limit, per_file)
            else:
                # `--` ends the options: the query is caller text, often a
                # user's, and one starting with `-` would otherwise be parsed
                # as a ripgrep flag — `--pre=<program>` runs a program.
                cmd += ["-l", "--", query, search_path]

            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, _ = await proc.communicate()
            text = stdout.decode(errors="replace")

            if mode == "content":
                return _parse_content_lines(text, limit)
            return _parse_file_list(text, limit)

        if mode == "tally":
            # Answered, not raised: a raise would hand the question to the next
            # provider in the chain, which in a terminal is the person.
            return [_tally_failed("a tally needs ripgrep")]
        # grep fallback — files-mode only
        cmd = ["grep", "-rl"]
        if case_insensitive:
            cmd.append("-i")
        cmd += ["--", query, search_path]   # same option-injection guard as rg
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await proc.communicate()
        return _parse_file_list(stdout.decode(errors="replace"), limit)


def _parse_file_list(text: str, limit: int) -> list[dict]:
    out = []
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("{"):
            out.append({"path": line})
            if len(out) >= limit:
                break
    return out


# A tally answers with a header row first, so that "no file matches" (the
# header alone) cannot be mistaken for "this provider keeps no tally" (no
# header at all — a provider that ignored the mode).
_TALLY_OK = {"path": "", "tally": True}
# Bounds on one tally run. A common word prints a line per match, so the
# output has to be cut off somewhere: past either bound the run is stopped and
# reported as failed, and the caller searches another way. Judgment values —
# measured 2026-11-14 on a 24,805-note vault, three ordinary words printed
# 19 MB in 0.55 s; a single letter or a regex `.` would print hundreds of MB.
_TALLY_MAX_BYTES = 48 * 1024 * 1024
_TALLY_TIMEOUT_S = 20.0


def _tally_failed(reason: str) -> dict:
    return {"path": "", "tally": False, "reason": reason}


async def _run_tally(cmd: list[str], limit: int, per_file: int, counted: str = "") -> list[dict]:
    """Run one tally and parse it. Never raises for a failed run: the answer
    is a single `{"tally": False, "reason"}` row. `counted` names the one word
    of a count run (`path NUL count` lines) instead of a match-text run."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    except OSError as e:
        return [_tally_failed(f"ripgrep could not be started ({e})")]
    chunks: list[bytes] = []
    size, failed = 0, ""
    try:
        async with asyncio.timeout(_TALLY_TIMEOUT_S):
            while True:
                chunk = await proc.stdout.read(1 << 20)
                if not chunk:
                    break
                size += len(chunk)
                if size > _TALLY_MAX_BYTES:
                    failed = "the answer was too large"
                    break
                chunks.append(chunk)
            if not failed:
                await proc.wait()
    except TimeoutError:
        failed = "the search took too long"
    finally:
        # Stopped early, timed out or cancelled: the process must not run on.
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except (asyncio.TimeoutError, OSError):
                pass
    # 1 = no match. 2 = an error somewhere — with output, that is one file it
    # could not read among the many it did (a locked or denied note), and the
    # matches printed are good; with no output it is a run that failed.
    if not failed and proc.returncode not in (0, 1) and not (proc.returncode == 2 and chunks):
        failed = f"ripgrep exited {proc.returncode}"
    if failed:
        return [_tally_failed(failed)]
    # Tens of MB for a common word: parse off the event loop.
    if counted:
        return await asyncio.to_thread(_parse_counts, b"".join(chunks), limit, counted)
    return await asyncio.to_thread(_parse_tally, b"".join(chunks), limit, per_file)


def _parse_counts(stdout: bytes, limit: int, word: str) -> list[dict]:
    """Parse `rg --count-matches -0` output (`path NUL count NEWLINE` per file)
    into the same rows a tally gives, for the one `word` counted. The counts
    are exact, so no row is `truncated`."""
    key = word.casefold()
    out = [dict(_TALLY_OK)]
    for raw in stdout.split(b"\n"):
        path, sep, count = raw.partition(b"\0")
        count = count.strip()
        if not sep or not path or not count.isdigit():
            continue
        if len(out) > limit:
            break
        out.append({"path": path.decode("utf-8", errors="replace"),
                    "matches": {key: int(count[:9])}, "truncated": False})
    return out


def _parse_tally(stdout: bytes, limit: int, per_file: int = 0) -> list[dict]:
    """Parse `rg -o -0 -n` output (`path NUL line:match NEWLINE` per match) into
    the header row plus one row per file:
    `{"path", "matches": {casefolded match text: times seen}, "truncated"}`.

    `truncated` is True when the file reached `per_file` matching lines — it
    may hold more matches, and other words, than were seen. Files keep the
    order ripgrep printed them in; at most `limit` files."""
    files: dict[bytes, list] = {}          # path -> [matches, lines seen, last line number]
    for raw in stdout.split(b"\n"):
        path, sep, rest = raw.partition(b"\0")
        number, colon, match = rest.partition(b":")
        if not sep or not colon or not path:
            continue
        entry = files.get(path)
        if entry is None:
            if len(files) >= limit:
                continue
            entry = files[path] = [{}, 0, b""]
        if number != entry[2]:
            entry[1] += 1
            entry[2] = number
        match = match.rstrip(b"\r")
        entry[0][match] = entry[0].get(match, 0) + 1
    out = [dict(_TALLY_OK)]
    for path, (seen, lines, _last) in files.items():
        matches: dict[str, int] = {}
        for match, n in seen.items():
            key = match.decode("utf-8", errors="replace").casefold()
            matches[key] = matches.get(key, 0) + n
        out.append({"path": path.decode("utf-8", errors="replace"), "matches": matches,
                    "truncated": bool(per_file) and lines >= per_file})
    return out


def _parse_content_lines(text: str, limit: int) -> list[dict]:
    """Parse `rg -n --no-heading` output: `path:line:text` or `path-line-text` (context).

    Uses a regex that tolerates Windows drive letters in the path (which
    contain their own `:`). `--` lines between context groups are skipped.
    """
    out = []
    for raw in text.splitlines():
        if not raw.strip() or raw.strip() == "--":
            continue
        m = _RG_LINE_RE.match(raw)
        if not m:
            continue
        out.append(
            {
                "path": m.group("path"),
                "line_number": int(m.group("lineno")),
                "text": m.group("text"),
            }
        )
        if len(out) >= limit:
            break
    return out
