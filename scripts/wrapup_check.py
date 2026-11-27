#!/usr/bin/env python3
"""Is this session ready to wrap up? The mechanical half of the answer.

`/eos-session-wrapup` Step 0 runs this before any housekeeping. The session
passes the files IT touched (only the session knows which those are; another
session's work in the same tree is none of its business). The script reports:

  blockers  — things that stop the wrapup's commit, or would make it wrong:
              uncommitted paths in a review-gated repo (this repo or a repo
              nested inside it) for which no commit form has a matching
              adversarial-review receipt, a named path git has never seen, a
              path outside any work tree, and leftover merge-conflict markers.
  notes     — things the wrapup must do or say, but which do not block it:
              which commit form the receipt opens, gitignored paths that will
              not be committed, uncommitted files in ungated repos (the vault),
              a clone without the gate hook, which test files cover the touched
              apps, touched tests that still need a red run, Python edits that
              need a daemon restart, commits not yet pushed.

The judgment half (did the requested scope land, are there open promises in the
conversation, can a plan row close) is the session's own, done in the skill.

The gate (`precommit_review_gate.py`) keys on the index as it stands at commit
time, so a receipt matches only one way of committing. Three are checked, each
with the key `review_receipt` itself computes for it:

  `git commit <paths>`                  staged_key(paths_only=dirty)
  `git add <paths> && git commit`       predicted_key(dirty)
  `git commit` (index already staged)   staged_key()  — only when every staged
                                        path is one of this session's

The report names the forms whose receipt exists; use one of those.

Usage:
  python scripts/wrapup_check.py --paths apps/x/app.py tests/test_sys_x.py
  python scripts/wrapup_check.py --paths ... --json

Paths are relative to the current directory, or absolute.
Exit codes: 0 = no blockers, 1 = blockers, 2 = git failure.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import review_receipt as rr  # noqa: E402

REPO = rr.REPO
_CONFLICT = re.compile(rb"^(<{7}|>{7})( |$)", re.MULTILINE)
_DAEMON_PY = ("apps/", "plugins/", "emptyos/", "engines/")
_GATE_MARK = "precommit_review_gate"


def _git(*args: str, repo: Path, check: bool = False) -> str:
    # --no-optional-locks: status must not take index.lock while a parallel
    # session may be running `git add` in the same tree.
    return rr._git("--no-optional-locks", *args, repo=repo, check=check)


def _locate(p: str) -> Path:
    """Absolute path WITHOUT following a symlink at the leaf: a retargeted
    symlink is itself the change, not the file it now points at."""
    a = Path(os.path.abspath(p))
    parent = a.parent
    while not parent.exists() and parent != parent.parent:
        parent = parent.parent
    return parent.resolve() / a.relative_to(parent)


def _repo_of(path: Path) -> Path | None:
    d = path.parent
    while not d.exists() and d != d.parent:
        d = d.parent
    top = _git("rev-parse", "--show-toplevel", repo=d).strip()
    return Path(top).resolve() if top else None


GATED_ROOTS = [REPO]   # tests add their throwaway repo here


def _gated(repo: Path) -> bool:
    """The review gate covers this repo and repos nested inside it
    (apps/personal), never an outside repo such as the vault."""
    return any(repo == r or r in repo.parents for r in GATED_ROOTS)


def _hook_installed(repo: Path) -> bool:
    hook = _git("rev-parse", "--git-path", "hooks/pre-commit", repo=repo).strip()
    p = Path(hook) if os.path.isabs(hook) else repo / hook
    try:
        return _GATE_MARK in p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False


def _status(repo: Path, rel: list[str]) -> tuple[set[str], set[str]]:
    """(dirty, ignored) among `rel`. A rename's source is part of the change."""
    out = _git("status", "--porcelain=v1", "-z", "--untracked-files=all",
               "--ignored=matching", "--", *rel, repo=repo, check=True)
    dirty, ignored, fields, i = set(), set(), rr._z(out), 0
    while i < len(fields):
        xy, name = fields[i][:2], fields[i][3:]
        if xy == "!!":
            ignored.add(name)
        else:
            dirty.add(name)
        # -z prints a rename/copy source as its own field with no XY prefix;
        # X or Y may carry the R (Y does for an intent-to-add rename).
        if "R" in xy or "C" in xy:
            if "R" in xy and i + 1 < len(fields):
                dirty.add(fields[i + 1])
            i += 1
        i += 1
    return dirty, ignored


def _known(repo: Path, rel: str) -> bool:
    """On disk (or a dangling symlink), or in git history (a deletion)."""
    if (repo / rel).exists() or (repo / rel).is_symlink():
        return True
    return bool(_git("log", "-1", "--format=%h", "--", rel, repo=repo).strip())


def _app_id(path: Path) -> str | None:
    """The id from the nearest manifest.toml above `path` inside apps/."""
    apps = REPO / "apps"
    d = path.parent
    while apps in d.parents or d == apps:
        m = d / "manifest.toml"
        if m.is_file():
            try:
                return tomllib.loads(m.read_text(encoding="utf-8"))["app"]["id"]
            except Exception:
                return None
        d = d.parent
    return None


