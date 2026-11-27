"""The personal-path substitution table: literal path => portable placeholder.

Two readers, one table. `sync_user_skills.py` scrubs a skill's personal paths
into placeholders before it may enter the tracked `skills/` tree, and
`check_skill_vault_sync.py` folds a vault copy the same way before comparing it
with the tracked copy, so both agree on what `{vault}` / `{home}` stand for on
every machine the table lists. Stdlib-only, so the lightweight checker does not
pay for an SDK import.

The table itself lives in `.eos-personal-subs` (a list of literals is a list of
the literals, so it stays out of any shipped file); the public snapshot drops it.
"""

from __future__ import annotations

from pathlib import Path

SUBS_FILE = Path(__file__).resolve().parent.parent / ".eos-personal-subs"


def load_subs(path: Path = SUBS_FILE) -> list[tuple[str, str]]:
    """Parse `literal => placeholder` lines; `#` comments and blanks skipped.

    Absent file → empty list. The sync treats that as "refuse to sync", the
    same as an empty pattern set: the public snapshot carries neither file.
    """
    if not path.exists():
        return []
    subs = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        old, sep, new = line.partition(" => ")
        if sep and old:
            subs.append((old, new.strip()))
    return subs


def scrub(text: str, subs: list[tuple[str, str]]) -> str:
    for old, new in subs:
        text = text.replace(old, new)
    return text
