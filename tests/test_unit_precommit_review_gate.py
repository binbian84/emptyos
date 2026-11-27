"""The review gate inside git: `scripts/precommit_review_gate.py`, installed by
`scripts/install_review_gate_hook.py`.

Why it exists: the PreToolUse guard reads command TEXT and predicts what git
will stage, and on 2026-10-06 `git add <new file> && git commit` went through it
ungated; its hostile review then measured eight more shapes it could not see.
This gate runs where the staging has already happened, so every test here
drives a REAL `git commit` in a throwaway repo with the hook installed by the
real installer. A unit test of the key function could not have found the
original hole, and cannot prove this one closed.

Receipts go to a temporary store (`EOS_REVIEW_RECEIPT_DIR`), never the real one.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import install_review_gate_hook as installer  # noqa: E402
import review_receipt as rr  # noqa: E402


def _git(repo: Path, *args: str, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, **kw)


@pytest.fixture
def env(tmp_path: Path) -> dict:
    """A Claude shell's environment, with its own receipt store."""
    e = {k: v for k, v in os.environ.items() if k != "EOS_SKIP_REVIEW_GATE"}
    e["CLAUDECODE"] = "1"
    e["EOS_REVIEW_RECEIPT_DIR"] = str(tmp_path / "receipts")
    return e


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "repo"
    r.mkdir()
    _git(r, "init", "-q")
    _git(r, "config", "core.autocrlf", "true")
    (r / ".gitignore").write_text("*.log\n")
    (r / "a.txt").write_bytes(b"one\r\ntwo\r\n")
    (r / "bin.dat").write_bytes(b"\x80\x81\n")
    (r / "gone.txt").write_text("bye\n")
    (r / "sub").mkdir()
    (r / "sub" / "s.txt").write_text("s\n")
    _git(r, "add", ".")
    _git(r, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "base")
    assert installer.main(["--repo", str(r)]) == 0
    return r


def _commit(repo: Path, env: dict, *extra: str, cwd: Path | None = None) -> int:
    return _git(cwd or repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q",
                "-m", "x", *extra, env=env).returncode


