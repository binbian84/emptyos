#!/usr/bin/env python3
"""sync_user_skills.py — mirror user-global skills into the bundled repo tree, safely.

The product skills (`creative-*`, `life-*`, `tool-*`, `vault-*`, `dev-*`) are
authored in the per-machine store at `~/.claude/skills/` and mirrored into the
git-tracked `skills/` tree so a fresh clone ships them. That copy has to strip
personal absolute paths (the vault root, the home directory) — CLAUDE.md rule 13.
The substitution table lives in `.eos-personal-subs`, not here: a table of
literals is a list of the literals, and in this file it shipped publicly.

Doing it as two steps (copy, then scrub) is what leaked personal paths into
commit 97364cc6: a later copy re-introduced paths a prior scrub had removed, and
nothing re-checked before the commit. So this script fuses them — a file is
scrubbed **in memory** and then **verified against `.eos-personal`** (via the same
`emptyos.sdk.personal_patterns` loader `check-personal.py` uses, so the two can
never disagree) before it is allowed to touch the disk. A file that still matches
a pattern is refused, not written, and reported. Order can no longer be gotten wrong.

Never copied: `*-memory.md` (living per-machine state — see the living-memory
sidecar convention in `~/.claude/skills/_skills-index.md`) and runtime caches.
Only skills that already exist in BOTH trees are synced; this never creates a new
bundled skill (that's a deliberate act — the repo decides what it ships).

Usage:
    python scripts/sync_user_skills.py             # sync every shared skill
    python scripts/sync_user_skills.py <id> [<id>] # sync named skills only
    python scripts/sync_user_skills.py --check     # report drift, write nothing (exit 1 on drift)

A bundled file is KEPT, never overwritten, when copying the user text over it
would move a line the bundled copy hides inside `<!-- public-exclude -->` …
`<!-- /public-exclude -->` into the public text (see `exposed_lines`; hidden and
public are computed with the release filter's own pattern). That is the one
repo-side edit this script protects: any other edit made in the repo instead of
the user store is still overwritten by a sync, so make skill edits in the user
store (or both). Only top-level `*.md` files are synced; files under
`references/` and other subfolders are compared and reported, never copied.

Registered in `scripts/preflight.py` (scope `skills`, gate=False) as the
bundled<->user drift check — 2026-09-12, when a skills audit found that pair was
the only skill mirror nothing watched, and it is the one that decides what a fresh
clone ships. Advisory and `skills`-scope only, never `docs`, because the
user-global store is machine-specific: it is absent on CI and on any other machine,
where `main()` prints "no user-global skill store" and returns 0. Direction of a
real drift stays a human call, exactly as `check_skill_vault_sync.py` documents for
its own pair.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from emptyos.sdk.personal_patterns import load as load_personal_patterns  # noqa: E402
from emptyos.sdk.release_filter import public_exclude_re, visibility_of  # noqa: E402

GLOBAL = Path.home() / ".claude" / "skills"
BUNDLED = ROOT / "skills"

# Personal absolute paths → portable placeholders. The bundled copy is read by
# people whose vault/home live elsewhere, so a literal path is wrong for them
# even setting the leak aside. The table and its two helpers live in
# personal_subs.py, shared with check_skill_vault_sync.py.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from personal_subs import SUBS_FILE, load_subs, scrub  # noqa: E402,F401

SKIP_SUFFIXES = ("-memory.md",)

# `<!-- public-exclude -->` … `<!-- /public-exclude -->` marks what the release
# filter strips from the public snapshot. Markers are usually added in the repo,
# so copying the user text over a marked bundled file deletes them and publishes
# what they hid: measured 2026-10-14, four bundled skills (22 marked blocks)
# would have lost theirs to one full sync. Counting markers does not catch it —
# a moved closing marker, or a user copy that mentions the markers in prose,
# keeps the count — so the guard asks the real question: would any line hidden
# now be public after the copy? It uses the release filter's own pattern, read
# from scripts/release-public.py so the two can never disagree on what a
# marker is.
RELEASE_SCRIPT = ROOT / "scripts" / "release-public.py"
_MARKER = re.compile(r"<!--\s*/?public-exclude\s*-->")


def release_exclude_re() -> re.Pattern:
    """``_PUBLIC_EXCLUDE_RE`` from release-public.py (shared reader: ``release_filter.public_exclude_re``).
    Fails loudly when it is not there: a guard that cannot read its pattern guards nothing."""
    return public_exclude_re(RELEASE_SCRIPT)


MIN_FRAGMENT = 8      # shorter hidden pieces ("with", "```", "|---|") are noise, not a secret
# A line that is only markup (a fence opener, an HTML tag) is not a secret either, and a
# public copy of one elsewhere would otherwise keep the file blocked on every run.
_MARKUP_ONLY = re.compile(r"```[\w+-]*|</?[A-Za-z][^>]*>")


def _flat(text: str) -> str:
    """Whitespace runs as one space: the user copy may wrap the same sentence elsewhere."""
    return re.sub(r"\s+", " ", text)


def _fragments(block: str) -> set[str]:
    """The pieces of one hidden block worth guarding: each line of it (markers removed), stripped,
    at least MIN_FRAGMENT long, holding a letter or digit, and not markup alone."""
    return {_flat(f) for ln in _MARKER.sub("", block).splitlines()
            if len(f := ln.strip()) >= MIN_FRAGMENT and any(c.isalnum() for c in f)
            and not _MARKUP_ONLY.fullmatch(f)}


def exposed_lines(bundled_text: str, user_text: str, exclude: re.Pattern) -> list[str]:
    """Pieces the bundled copy hides that copying ``user_text`` over it would make public.

    Substrings, not whole lines: 15 of the 29 real blocks open or close mid-line, so the
    hidden piece is part of a line, never a line of its own (hostile review, 2026-10-14).
    A piece already public somewhere in the bundled copy is not an exposure. Both sides are
    compared with whitespace collapsed, so a copy wrapped at other line breaks still matches."""
    public_now = _flat(exclude.sub("", bundled_text))
    public_after = _flat(exclude.sub("", user_text))
    hidden = {f for m in exclude.finditer(bundled_text) for f in _fragments(m.group(0))}
    return sorted(f for f in hidden if f in public_after and f not in public_now)


def residue(text: str, patterns) -> list[str]:
    """Personal patterns still present after scrubbing. Empty means safe to write."""
    return [rx.pattern for rx in patterns if rx.search(text)]


def _is_gitignored(d: Path) -> bool:
    """True for skills the repo deliberately never ships (`.gitignore` entries).

    Some product skills are personal by design — they name the user, their employer,
    their CV. Those live only in the user-global store and are gitignored in the
    bundled tree, so `check-personal.py` (tracked files only) rightly ignores them.
    Syncing them would be pointless and would trip the residue guard on content
    that is perfectly legal where it lives.
    """
    return (
        subprocess.run(
            ["git", "check-ignore", "-q", str(d)], cwd=ROOT, capture_output=True
        ).returncode
        == 0
    )


def _shared_slugs() -> list[str]:
    if not BUNDLED.is_dir() or not GLOBAL.is_dir():
        return []
    return sorted(
        p.name
        for p in BUNDLED.iterdir()
        if p.is_dir() and (GLOBAL / p.name).is_dir() and not _is_gitignored(p)
    )


def sync(slug: str, patterns, subs, *, check_only: bool, exclude: re.Pattern | None = None) -> tuple[int, int, int]:
    """Returns (changed, refused, kept-because-the-copy-would-publish-hidden-text) counts for one skill."""
    exclude = exclude or release_exclude_re()
    src, dst = GLOBAL / slug, BUNDLED / slug
    changed = refused = newer = 0
    for f in sorted(src.glob("*.md")):
        if f.name.endswith(SKIP_SUFFIXES):
            continue
        text = scrub(f.read_text(encoding="utf-8"), subs)
        if leaks := residue(text, patterns):
            print(f"  REFUSED {slug}/{f.name} — personal pattern survives scrub: {', '.join(leaks)}")
            refused += 1
            continue
        out = dst / f.name
        current = out.read_text(encoding="utf-8") if out.exists() else None
        if current == text:
            continue
        if current is not None and (was := visibility_of(current)) != (now := visibility_of(text)):
            print(f"  KEPT {slug}/{f.name} — the copy would change its visibility from {was!r} to {now!r}; "
                  f"set it in {src / f.name} to match, or change both on purpose")
            newer += 1
            continue
        if current is not None and (exposed := exposed_lines(current, text, exclude)):
            print(f"  KEPT {slug}/{f.name} — copying the user text would publish {len(exposed)} line(s) the "
                  f"bundled copy hides in public-exclude blocks (first: {exposed[0][:60]!r}); port the "
                  f"bundled edit into {src / f.name} first")
            newer += 1
            continue
        changed += 1
        verb = "would update" if check_only else ("update" if out.exists() else "create")
        print(f"  {verb} {slug}/{f.name}")
        if not check_only:
            out.write_text(text, encoding="utf-8")
    return changed, refused, newer


SCRIPT_SUFFIXES = (".py", ".js", ".mjs", ".sh", ".ps1", ".bat")


def script_drift(slug: str, subs=None) -> list[str]:
    """Non-markdown files (bundled scripts) that differ between the two trees.

    ``sync()`` copies only ``*.md``, so until 2026-10-05 a skill whose SKILL.md
    was synced while its script was not reported as a clean pair: the bundled
    vault-source-digest doc came to describe a ``--no-render-pages`` flag that
    only the user-store ``digest_pdf.py`` had. Scripts are REPORTED, never
    copied — the scrub table is built for prose, and a script may carry a
    machine path that needs a code change rather than a placeholder.

    Markdown below the top level (``references/``) is compared here too: ``sync()``
    never copies it, so without this a drift there — including a repo-only
    public-exclude block the user copy lacks — was reported by nothing.
    """
    src, dst = GLOBAL / slug, BUNDLED / slug

    def files(root: Path) -> set[str]:
        out = set()
        for p in root.rglob("*"):
            if not p.is_file() or p.suffix == ".pyc" or "__pycache__" in p.parts:
                continue
            rel = p.relative_to(root)
            if p.suffix == ".md" and len(rel.parts) == 1:
                continue                    # top-level markdown is sync()'s
            out.add(rel.as_posix())
        return out

    out = []
    for rel in sorted(files(src) | files(dst)):
        a, b = src / rel, dst / rel
        if not b.is_file():
            # A user-only file is drift only if it is code the skill runs; the
            # store also holds hand-made backups (`SKILL.md.pre-promote-…`).
            if a.suffix in SCRIPT_SUFFIXES or a.suffix == ".md":
                out.append(f"{rel} (only in user store)")
        elif not a.is_file():
            out.append(f"{rel} (only in bundled tree)")
        elif rel.endswith(".md") and subs is not None:
            # the bundled copy is scrubbed: compare it with the scrubbed user text, or a file that
            # differs only by a substituted path reads as drift forever (and "copy by hand" leaks it)
            user = scrub(a.read_text(encoding="utf-8"), subs).replace("\r\n", "\n")
            if user != b.read_text(encoding="utf-8").replace("\r\n", "\n"):
                out.append(rel)
        elif a.read_bytes().replace(b"\r\n", b"\n") != b.read_bytes().replace(b"\r\n", b"\n"):
            out.append(rel)
    return out


def main(argv: list[str] | None = None) -> int:
    # argparse, not a hand filter: the old one dropped every flag it did not know,
    # so `--help` ran a full sync (2026-10-14).
    ap = argparse.ArgumentParser(description="Mirror user-global skills into the bundled skills/ tree.")
    ap.add_argument("slugs", nargs="*", help="skills to sync (default: every skill in both trees)")
    ap.add_argument("--check", action="store_true", help="report drift, write nothing (exit 1 on drift)")
    ns = ap.parse_args(argv)
    args, check_only = ns.slugs, ns.check

    if not GLOBAL.is_dir():
        print(f"no user-global skill store at {GLOBAL} — nothing to sync")
        return 0

    slugs = args or _shared_slugs()
    if not slugs:
        print("no skills present in both trees")
        return 0

    # Explicit path, not find_and_load(ROOT) — that walks `start.parents`, which
    # excludes ROOT itself, and would silently return zero patterns. A guard with
    # no patterns is worse than no guard, so an empty set is a hard failure.
    patterns = load_personal_patterns(ROOT / ".eos-personal")
    if not patterns:
        print("ERROR: no patterns loaded from .eos-personal — refusing to sync unguarded.")
        return 2
    subs = load_subs(SUBS_FILE)
    if not subs:
        print(f"ERROR: no substitutions loaded from {SUBS_FILE.name} — refusing to sync unguarded.")
        return 2

    try:
        exclude = release_exclude_re()
    except Exception as e:     # a moved / reshaped pattern must refuse, never trace back
        print(f"ERROR: cannot read the release filter's pattern ({type(e).__name__}: {e})")
        return 2
    changed = refused = hand = newer = 0
    for slug in slugs:
        if not (GLOBAL / slug).is_dir():
            print(f"  skip {slug} — not in the user-global store")
            continue
        if not (BUNDLED / slug).is_dir():
            print(f"  skip {slug} — not a bundled skill (the repo decides what it ships)")
            continue
        if _is_gitignored(BUNDLED / slug):
            print(f"  skip {slug} — gitignored (personal by design, never shipped)")
            continue
        c, r, n = sync(slug, patterns, subs, check_only=check_only, exclude=exclude)
        changed, refused, newer = changed + c, refused + r, newer + n
        for rel in script_drift(slug, subs):
            print(f"  differs {slug}/{rel} — not synced by this script; compare and copy by hand")
            hand += 1

    print(
        f"\n{len(slugs)} skills · {changed} file(s) "
        f"{'would change' if check_only else 'synced'} · {refused} refused"
        f" · {hand} other file(s) differ · {newer} kept (would publish hidden text or change visibility)"
    )
    # every explanation first, then the exit code: refused (2) outranks the rest (1)
    if refused:
        print("Refused files were NOT written. Add a substitution to .eos-personal-subs, or fix the source.")
    if hand:
        print("Scripts and reference files are never copied: diff each one, decide the direction, copy by hand.")
    if newer:
        print("Kept files were NOT overwritten: the bundled copy hides text the user copy would publish, or "
              "says a different visibility. Port each bundled edit into the user store, then re-run.")
    if check_only and changed:
        print("Bundled tree is out of date — run without --check.")
    if refused:
        return 2
    if hand or newer or (check_only and changed):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
