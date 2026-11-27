#!/usr/bin/env python3
"""Install the adversarial-review gate into a repo's git pre-commit hook.

The gate itself is `scripts/precommit_review_gate.py`. This writes a marked block
calling it into `<hooks dir>/pre-commit`, right after the shebang, so a hook that
already does something (this repo's runs `check-personal.py --staged` with
`exec`, which would end the script before anything after it) keeps doing it.
Re-running replaces the block in place; nothing else in the hook is touched.
The block also runs `scripts/precommit_skill_mirror.py` first, which refuses a
commit that leaves a skill's `.claude` and `.agents` copies different; unlike
the review gate it binds every committer, Claude, Codex or the user.

    python scripts/install_review_gate_hook.py                 # this repo + apps/personal
    python scripts/install_review_gate_hook.py --repo D:/other # any other repo
    python scripts/install_review_gate_hook.py --check         # exit 1 if any is missing

A hook is per clone and is never committed, so a fresh clone or a new machine
needs this run once. `--check` is the preflight row that notices when it hasn't
been (`scripts/preflight.py`, scope `git`, advisory).

The block names the gate by absolute path: the hook of another repo (a fork, a
nested repo) has no `scripts/` of its own to point at. That path is written
into `.git/hooks`, which git never tracks.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
GATE = Path(__file__).resolve().parent / "precommit_review_gate.py"
# Runs first: fixing a mirror finding changes the staged paths, which would
# invalidate a review receipt already written for them.
SKILL_MIRROR = Path(__file__).resolve().parent / "precommit_skill_mirror.py"
BEGIN = "# >>> eos review gate (scripts/install_review_gate_hook.py) >>>"
END = "# <<< eos review gate <<<"


def block() -> str:
    return (f'{BEGIN}\npython "{SKILL_MIRROR.as_posix()}" || exit 1\n'
            f'python "{GATE.as_posix()}" || exit 1\n{END}\n')


def _git(repo: Path, *args: str) -> str:
    r = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else ""


class NotInstallable(Exception):
    """Installing here would break something else; say why and do nothing."""


def hook_file(repo: Path) -> Path | None:
    """`<hooks dir>/pre-commit` for `repo`, honouring a repo-local
    `core.hooksPath`; None if `repo` is not a git work tree.

    A hooksPath set globally or system-wide is shared by every repo on the
    machine, so installing there would gate repos nobody asked about: refused."""
    top = _git(repo, "rev-parse", "--show-toplevel")
    if not top:
        return None
    top_dir = Path(top)
    custom = _git(top_dir, "config", "--get", "core.hooksPath")
    if custom and not _git(top_dir, "config", "--local", "--get", "core.hooksPath"):
        raise NotInstallable(f"core.hooksPath ({custom}) is set outside this repo, so its "
                             "hooks are shared by other repos; install by hand if intended")
    hooks = Path(custom) if custom else Path(_git(top_dir, "rev-parse", "--git-path", "hooks"))
    if not hooks.is_absolute():
        hooks = top_dir / hooks
    return hooks / "pre-commit"


_SHELLS = ("sh", "bash", "dash", "zsh", "ksh")


def with_block(existing: str | None) -> str:
    """The hook text with exactly one current block, placed after the shebang.

    Only into a shell script: the block is shell, and inside a Python (or
    any other) hook it would be a syntax error that stops every commit,
    including the user's own."""
    if not existing:
        return "#!/bin/sh\n" + block()
    first = existing.splitlines()[0] if existing.splitlines() else ""
    if first.startswith("#!"):
        interp = first[2:].split()
        names = [Path(w).name for w in interp]
        if not any(n in _SHELLS for n in names[:2]):
            raise NotInstallable(f"the existing hook is not a shell script ({first.strip()})")
    lines = existing.splitlines(keepends=True)
    kept, inside = [], False
    for line in lines:
        if line.rstrip("\r\n") == BEGIN:
            inside = True
            continue
        if inside:
            if line.rstrip("\r\n") == END:
                inside = False
            continue
        kept.append(line)
    if kept and kept[0].startswith("#!"):
        head = kept[0] if kept[0].endswith("\n") else kept[0] + "\n"
        return head + block() + "".join(kept[1:])
    return "#!/bin/sh\n" + block() + "".join(kept)


def default_repos() -> list[Path]:
    repos = [REPO]
    nested = REPO / "apps" / "personal"
    if (nested / ".git").exists():
        repos.append(nested)
    return repos


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", action="append", default=None,
                    help="repo to install into (repeatable); default this repo + apps/personal")
    ap.add_argument("--check", action="store_true",
                    help="report only; exit 1 if any repo lacks the current block")
    args = ap.parse_args(argv)

    missing = 0
    for repo in [Path(r) for r in args.repo] if args.repo else default_repos():
        try:
            hook = hook_file(repo)
            if hook is None:
                print(f"SKIP  {repo}: not a git work tree")
                continue
            # surrogateescape round-trips a hook that is not valid UTF-8 byte for byte.
            existing = (hook.read_bytes().decode("utf-8", errors="surrogateescape")
                        if hook.exists() else None)
            wanted = with_block(existing)
        except NotInstallable as e:
            missing += 1
            print(f"REFUSED {repo}: {e}")
            continue
        if existing == wanted:
            print(f"OK    {repo}: review gate installed ({hook})")
            continue
        if args.check:
            missing += 1
            print(f"MISSING {repo}: no current review-gate block in {hook}\n"
                  f"        fix: python scripts/install_review_gate_hook.py --repo {repo.as_posix()}")
            continue
        hook.parent.mkdir(parents=True, exist_ok=True)
        hook.write_bytes(wanted.encode("utf-8", errors="surrogateescape"))
        try:
            hook.chmod(0o755)
        except OSError:
            pass
        print(f"DONE  {repo}: review gate {'updated' if existing else 'installed'} ({hook})")
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