def _receipt(repo: Path, env: dict, *paths: str) -> None:
    args = [sys.executable, str(SCRIPTS / "review_receipt.py"), "write", "--repo", str(repo),
            "--waive-all", "test"]
    for p in paths:
        args += ["--path", p]
    r = subprocess.run(args, capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stderr


# ── the original hole, and every shape the hostile review measured ──────────

def test_a_new_file_added_inline_is_gated_until_reviewed(repo, env):
    (repo / "new.txt").write_text("brand new\n")
    _git(repo, "add", "new.txt")
    assert _commit(repo, env) == 1, "the 2026-10-06 hole: a new file committed ungated"
    _git(repo, "reset", "-q")
    _receipt(repo, env, "new.txt")            # written BEFORE staging, from the worktree
    _git(repo, "add", "new.txt")
    assert _commit(repo, env) == 0


def test_a_pathspec_commit_is_checked_on_its_temporary_index(repo, env):
    (repo / "a.txt").write_bytes(b"one\r\nTWO\r\n")    # CRLF in, LF in the blob
    assert _commit(repo, env, "--", "a.txt") == 1
    _receipt(repo, env, "a.txt")
    assert _commit(repo, env, "--", "a.txt") == 0


def test_staged_bytes_not_worktree_bytes_are_what_is_attested(repo, env):
    (repo / "a.txt").write_bytes(b"one\r\nSTAGED\r\n")
    _git(repo, "add", "a.txt")
    (repo / "a.txt").write_bytes(b"one\r\nWORKTREE\r\n")
    _receipt(repo, env, "a.txt")              # attests the worktree...
    assert _commit(repo, env) == 1, "...which is not what gets committed"
    _receipt(repo, env)                       # attests the index
    assert _commit(repo, env) == 0


@pytest.mark.parametrize("stage", ["rm", "mv", "force-ignored", "subdir"])
def test_every_way_of_staging_is_gated(repo, env, stage):
    if stage == "rm":
        _git(repo, "rm", "-q", "gone.txt")
        paths, cwd = ["gone.txt"], None
    elif stage == "mv":
        _git(repo, "mv", "gone.txt", "moved.txt")
        paths, cwd = ["gone.txt", "moved.txt"], None
    elif stage == "force-ignored":
        (repo / "x.log").write_text("ignored\n")
        _git(repo, "add", "-f", "x.log")
        paths, cwd = ["x.log"], None
    else:
        (repo / "sub" / "s.txt").write_text("changed\n")
        _git(repo / "sub", "add", "s.txt")
        paths, cwd = ["sub/s.txt"], repo / "sub"
    assert _commit(repo, env, cwd=cwd) == 1, stage
    _receipt(repo, env, *paths)
    assert _commit(repo, env, cwd=cwd) == 0, stage


def test_an_ignored_file_can_be_reviewed_before_it_is_force_added(repo, env):
    """The receipt is written from the worktree, where an ignored file is
    invisible to every ordinary listing — and `git add -f` then commits it."""
    (repo / "x.log").write_text("ignored\n")
    _receipt(repo, env, "x.log")
    _git(repo, "add", "-f", "x.log")
    assert _commit(repo, env) == 0


def test_a_commit_too_big_for_one_command_line_still_keys_on_content(repo, env):
    """Hostile review 2026-10-06: 700 long paths overflowed Windows' command
    line, every path keyed as deleted, and a receipt for one content opened a
    commit of another. The key must change with content at any size."""
    deep = repo / ("d" * 60) / ("e" * 30)
    deep.mkdir(parents=True)
    for i in range(700):
        (deep / f"f{i:04d}.txt").write_text("reviewed\n")
    _git(repo, "add", ".")
    _receipt(repo, env)
    for i in range(700):
        (deep / f"f{i:04d}.txt").write_text("UNREVIEWED\n")
    _git(repo, "add", ".")
    assert _commit(repo, env) == 1, "a receipt for other bytes must not open the commit"


def test_the_gate_fails_closed_when_git_cannot_answer(monkeypatch, capsys):
    import precommit_review_gate as gate

    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.delenv("EOS_SKIP_REVIEW_GATE", raising=False)

    def broken(*a, **kw):
        raise rr.GitError("index.lock: corrupt")
    monkeypatch.setattr(rr, "_git", broken)
    assert gate.main() == 1
    assert "could not read the commit" in capsys.readouterr().err


def test_the_early_guard_predicts_the_key_git_will_compute(repo):
    """`git add b && git commit` on top of a partly staged a.txt: the guard's
    prediction must equal the receipt written after staging — one recipe that
    opens both layers."""
    (repo / "a.txt").write_bytes(b"one\r\nSTAGED\r\n")
    _git(repo, "add", "a.txt")
    (repo / "a.txt").write_bytes(b"one\r\nWORKTREE ONLY\r\n")
    (repo / "b.txt").write_text("b\n")
    predicted, paths = rr.predicted_key(["b.txt"], repo=repo)
    _git(repo, "add", "b.txt")
    assert rr.staged_key(None, repo=repo) == (predicted, paths)


@pytest.mark.parametrize("spelling", ["./new.txt", "ABSOLUTE"])
def test_a_new_file_named_another_way_is_still_attested(repo, spelling):
    (repo / "new.txt").write_text("n\n")
    name = (repo / "new.txt").as_posix() if spelling == "ABSOLUTE" else spelling
    assert rr.staged_key([name], repo=repo) == rr.staged_key(["new.txt"], repo=repo)
    assert rr.staged_key([name], repo=repo)[1] == ["new.txt"]


def test_the_installer_refuses_a_hook_that_is_not_a_shell_script():
    with pytest.raises(installer.NotInstallable):
        installer.with_block("#!/usr/bin/env python3\nprint('hi')\n")
    assert installer.with_block("#!/usr/bin/env bash\nexit 0\n").startswith("#!/usr/bin/env bash\n")


def test_the_installer_keeps_a_hook_that_is_not_utf8_byte_for_byte(tmp_path):
    r = tmp_path / "r"
    r.mkdir()
    _git(r, "init", "-q")
    hook = installer.hook_file(r)
    hook.parent.mkdir(parents=True, exist_ok=True)
    original = b"#!/bin/sh\n# caf\xe9 in latin-1\nexit 0\n"
    hook.write_bytes(original)
    assert installer.main(["--repo", str(r)]) == 0
    assert hook.read_bytes().endswith(b"# caf\xe9 in latin-1\nexit 0\n")


def test_the_installer_refuses_a_hooks_dir_shared_by_other_repos(tmp_path, monkeypatch):
    r = tmp_path / "r"
    r.mkdir()
    _git(r, "init", "-q")
    cfg = tmp_path / "global.gitconfig"
    cfg.write_text(f"[core]\n\thooksPath = {(tmp_path / 'shared').as_posix()}\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(cfg))
    assert installer.main(["--repo", str(r)]) == 1
    assert not (tmp_path / "shared" / "pre-commit").exists()


def test_a_receipt_does_not_carry_over_to_different_content(repo, env):
    (repo / "a.txt").write_bytes(b"first\r\n")
    _git(repo, "add", "a.txt")
    _receipt(repo, env)
    assert _commit(repo, env) == 0
    (repo / "a.txt").write_bytes(b"second\r\n")
    _git(repo, "add", "a.txt")
    assert _commit(repo, env) == 1


# ── who is gated ────────────────────────────────────────────────────────────

def test_a_commit_outside_a_claude_shell_is_untouched(repo, env):
    env.pop("CLAUDECODE")
    (repo / "a.txt").write_bytes(b"human\r\n")
    _git(repo, "add", "a.txt")
    assert _commit(repo, env) == 0


def test_the_emergency_escape_still_works(repo, env):
    env["EOS_SKIP_REVIEW_GATE"] = "1"
    (repo / "a.txt").write_bytes(b"emergency\r\n")
    _git(repo, "add", "a.txt")
    assert _commit(repo, env) == 0


def test_the_refusal_names_the_paths_and_the_receipt_to_write(repo, env):
    (repo / "a.txt").write_bytes(b"x\r\n")
    _git(repo, "add", "a.txt")
    r = _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", "x", env=env)
    assert r.returncode == 1
    assert "a.txt" in r.stderr and "--path a.txt" in r.stderr and "review_receipt.py" in r.stderr


# ── the key: both sides agree, and content is identity ──────────────────────

def test_a_worktree_receipt_and_the_index_key_agree_on_the_same_bytes(repo):
    """The invariant the whole design rests on."""
    (repo / "a.txt").write_bytes(b"one\r\nNEW\r\n")
    (repo / "new.txt").write_text("n\n")
    before, _ = rr.staged_key(["a.txt", "new.txt"], repo=repo)
    _git(repo, "add", "a.txt", "new.txt")
    after, _ = rr.staged_key(None, repo=repo)
    assert before == after


def test_binary_content_is_part_of_the_key(repo):
    (repo / "bin.dat").write_bytes(b"\xfe\xff\n")
    k1, _ = rr.staged_key(["bin.dat"], repo=repo)
    (repo / "bin.dat").write_bytes(b"\xfa\xfb\n")
    k2, _ = rr.staged_key(["bin.dat"], repo=repo)
    assert k1 != k2


def test_an_untracked_file_inside_a_named_directory_is_not_attested(repo):
    """`git commit sub` would not commit it, so it must not move the key."""
    (repo / "sub" / "s.txt").write_text("changed\n")
    k1, paths = rr.staged_key(["sub"], repo=repo)
    (repo / "sub" / "stray.txt").write_text("stray\n")
    k2, _ = rr.staged_key(["sub"], repo=repo)
    assert paths == ["sub/s.txt"] and k1 == k2


# ── the installer ───────────────────────────────────────────────────────────

def test_the_installer_keeps_an_existing_hook_and_runs_before_its_exec(tmp_path):
    hook = tmp_path / "pre-commit"
    existing = "#!/bin/sh\nexec python scripts/check-personal.py --staged\n"
    out = installer.with_block(existing)
    assert out.startswith("#!/bin/sh\n" + installer.BEGIN)
    assert out.index(installer.END) < out.index("exec python scripts/check-personal.py")
    assert installer.with_block(out) == out, "re-running changes nothing"


def test_the_installer_moves_a_stale_block_to_the_top(tmp_path):
    stale = f"#!/bin/sh\nexec true\n{installer.BEGIN}\npython old.py\n{installer.END}\n"
    out = installer.with_block(stale)
    assert out.count(installer.BEGIN) == 1 and "old.py" not in out
    assert out.index(installer.BEGIN) < out.index("exec true")


def test_check_reports_a_repo_without_the_gate(tmp_path, capsys):
    r = tmp_path / "bare"
    r.mkdir()
    _git(r, "init", "-q")
    assert installer.main(["--repo", str(r), "--check"]) == 1
    assert installer.main(["--repo", str(r)]) == 0
    assert installer.main(["--repo", str(r), "--check"]) == 0
