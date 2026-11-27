#!/usr/bin/env python3
"""PreToolUse hook — deny `git commit` until an adversarial-review receipt exists.

Sibling of `guard_git_safety.py` and `guard_daemon_safety.py`: same deny
protocol, same fail-open posture, always exits 0 so a bug here can never
hard-block every command.

WHY A GATE AND NOT A REMINDER. The review step is worthless exactly when it is
most needed — a long session, a big diff, the end of the day — because that is
when a reminder gets skimmed. Keying the gate to a hash of the staged diff means
the attestation is about *these bytes*, not about the fact that a review once
happened this session: amend the diff and the gate re-closes.

WHICH REPO. The key comes from the work tree the commit actually targets, so
`git -C apps/personal commit` is gated on the NESTED index, not the parent's.
Keying everything on the parent made the nested repo uncommittable whenever a
parallel session held an unreviewed index, and both documented escapes were
wrong there: `--waive-all` would have written a receipt for the parent's key,
opening somebody else's gate on work nobody reviewed, and EOS_SKIP_REVIEW_GATE
cannot be set per-command because this hook reads its own environment and runs
before the shell does. Found 2026-09-01, one repo boundary out from the
pathspec hole below. `cd <dir> && git commit` is the same defect on the more
common spelling and was still open until 2026-09-02; unlike the `-C` case it
failed OPEN, since the parent index is usually empty and an empty index is
read as "nothing to attest to". An unresolvable `cd` now denies — the one
place this hook is deliberately not fail-open, because keying on the wrong
repo is worse than refusing to guess.

TWO LAYERS SINCE 2026-10-06. This hook reads the command TEXT before the shell
runs, so it has to predict what git will stage, and predictions miss shapes
(`git rm`, `apply --cached`, a subshell, a second commit in one call...). The
enforcing check runs inside git: `scripts/precommit_review_gate.py`, a
pre-commit hook installed per repo by `scripts/install_review_gate_hook.py`,
which reads the real index being committed. This hook stays as the early,
explanatory layer — and as the only gate in a repo without that hook — and it
refuses the shell-side ways around git's hook that it can see: `--no-verify` /
`-n`, `core.hooksPath`, and an inline change to the hook's environment. Both
layers guard against an ACCIDENTAL unreviewed commit; neither is a sandbox
(see `precommit_review_gate.py` for what is out of reach, e.g. cherry-pick).

WHAT THIS CANNOT DO. It cannot tell whether the review was any good, whether the
findings were real, or whether a waiver reason is honest. It only enforces that
a written disposition exists for the exact diff being committed. The judgment is
still the reviewer's.

ESCAPE HATCHES, in order of preference:
  1. `python scripts/review_receipt.py write --summary "..."`   (normal path)
  2. `... write --waive-all "<reason>"`   (typo fix, revert, generated artifacts)
  3. `EOS_SKIP_REVIEW_GATE=1`             (emergency; leaves no receipt)
Removing this hook's entry from `.claude/settings.json` turns it off for good.

Non-commit commands, `git commit --dry-run`, and every non-git command pass
through untouched.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from hook_common import command_code_view as _flags_view  # noqa: E402
from hook_common import project_root, tool_input  # noqa: E402

# A git-commit invocation anywhere in the command line (incl. after && / ;).
# Mirrors guard_git_safety.py so the two guards agree on what a commit is.
#
# `(?![-\w])` rather than `\b`: `-` is a non-word character, so `\bcommit\b`
# fires inside `commit-tree` and `commit-graph` — plumbing and maintenance
# commands that update no ref and commit nothing. Both were denied, and the
# suggested way out (write a receipt) attests to a diff they never touch.
#
# `.` too: `git add commit.md && git commit` matched at `commit.md`, cutting the
# command off before the real commit (hostile review, 2026-10-06).
_GIT_COMMIT = re.compile(r"\bgit\b[^|;&\n]*?\bcommit(?![-\w.])", re.I)

# Shapes that look like a commit but change nothing.
_DRY_RUN = re.compile(r"--dry-run\b", re.I)


# `git commit` short options that take a VALUE: in a cluster, everything after
# one of these is that value, not more flags (`-mn` is a message "n"). `u` and
# `S` take an optional attached value, so they end a cluster too (`-uno`).
_COMMIT_VALUE_FLAGS = frozenset("mFcCtuS")

# Environment the git-side gate reads, set inline on the command line. Any of
# these on a command that commits defeats that gate without touching git.
_TAMPER = re.compile(
    r"(?:^|[\s;&|(])(?:CLAUDECODE|EOS_SKIP_REVIEW_GATE|GIT_CONFIG_PARAMETERS|GIT_CONFIG_COUNT"
    r"|GIT_CONFIG_KEY_\d+|GIT_CONFIG_VALUE_\d+)=|\benv\b[^;&|\n]*\s-u\s*CLAUDECODE\b"
    r"|\bunset\s+CLAUDECODE\b",
    re.I)


def _statement_tokens(text: str) -> list[str]:
    """`text` split as the shell would, up to the end of its first statement.
    Cut at the first newline first: a heredoc body follows it, and its words
    are message, not options."""
    lexer = shlex.shlex(text.split("\n", 1)[0], posix=True, punctuation_chars=";&|")
    lexer.whitespace_split = True
    out = []
    for tok in lexer:
        if tok and set(tok) <= set(";&|"):
            break
        out.append(tok)
    return out


def _skips_no_verify(tokens: list[str]) -> bool:
    for tok in tokens:
        if tok == "--":
            return False
        if tok.startswith("--"):
            name = tok.split("=", 1)[0]
            # git accepts any unambiguous prefix; `--no-ve` is still ambiguous
            # with `--no-verbose`, `--no-veri` is not.
            if len(name) >= len("--no-veri") and "--no-verify".startswith(name):
                return True
            continue
        if tok.startswith("-") and len(tok) > 1:
            for ch in tok[1:]:
                if ch == "n":
                    return True
                if ch in _COMMIT_VALUE_FLAGS:
                    break
    return False


def _skips_git_hooks(cmd: str) -> bool:
    """True when the commit can run without the git-side review gate:
    `--no-verify` / `-n` (in any cluster or abbreviation) on the commit,
    `core.hooksPath` set on git itself, or the hook's environment changed
    inline (`CLAUDECODE=`, `GIT_CONFIG_PARAMETERS=`, an inline
    `EOS_SKIP_REVIEW_GATE`). Unparseable quoting reads as skipping: this is
    the one check here that fails closed, because the alternative is a commit
    no layer reviews."""
    m = _GIT_COMMIT.search(cmd)
    if not m:
        return False
    if _TAMPER.search(_flags_view(cmd)):
        return True
    try:
        tail = _statement_tokens(cmd[m.end():])
        lead = shlex.split(cmd[m.start() + 3: m.end() - len("commit")], posix=True)
    except ValueError:
        return True
    if any("core.hookspath" in t.lower() for t in lead):
        return True
    return _skips_no_verify(tail)


# `git config [...] core.hooksPath <value>`: the persistent form of the same
# escape — every later commit in that repo skips the hook. Reading it (`--get`,
# `-l`) is fine.
_SET_HOOKS_PATH = re.compile(r"\bgit\b[^;&|\n]*\bconfig\b(?![^;&|\n]*--(?:get|list|unset))"
                             r"[^;&|\n]*\bcore\.hooksPath\b\s*(?:=|\s+\S)", re.I)


def _is_commit(cmd: str) -> bool:
    view = _flags_view(cmd)
    if not _GIT_COMMIT.search(view):
        return False
    if _DRY_RUN.search(view):
        return False
    return True


def _git_leading_opts(cmd: str) -> list[str]:
    """Tokens between `git` and `commit`, i.e. git's own options. [] if unparseable.

    Reads `_GIT_COMMIT`'s own match: a second spelling of "where the commit
    is" read `git add commit.md && git -C x commit` as options `['add']` and
    keyed the parent repo (hostile review, 2026-10-06)."""
    m = _GIT_COMMIT.search(cmd)
    opts = cmd[m.start() + 3: m.end() - len("commit")] if m else ""
    if not opts.strip():
        return []
    try:
        return shlex.split(opts, posix=True)
    except Exception:
        return []


# A `cd` that changes which repo a later `git commit` lands in. Anchored to a
# statement boundary so it never matches `cd` inside a message or a path.
_CD = re.compile(r"(?:^|[;&|]|\bthen\b|\bdo\b)\s*cd\s+([^;&|\n]+)", re.I)

# Shell text we decline to resolve: expansion, substitution, globbing. Guessing
# at these would key the gate on a repo the command does not actually target.
_UNRESOLVABLE = ("$", "`", "*", "?", "~")

# `cd` present, target not statically knowable. Distinct from None (no `cd` at
# all) because the two want opposite defaults — see `_commit_repo`.
UNRESOLVED_CD = "\x00unresolved-cd"


def _cd_repo(cmd: str, base: str) -> str | None:
    """Repo a `cd` moves the commit into, or UNRESOLVED_CD, or None.

    `_commit_repo` models `git -C <dir>` only, so `cd apps/personal && git
    commit` was keyed on the PARENT index. That is the same defect the `-C`
    handling was written to fix, still open on the more common spelling — and
    here it fails OPEN, not closed: `_receipt_state` returns ok when the parent
    index is empty, which is its normal state, so the nested repo committed
    ungated. It only ever denied when a parallel session happened to be holding
    staged files. Found 2026-09-02.

    Only a `cd` BEFORE the commit counts, and the last one wins, since that is
    the directory in force when git runs.
    """
    # `_GIT_COMMIT` itself, not a copy of its pattern: a second spelling here
    # would keep the old behaviour silently the next time that regex is edited.
    m = _GIT_COMMIT.search(cmd)
    limit = m.start() if m else len(cmd)
    target = None
    for cd in _CD.finditer(cmd):
        if cd.start() >= limit:
            break
        raw = cd.group(1).strip()
        if not raw or any(ch in raw for ch in _UNRESOLVABLE):
            target = UNRESOLVED_CD
            continue
        try:
            toks = shlex.split(raw, posix=True)
        except Exception:
            target = UNRESOLVED_CD
            continue
        # `cd x y` is not a directory change we understand; `cd` with no operand
        # goes home, which is never a repo we should key on.
        target = toks[0] if len(toks) == 1 else UNRESOLVED_CD
    if target is None or target is UNRESOLVED_CD:
        return target
    return target if os.path.isabs(target) else os.path.join(base, target)


def _commit_repo(cmd: str, base: str) -> str | None:
    """Resolve `git -C <dir>` so the gate keys on the repo the commit targets.

    Without this the key always came from the PARENT index, so a
    `git -C apps/personal commit` was gated on unrelated bytes — see the
    `staged_key` docstring for what that cost. `-C` is cumulative in git (each
    is applied relative to the last), so they are joined in order rather than
    taking the final one.

    With no `-C`, falls through to `_cd_repo` — so the return is None (parent
    repo), a path, or UNRESOLVED_CD. Returns None outright when
    `--git-dir`/`--work-tree` are present: those redirect the repo in ways this
    parse does not model, and guessing would be worse than the existing
    behaviour. Fail-open by design there — a guard that cannot read the command
    line must not become a wall.
    """
    toks = _git_leading_opts(cmd)
    if _redirects_repo(toks):
        return None
    where = _dash_c(toks)
    if where is None:
        # No `-C`. A `cd` earlier in the line moves the commit just as surely.
        return _cd_repo(cmd, base)
    # An explicit `-C` wins over a `cd`. Resolving it against `base` rather than
    # the cd'd directory is wrong for `cd a && git -C b commit`, but that shape
    # has not been seen and inventing a resolution order for it would be guessing.
    return where if os.path.isabs(where) else os.path.join(base, where)


def _redirects_repo(toks: list[str]) -> bool:
    """`--git-dir`/`--work-tree` redirect the repo in ways this parse does not model."""
    return any(t == "--git-dir" or t == "--work-tree"
               or t.startswith(("--git-dir=", "--work-tree=")) for t in toks)


def _dash_c(toks: list[str]) -> str | None:
    """The directory git's own `-C` options name, joined in order (git applies
    each relative to the last), or None when there is none."""
    where, i = None, 0
    while i < len(toks):
        tok = toks[i]
        if tok == "-C" and i + 1 < len(toks):
            nxt = toks[i + 1]
            where = nxt if where is None else os.path.join(where, nxt)
            i += 2
            continue
        if tok.startswith("-C") and len(tok) > 2:      # `-C<dir>`, no space
            nxt = tok[2:]
            where = nxt if where is None else os.path.join(where, nxt)
        elif tok == "-c":
            # `-c` consumes the NEXT token as its value, so a value beginning
            # with `-C` would otherwise be misread as a repo. Only `-c` is
            # listed: git's other pre-command options that carry a value
            # (--namespace, --exec-path, --git-dir…) all use the `=` form, so
            # they never swallow a following token.
            i += 2
            continue
        i += 1
    return where


def _commit_pathspec(cmd: str, repo: str | None = None) -> list[str]:
    """Explicit paths on a `git commit <paths>` line, best-effort.

    CLAUDE.md's parallel-session rule mandates `git commit <paths> -F-` with NO
    `git add`, which commits WORKTREE state and ignores the index. An
    index-keyed gate is therefore satisfiable by a receipt for somebody else's
    staged work while committing something nobody reviewed — which is exactly
    what happened the first time this gate was used for real (2026-08-28: 25
    files staged by a parallel session, with their receipt, while this session
    committed a disjoint set).

    Best-effort on purpose: an unparseable line yields [] and falls back to the
    index key, which is the previous behaviour. Never guesses a path.
    """
    m = _GIT_COMMIT.search(cmd)
    if not m:
        return []
    tail = re.match(r"[^|;&\n]*", cmd[m.end():]).group(0)
    paths, skip = [], False
    for tok in shlex.split(tail, posix=True) if tail.strip() else []:
        if skip:
            skip = False
            continue
        if tok in ("-m", "--message", "-F", "--file", "--author", "--date"):
            skip = True
            continue
        if tok == "--":
            continue
        if tok.startswith("-"):
            continue
        # A path we can see on disk. Anything else (a commit message that lost
        # its flag, a heredoc marker) is not treated as a pathspec. Resolved
        # against the repo the commit targets, since `git -C <dir> commit <p>`
        # means `<dir>/<p>` — checking the parent would silently drop every
        # pathspec in a nested repo and fall back to the index key.
        root = repo or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if os.path.exists(os.path.join(root, tok)):
            paths.append(tok)
    return paths


# A `git add` statement. Anchored to a statement boundary like `_CD`, so it
# never matches inside a message or a path.
_GIT_ADD = re.compile(
    r"(?:^|[;&|]|\bthen\b|\bdo\b)\s*git\b([^;&|\n]*?)\badd(?![-\w])([^;&|\n]*)", re.I)

# `git add` flags that change nothing about WHICH paths are staged.
_ADD_FLAGS_OK = frozenset({"-f", "--force", "-v", "--verbose", "--"})

# A `git add` whose paths this hook cannot read literally.
UNREADABLE_ADD = "\x00unreadable-add"


def _inline_add_paths(cmd: str, repo: str | None, base: str) -> list[str] | str:
    """Paths a `git add` earlier in the SAME command stages into the commit's repo.

    The hook runs before the shell, so at that moment those paths are not yet
    staged: `git add new.py && git commit` saw an empty index, which
    `_receipt_state` reads as "nothing to attest to", and the commit went
    through with no receipt. That is the one-command shape
    `.claude/rules/environment.md` recommends for staging, so the most careful
    commit was the one the gate never saw. Found 2026-10-06 (a new file
    committed ungated in a nested fork).

    Returns the paths, [] when there is no such `git add`, or UNREADABLE_ADD
    when one exists but its paths cannot be read (a variable, a glob, `.`, `-A`,
    `-u`, `-p`, an unknown flag): keying on a guess would attest bytes nobody
    named, so the caller refuses instead. A `git -C <other> add` that targets
    another repo is not part of this commit and is ignored.
    """
    m = _GIT_COMMIT.search(cmd)
    limit = m.start() if m else len(cmd)
    target = os.path.normcase(os.path.realpath(repo or base))
    paths: list[str] = []
    for add in _GIT_ADD.finditer(cmd[:limit]):
        opts, args = add.group(1), add.group(2)
        try:
            otoks = shlex.split(opts, posix=True) if opts.strip() else []
        except Exception:
            return UNREADABLE_ADD
        if _redirects_repo(otoks) or any(ch in opts for ch in _UNRESOLVABLE):
            return UNREADABLE_ADD
        where = _dash_c(otoks)
        if where is not None:
            full = where if os.path.isabs(where) else os.path.join(base, where)
            if os.path.normcase(os.path.realpath(full)) != target:
                continue
        if any(ch in args for ch in _UNRESOLVABLE):
            return UNREADABLE_ADD
        try:
            toks = shlex.split(args, posix=True)
        except Exception:
            return UNREADABLE_ADD
        for tok in toks:
            if tok in _ADD_FLAGS_OK:
                continue
            if tok.startswith("-") or tok in (".", ":/", ":"):
                return UNREADABLE_ADD
            paths.append(tok)
    return paths


def _receipt_state(
    paths: list[str] | None = None,
    repo: str | None = None,
    added: list[str] | None = None,
) -> tuple[bool, str, list[str]]:
    """Return (ok, key, paths keyed). ok=True means a matching receipt exists.

    With `added` (an inline `git add`), keys on what git's pre-commit hook will
    see — the index now, with those paths taken from the worktree — so the two
    layers agree on one command (`review_receipt.predicted_key`).

    Fail-open on any internal error: a guard that cannot read git must not
    become a wall in front of every commit, and git's own hook stands behind it.
    """
    try:
        import review_receipt as rr

        if added and not paths:
            key, paths = rr.predicted_key(added, repo=repo)
        else:
            key, paths = rr.staged_key(paths or None, repo=repo)
        if not paths:
            # Nothing this hook can see being committed. Either the commit fails
            # on its own, or the command stages in a way this text parse does
            # not model (`git rm`, `git apply --cached`, a subshell, a second
            # commit) — which git's own pre-commit hook then checks against the
            # real index (`precommit_review_gate.py`).
            return True, key, []
        return (rr.load_receipt(key) is not None), key, paths
    except Exception:
        return True, "", []


def _deny(reason: str) -> None:
    """Emit the PreToolUse deny envelope. The hook still exits 0 — see main()."""
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": reason,
    }}))


_SKIP_REASON = (
    "Blocked by the adversarial-review gate: this skips git's pre-commit hooks, which "
    "include the review gate and the personal-data check — `--no-verify` / `-n` in "
    "any spelling, `core.hooksPath` (inline or via `git config`), or an inline change "
    "to the environment the hook reads (`CLAUDECODE`, `GIT_CONFIG_*`, "
    "`EOS_SKIP_REVIEW_GATE`). CLAUDE.md: never skip hooks unless the user explicitly "
    "asks.\n\n"
    "Write a review receipt instead (`python scripts/review_receipt.py write ...`), "
    "or, if the user asked for it, set EOS_SKIP_REVIEW_GATE in .claude/settings.json "
    "-> env.\n\n"
    "See .claude/skills/eos-adversarial-review/SKILL.md."
)


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return 0

    if payload.get("tool_name") not in ("Bash", "PowerShell", "exec_command", "shell"):
        return 0

    if os.environ.get("EOS_SKIP_REVIEW_GATE"):
        return 0

    inp = tool_input(payload)
    cmd = str(inp.get("command") or inp.get("cmd") or "")
    if _SET_HOOKS_PATH.search(_flags_view(cmd)):
        _deny(_SKIP_REASON)
        return 0
    if not _is_commit(cmd):
        return 0

    if _skips_git_hooks(cmd):
        # The receipt check that cannot be talked around lives in git's own
        # pre-commit hook (`scripts/precommit_review_gate.py`); these are the
        # ways around it a shell command can take, so this guard owns them.
        _deny(_SKIP_REASON)
        return 0

    repo = _commit_repo(cmd, str(project_root(payload)))

    # A repo we named but cannot read. `_receipt_state` catches everything and
    # returns ok, so this used to ALLOW: `git -C <dir>` whose <dir> did not
    # resolve sailed straight through the gate. Reachable on Windows, where
    # `shlex.split(posix=True)` eats the backslashes out of `C:\path\to\repo`
    # and leaves `C:pathtorepo`. Same reasoning as UNRESOLVED_CD — an explicitly
    # named target we cannot read is a refusal, not a pass.
    if repo is not UNRESOLVED_CD and repo is not None and not os.path.isdir(repo):
        repo = UNRESOLVED_CD

    if repo is UNRESOLVED_CD:
        # The two cases just above: a `cd` we cannot resolve, or a named repo we
        # cannot read. The fail-open posture elsewhere is deliberate — a guard
        # that cannot read git must not become a wall — but it does not extend
        # here. Everywhere else, failing open means keying on the repo the commit
        # targets and merely missing a receipt; here it means attesting the WRONG
        # repo's bytes, so an unreviewed commit passes on a receipt written for
        # something else. Both cases name a target we cannot verify, so both
        # refuse rather than guess.
        _deny(
            "Blocked by the adversarial-review gate: this hook cannot tell "
            "which repo the commit targets — the command either `cd`s to a "
            "directory that is not statically resolvable, or names a repo "
            "path that does not exist.\n\n"
            "Name the repo with a literal, existing path:\n"
            '  git -C <dir> commit -m "..."\n\n'
            "An inline EOS_SKIP_REVIEW_GATE=1 will NOT help here — this hook "
            "reads its own environment and runs before the shell, so the var "
            "only takes effect from .claude/settings.json -> env.\n\n"
            "See .claude/skills/eos-adversarial-review/SKILL.md."
        )
        return 0

    added = _inline_add_paths(cmd, repo, str(project_root(payload)))
    if added is UNREADABLE_ADD:
        _deny(
            "Blocked by the adversarial-review gate: this command stages files "
            "with a `git add` the hook cannot read literally (a variable, a glob, "
            "`.`, `-A`, `-u`, `-p` or an unknown flag), so it cannot tell which "
            "bytes the commit will contain.\n\n"
            "Stage in a separate call, write the receipt for the index as staged, "
            "then commit:\n"
            "  git add <paths>\n"
            '  python scripts/review_receipt.py write --summary "..."\n'
            "  git commit ...\n"
            "(or name every path literally in the `git add`).\n\n"
            "See .claude/skills/eos-adversarial-review/SKILL.md."
        )
        return 0

    pathspec = _commit_pathspec(cmd, repo)
    ok, key, keyed = _receipt_state(pathspec, repo, added=added or None)
    if ok:
        return 0

    # Name the way out for the repo actually being committed to. Without the
    # flag the suggested command keys on the parent index, so following the
    # message would write a receipt that authorises somebody else's staged work
    # and still leave this commit blocked.
    repo_flag = f' --repo "{repo}"' if repo else ""
    stage_first = ""
    # The recipe must produce THIS key. A pathspec commit and an inline add of
    # the only changes key on worktree paths (`--path`); an inline add on top
    # of other staged files keys on the index after staging, so the receipt is
    # written after staging, with no `--path`.
    if pathspec or (added and not _already_staged(repo)):
        repo_flag += "".join(f" --path {shlex.quote(p)}" for p in (pathspec or added))
    elif added:
        stage_first = ("Other files are already staged, so stage first, then write the "
                       "receipt for the index (no --path), then commit:\n"
                       f"  git add {' '.join(shlex.quote(p) for p in added)}\n")
    repo_line = f"\n\nTargets the nested repo at {repo}.\n" if repo else "\n\n"

    _deny(
        f"Blocked by the adversarial-review gate: no review receipt for the "
        f"staged diff (key {key}, {len(keyed)} staged path(s))."
        f"{repo_line}"
        "Run the hostile review first (skill: eos-adversarial-review), resolve "
        "or waive each finding, then record the disposition:\n"
        f"{stage_first}"
        f'  python scripts/review_receipt.py write{repo_flag} --summary "N findings: X fixed, Y waived"\n\n'
        "For a commit that does not warrant a review (typo fix, revert, "
        "generated artifacts):\n"
        f'  python scripts/review_receipt.py write{repo_flag} --waive-all "<reason>"\n\n'
        "See .claude/skills/eos-adversarial-review/SKILL.md."
    )
    return 0


def _already_staged(repo: str | None) -> bool:
    try:
        import review_receipt as rr

        return bool(rr.staged_key(None, repo=repo)[1])
    except Exception:
        return False


if __name__ == "__main__":
    sys.exit(main())
