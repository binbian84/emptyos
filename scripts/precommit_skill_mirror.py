#!/usr/bin/env python3
"""git pre-commit hook body: a commit may not leave a skill's Claude and Codex
copies different.

Every skill present in both `.claude/skills/` (Claude Code) and `.agents/skills/`
(Codex) must behave the same from either tree, so its `*.py` and `*.md` files are
mirrors. `check_skill_script_sync.py` reports drift in the working tree, and is
registered in preflight, yet drift still landed three times (fixed 2026-09-23 and
2026-11-21, back on 2026-11-28): each time a commit changed one tree's copy and
nothing at commit time looked at the other. This runs where that happens.

WHAT IT READS: the index being committed (`GIT_INDEX_FILE`, which git points at
a temporary index for `git commit <paths>`), never the working tree. For each
staged path under either tree it compares the staged copy with its twin as the
twin stands in that same index, after line-ending normalisation (the same
comparison as `check_skill_script_sync.py`, whose helpers it uses). So a commit
of only `.claude/skills/x/SKILL.md` is refused while `.agents/skills/x/SKILL.md`
in the commit still differs; staging both copies, equal, passes.

WHO IS GATED: every commit, from a Claude shell, a Codex shell or the user's own
terminal, since all three edit skills. A commit that stages nothing under either
tree costs one `git diff --cached`; one that does reads every blob it needs
through a single `git cat-file --batch` process (a process per file took ~22 s
for 600 files on Windows).

NOT GATED, matching the working-tree check:
  - a skill present in one tree only (a Codex-only or Claude-only skill). Here
    "present" means it has tracked files in this index, where the working-tree
    check looks at the directory on disk; they differ only for a side holding
    nothing but untracked files.
  - a skill whose SKILL.md says `script_sync: false` in either tree;
  - `*-memory.md` sidecars, `__pycache__`, and files that are neither `.py` nor
    `.md`.
  - drift already in HEAD, until a commit touches that file.
  - commits git makes without running pre-commit: `merge`, `cherry-pick`,
    `rebase`, `am`. They replay commits that each passed this hook when made
    (unless made with the escape below); `check_skill_script_sync.py` in
    preflight is the backstop.

ESCAPE: `EOS_SKIP_SKILL_MIRROR=1 git commit ...` for a deliberate one-sided
intermediate commit (exactly `1`; any other value still checks). FAILS CLOSED
when git cannot answer.

Installed with the review gate by `scripts/install_review_gate_hook.py`.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path, PurePosixPath

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from check_skill_script_sync import (  # noqa: E402
    OPT_OUT, SKIP_DIR_PARTS, SKIP_MIRROR_SUFFIXES, _frontmatter, _normalise,
)

TREES = (".claude/skills", ".agents/skills")


def _git(repo: Path, *args: str, input: bytes | None = None) -> bytes:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True,
                          check=True, input=input).stdout


def _paths(raw: bytes) -> list[str]:
    return [p for p in raw.decode("utf-8", errors="surrogateescape").split("\0") if p]


def _split_skill(path: str) -> tuple[str, str] | None:
    """(tree, skill) for ANY file under a skill directory of either tree."""
    for tree in TREES:
        if path.startswith(tree + "/"):
            parts = PurePosixPath(path[len(tree) + 1:]).parts
            return (tree, parts[0]) if len(parts) >= 2 else None
    return None


def _split(path: str) -> tuple[str, str] | None:
    """(skill, rel) for a mirrored file under either tree, else None."""
    hit = _split_skill(path)
    if hit is None:
        return None
    tree, skill = hit
    rel = PurePosixPath(path[len(tree) + 1 + len(skill) + 1:])
    if (rel.suffix not in (".py", ".md") or rel.name.endswith(SKIP_MIRROR_SUFFIXES)
            or SKIP_DIR_PARTS.intersection(rel.parts)):
        return None
    return skill, rel.as_posix()


def _blobs(repo: Path, paths: list[str]) -> dict[str, bytes]:
    """Index contents of `paths`, read through one `git cat-file --batch`."""
    if not paths:
        return {}
    req = "".join(f":{p}\n" for p in paths).encode("utf-8", errors="surrogateescape")
    raw = _git(repo, "cat-file", "--batch", input=req)
    out: dict[str, bytes] = {}
    pos = 0
    for path in paths:
        nl = raw.index(b"\n", pos)
        header = raw[pos:nl].split()
        if len(header) != 3:
            raise RuntimeError(f"git cat-file could not read :{path} ({raw[pos:nl]!r})")
        size = int(header[2])
        out[path] = raw[nl + 1:nl + 1 + size]
        pos = nl + 1 + size + 1
    return out


def findings(repo: Path) -> list[dict]:
    """Staged mirrored files whose twin in the same index differs or is absent."""
    staged = _paths(_git(repo, "diff", "--cached", "--name-only", "--no-renames", "-z"))
    pairs = sorted({hit for p in staged if (hit := _split(p))})
    if not pairs:
        return []
    # One listing of both trees: a per-file `ls-files` costs a process per call.
    indexed = set(_paths(_git(repo, "ls-files", "-z", "--", *TREES)))
    present = {hit for p in indexed if (hit := _split_skill(p))}
    shared = {s for s, _ in pairs
              if (TREES[0], s) in present and (TREES[1], s) in present}

    heads = [f"{t}/{s}/SKILL.md" for s in sorted(shared) for t in TREES]
    heads = [h for h in heads if h in indexed]
    head_text = _blobs(repo, heads)
    opted = {h.split("/")[2] for h, b in head_text.items()
             if OPT_OUT.search(_frontmatter(b.decode("utf-8", errors="replace")))}

    todo: list[tuple[str, str, str]] = []  # (skill, a_path, c_path), both in the index
    out: list[dict] = []
    for skill, rel in pairs:
        if skill not in shared or skill in opted:
            continue  # one-sided (legitimate, reported elsewhere), deleted, or opted out
        a, c = f"{TREES[1]}/{skill}/{rel}", f"{TREES[0]}/{skill}/{rel}"
        a_in, c_in = a in indexed, c in indexed
        if not a_in and not c_in:
            continue  # removed from both trees
        if a_in != c_in:
            have, lack = (a, c) if a_in else (c, a)
            out.append({"problem": "missing", "present": have, "absent": lack})
        else:
            todo.append((skill, a, c))
    blobs = _blobs(repo, [p for _, a, c in todo for p in (a, c)])
    staged_set = set(staged)
    for _, a, c in todo:
        if _normalise(blobs[a]) != _normalise(blobs[c]):
            changed = c if c in staged_set else a
            out.append({"problem": "differs", "staged": changed,
                        "twin": a if changed == c else c})
    return out


def main() -> int:
    if os.environ.get("EOS_SKIP_SKILL_MIRROR") == "1":
        return 0
    try:
        repo = Path(_git(Path.cwd(), "rev-parse", "--show-toplevel").decode().strip())
        found = findings(repo)
    except Exception as e:  # noqa: BLE001 — fail closed, see the module docstring
        print(f"\nBlocked by the skill mirror check (git pre-commit): it could not read "
              f"the commit:\n  {e}\n\nRetry; for a deliberate bypass use "
              "EOS_SKIP_SKILL_MIRROR=1 git commit ...\n", file=sys.stderr)
        return 1
    if not found:
        return 0
    lines = []
    for f in found:
        if f["problem"] == "missing":
            lines.append(f"  {f['present']}\n    has no twin {f['absent']} in this commit\n"
                         f"    fix: copy it across and stage both, or delete both")
        else:
            lines.append(f"  {f['staged']}\n    differs from {f['twin']} in this commit\n"
                         f"    fix: cp {f['staged']} {f['twin']} (diff first if both "
                         f"changed), then stage both")
    print("\nBlocked by the skill mirror check (git pre-commit): a skill shared by "
          "Claude (.claude/skills) and Codex (.agents/skills) would differ between "
          f"the two trees after this commit ({len(found)} file(s)):\n"
          + "\n".join(lines)
          + "\n\nWith `git commit <paths>`, name both copies. A deliberate one-sided "
          "commit: EOS_SKIP_SKILL_MIRROR=1 git commit ...  A skill meant to differ: "
          "`script_sync: false` in its SKILL.md frontmatter.\n", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
