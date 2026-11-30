"""Set the release version in `release.toml` AND `pyproject.toml`, in one step.

    python scripts/bump_version.py 0.9.3

`release.toml` is the source of truth; `pyproject.toml` declares a static
`[project].version`, which the build backend (hatchling) reads at build time,
so it has to carry the same literal. A bump used to be a hand edit of both, and
the release skill's bump step named only `release.toml`, so v0.9.0, v0.9.1 and
v0.9.2 shipped with `pyproject.toml` still at 0.8.1. This script is that step:
it rewrites the one `version = "..."` line in each file's own table
(`[release]`, `[project]`) and changes nothing else in either file.

Both new texts are parsed with `tomllib` and checked before anything is written,
so a line that only looked like the version key (inside a multi-line string,
say) is refused rather than corrupted. Each file is replaced whole from a temp
file beside it, so a failed write never leaves a file empty or half-written; if
the second replace fails, the first file is put back, and if even that fails
the error says the two files now disagree.

The version is `X.Y.Z` or `X.Y.Z-<label><n>` with a PEP 440 prerelease label
(`dev`, `a`/`alpha`, `b`/`beta`, `rc`), since hatchling rejects any other suffix.
A version lower than the current `release.toml` one is refused, in PEP 440
order (0.9.3-dev1 < 0.9.3-a1 < 0.9.3-b1 < 0.9.3-rc1 < 0.9.3-rc10 < 0.9.3); the
same version is allowed, which is how a drifted `pyproject.toml` is brought back
in line.

Exit 0 on success, 1 on refusal.
"""

from __future__ import annotations

import os
import re
import sys
import tempfile
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_version_sync import release_version  # noqa: E402

REPO = Path(__file__).resolve().parent.parent

VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:-(dev|a|alpha|b|beta|rc)(\d*))?$")
_LABEL_RANK = {"dev": 0, "a": 1, "alpha": 1, "b": 2, "beta": 2, "rc": 3}
_RELEASE_RANK = 4
# (file, the table whose `version` key is the release version)
TARGETS = (("release.toml", "release"), ("pyproject.toml", "project"))
_HEADER = re.compile(r"^\s*\[")
_TABLE = re.compile(r"^\s*\[\s*([^\[\]]+?)\s*\]\s*(?:#.*)?$")
_VERSION_LINE = re.compile(r'^(version\s*=\s*)"[^"]*"(.*)$')


def _order(version: str) -> tuple[int, ...]:
    """PEP 440 sort key for a ``VERSION_RE`` version; ``ValueError`` for any other."""
    m = VERSION_RE.match(version)
    if not m:
        raise ValueError(f"version must look like 0.9.3 or 0.9.3-rc1 (got {version!r})")
    major, minor, patch, label, n = m.groups()
    rank = _LABEL_RANK[label] if label else _RELEASE_RANK
    return int(major), int(minor), int(patch), rank, int(n or 0)


def _replace(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` via a temp file and ``os.replace``: never half-written."""
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        # newline="" keeps each file's own line endings.
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def set_table_version(text: str, table: str, version: str) -> str:
    """Return ``text`` with the ``version`` key of ``[table]`` set to ``version``.

    Only that table's own line changes, so a ``version`` key in another table
    (``[tool.x]``) is left alone. Raises ``ValueError`` when the table or its
    ``version`` line is not found, so a silent no-op cannot pass for a bump.
    """
    lines = text.splitlines(keepends=True)
    in_table = False
    for i, line in enumerate(lines):
        if _HEADER.match(line):
            m = _TABLE.match(line.rstrip("\r\n"))
            in_table = bool(m) and m.group(1) == table
            continue
        if in_table:
            m = _VERSION_LINE.match(line.rstrip("\r\n"))
            if m:
                ending = line[len(line.rstrip("\r\n")) :]
                lines[i] = f'{m.group(1)}"{version}"{m.group(2)}{ending}'
                return "".join(lines)
    raise ValueError(f'no `version = "..."` line under [{table}]')


def bump(version: str, repo: Path | None = None) -> None:
    """Write ``version`` into every file in ``TARGETS`` under ``repo``."""
    root = repo or REPO
    current = release_version(root)
    if _order(version) < _order(current):
        raise ValueError(f"{version} is lower than release.toml's {current}")

    planned: list[tuple[Path, str, str]] = []  # (path, old text, new text)
    for name, table in TARGETS:
        path = root / name
        # newline="" keeps each file's own line endings.
        with open(path, encoding="utf-8", newline="") as f:
            old = f.read()
        try:
            new = set_table_version(old, table, version)
            parsed = tomllib.loads(new)[table]["version"]
        except (ValueError, KeyError) as e:  # TOMLDecodeError is a ValueError
            raise ValueError(f"{name}: {e}") from None
        if parsed != version:
            raise ValueError(
                f"{name}: the line rewritten was not [{table}].version (it still reads {parsed})"
            )
        planned.append((path, old, new))

    written: list[tuple[Path, str]] = []
    try:
        for path, old, new in planned:
            _replace(path, new)
            written.append((path, old))
    except OSError as e:
        try:
            for path, old in written:
                _replace(path, old)
        except OSError as undo_error:
            bumped = ", ".join(p.name for p, _ in written)
            raise OSError(
                f"{e}; restoring {bumped} also failed ({undo_error}). The version files "
                f"now DISAGREE: fix by hand or re-run once the files are writable."
            ) from None
        undone = ", ".join(p.name for p, _ in written) or "nothing"
        raise OSError(f"{e} (restored: {undone})") from None


def main(argv: list[str] | None = None, repo: Path | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1 or args[0].startswith("-"):
        print("usage: python scripts/bump_version.py <version, e.g. 0.9.3>", file=sys.stderr)
        return 1
    version = args[0].removeprefix("v")
    try:
        bump(version, repo)
    except (OSError, ValueError) as e:
        print(f"bump_version: {e}", file=sys.stderr)
        return 1
    names = " + ".join(name for name, _ in TARGETS)
    print(f"version {version} written to {names}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