def _receipt_forms(repo: Path, dirty: list[str]) -> list[str]:
    """Commit forms whose gate key already has a receipt and which commit
    only this session's paths."""
    forms = []
    if rr.load_receipt(rr.staged_key(paths_only=dirty, repo=repo)[0]):
        forms.append("git commit <paths>")
    # The two index-based forms commit whatever else is staged too, so they
    # count only while every path they would commit is this session's.
    key, would = rr.predicted_key(dirty, repo=repo)
    if set(would) <= set(dirty) and rr.load_receipt(key):
        forms.append("git add <paths> && git commit")
    key, staged = rr.staged_key(repo=repo)
    if staged and set(staged) <= set(dirty) and rr.load_receipt(key):
        forms.append("git commit (index as staged)")
    return forms


def check(paths: list[str]) -> dict:
    blockers: list[str] = []
    notes: list[str] = []
    located = [_locate(p) for p in paths]

    by_repo: dict[Path, list[str]] = {}
    for a in located:
        repo = _repo_of(a)
        if repo is None:
            blockers.append(f"path outside any git work tree: {a}")
            continue
        by_repo.setdefault(repo, []).append(a.relative_to(repo).as_posix())

    dirty_all: list[str] = []
    hook_warned = False
    for repo, rel in by_repo.items():
        label = "" if repo == REPO else f" in {repo.name}"
        unknown = [r for r in rel if not _known(repo, r)]
        for r in unknown:
            blockers.append(f"unknown path (not on disk, never in git){label}: {r}")
        dirty_set, ignored = _status(repo, [r for r in rel if r not in unknown])
        for r in sorted(ignored):
            notes.append(f"gitignored, will not be committed{label}: {r}")
        dirty = sorted(dirty_set)
        if not dirty:
            continue
        dirty_all += dirty if repo == REPO else [f"{repo.name}:{d}" for d in dirty]

        for r in dirty:
            f = repo / r
            if f.is_file() and not f.is_symlink() and _CONFLICT.search(f.read_bytes()):
                blockers.append(f"merge-conflict marker in {r}{label}")

        if not _gated(repo):
            notes.append(f"{len(dirty)} uncommitted path(s){label} (no review gate there)")
            continue
        if not hook_warned and not _hook_installed(repo):
            hook_warned = True
            notes.append(f"review gate hook not installed{label or ' in this clone'} — "
                         "python scripts/install_review_gate_hook.py")
        forms = _receipt_forms(repo, dirty)
        if forms:
            notes.append(f"receipt opens the gate{label} for: " + "; ".join(forms))
        else:
            flag = "" if repo == REPO else f" --repo {repo.as_posix()}"
            blockers.append(
                f"no adversarial-review receipt for the {len(dirty)} uncommitted "
                f"path(s){label} — run /eos-adversarial-review, then "
                f"`python scripts/review_receipt.py write{flag} --path ...`")

    in_main = [a.relative_to(REPO).as_posix() for a in located if REPO in a.parents]
    for app in sorted({i for a in located if (i := _app_id(a))}):
        t = f"tests/test_sys_{app}.py"
        notes.append(f"app '{app}': run {t}" if (REPO / t).is_file()
                     else f"app '{app}': no {t} — say which tests cover it")
    tests = [p for p in in_main if p.startswith("tests/") and Path(p).name.startswith("test_")]
    if tests:
        notes.append(f"{len(tests)} test file(s) touched — each new test needs a "
                     "red run (eos-mutation-verify): " + ", ".join(tests))
    py = [p for p in in_main if p.endswith(".py") and p.startswith(_DAEMON_PY)]
    if py:
        notes.append(f"{len(py)} daemon-imported .py file(s) changed — live-verify "
                     "needs a daemon restart (the user's, or a sandbox lease)")
    ahead = _git("rev-list", "--count", "@{u}..HEAD", repo=REPO).strip()
    if ahead and ahead != "0":
        notes.append(f"{ahead} commit(s) not pushed")

    return {"ready": not blockers, "blockers": blockers, "notes": notes,
            "uncommitted": dirty_all, "paths": len(paths)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--paths", nargs="+", required=True,
                    help="files this session touched (relative to cwd, or absolute)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        res = check(args.paths)
    except rr.GitError as e:
        print(f"git failed: {e}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(res, indent=2, ensure_ascii=False))
    else:
        print("READY (mechanical checks)" if res["ready"] else
              f"NOT READY — {len(res['blockers'])} blocker(s)")
        print(f"  {res['paths']} path(s) named, {len(res['uncommitted'])} uncommitted")
        for b in res["blockers"]:
            print(f"  ✗ {b}")
        for n in res["notes"]:
            print(f"  · {n}")
    return 0 if res["ready"] else 1


if __name__ == "__main__":
    sys.exit(main())
