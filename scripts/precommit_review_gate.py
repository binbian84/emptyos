#!/usr/bin/env python3
"""git pre-commit hook body — the adversarial-review gate, enforced by git itself.

Refuses a commit made from a Claude Code session unless a review receipt
(`scripts/review_receipt.py`) matches the exact index being committed.

WHY INSIDE GIT. The first gate, `guard_adversarial_review.py`, is a Claude Code
PreToolUse hook: it runs before the shell, so it has to PREDICT from the command
text what git will stage. Every prediction missed a shape. `git add new &&
git commit` committed a new file ungated (2026-10-06), and the hostile review of
the fix measured more: `git rm`/`mv`/`stage`/`apply --cached` before a commit,
an add from a subdirectory, `git add -f` of an ignored file, commands on
separate lines or in a subshell, a second commit in one call, and staged bytes
that differ from the worktree. Here git has already staged everything and
`GIT_INDEX_FILE` names the index being committed (a temporary one for
`git commit <paths>`), so there is nothing left to predict.

WHAT IT GUARDS AGAINST: an ACCIDENTAL unreviewed commit by an agent that means
to follow the review discipline. It is not a sandbox. Not covered:
  - commits git makes without running pre-commit — `cherry-pick`, `revert`,
    `merge`, `rebase`, `am`. They replay commits that already exist, which is
    their normal use; replaying an arbitrary stash through them is not.
  - a shell that deliberately changes the environment the hook reads
    (`CLAUDECODE=`, `GIT_CONFIG_PARAMETERS`). The PreToolUse guard refuses the
    spellings it can see, with `--no-verify` and `core.hooksPath`.
  - Codex sessions, which do not set `CLAUDECODE`; the PreToolUse guard is
    their gate.

WHO IS GATED. Only commits made from a Claude Code shell (`CLAUDECODE` is set),
which is who the review discipline binds. A commit from the user's own terminal
passes untouched, as it always has. That includes the claude-cli workers that
fix-agent starts: they commit from a Claude shell in `.claude/worktrees/`,
which shares this hook, so a fix run needs a receipt (or a decided exemption)
the next time the drain runs.

ESCAPES, in order of preference:
  1. `python scripts/review_receipt.py write --summary "..."`   (normal path)
  2. `... write --waive-all "<reason>"`   (typo fix, revert, generated artifacts)
  3. `EOS_SKIP_REVIEW_GATE=1` in `.claude/settings.json` -> `env` (emergency;
     leaves no receipt; the PreToolUse guard refuses it inline on a commit)

FAILS CLOSED when git cannot answer (unlike its PreToolUse sibling, which can
afford to fail open because this hook stands behind it). An unreadable index
used to read as an empty one, and an empty commit as nothing to attest to.

Installed into each repo by `scripts/install_review_gate_hook.py`.
"""

from __future__ import annotations

import os
import shlex
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def main() -> int:
    if not os.environ.get("CLAUDECODE"):
        return 0
    if os.environ.get("EOS_SKIP_REVIEW_GATE"):
        return 0
    try:
        import review_receipt as rr

        # Strict, not `rr.toplevel`: that falls back to the EmptyOS repo when git
        # cannot answer, which here would key ANOTHER repo's index.
        repo = Path(rr._git("rev-parse", "--show-toplevel", repo=Path.cwd(),
                            check=True).strip()).resolve()
        key, paths = rr.staged_key(None, repo=repo)
        if not paths or rr.load_receipt(key) is not None:
            return 0
    except Exception as e:  # noqa: BLE001 — see the module docstring
        print(
            f"\nBlocked by the adversarial-review gate (git pre-commit): it could not read "
            f"the commit, so it cannot tell whether it was reviewed:\n  {e}\n\n"
            "Retry; if git itself is failing, fix that first. In an emergency the user "
            "may allow it with EOS_SKIP_REVIEW_GATE=1 in .claude/settings.json -> env.\n",
            file=sys.stderr,
        )
        return 1

    tool = Path(__file__).resolve().parent / "review_receipt.py"
    repo_flag = "" if rr._is_default_repo(repo) else f" --repo {shlex.quote(repo.as_posix())}"
    path_flags = "".join(f" --path {shlex.quote(p)}" for p in paths)
    shown = paths if len(paths) <= 12 else paths[:12] + [f"... {len(paths) - 12} more"]
    print(
        f"\nBlocked by the adversarial-review gate (git pre-commit): no review receipt "
        f"for this commit (key {key}, {len(paths)} path(s)):\n  "
        + "\n  ".join(shown)
        + "\n\nRun the hostile review first (skill: eos-adversarial-review), resolve or "
        "waive each finding, then record the disposition for exactly these paths:\n"
        f'  python {shlex.quote(tool.as_posix())} write{repo_flag}{path_flags} '
        '--summary "N findings: X fixed, Y waived"\n'
        "(if you staged with `git add` and the index differs from the worktree, drop "
        "the --path flags: the receipt then keys on the index)\n\n"
        "For a commit that does not warrant a review (typo fix, revert, generated "
        "artifacts), use --waive-all \"<reason>\" in place of --summary.\n",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
