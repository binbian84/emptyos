"""The skill mirror check inside git: `scripts/precommit_skill_mirror.py`,
installed by `scripts/install_review_gate_hook.py`.

Why it exists: a skill shared by Claude (`.claude/skills`) and Codex
(`.agents/skills`) drifted between the two trees three times (2026-09-23,
2026-11-21, 2026-11-28), each time through a commit that changed one copy. Every
test here drives a REAL `git commit` in a throwaway repo with the hook installed
by the real installer, because what matters is which index git commits, and
`git commit <paths>` builds a temporary one a unit test of the comparison would
never see.

The environment has no `CLAUDECODE`, so the review gate that shares the hook
stays out of the way, which also proves the mirror check binds a Codex or
terminal commit, not only a Claude one.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import install_review_gate_hook as installer  # noqa: E402
import precommit_skill_mirror as mirror  # noqa: E402

C = ".claude/skills/demo"
A = ".agents/skills/demo"
SKILL = "---\nname: demo\n---\n\n# Demo\n"


def _git(repo: Path, *args: str, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, **kw)


@pytest.fixture
def env() -> dict:
    return {k: v for k, v in os.environ.items()
            if k not in ("CLAUDECODE", "EOS_SKIP_SKILL_MIRROR", "EOS_SKIP_REVIEW_GATE")}


def _write(repo: Path, rel: str, text: str | bytes) -> None:
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(text if isinstance(text, bytes) else text.encode())


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "repo"
    r.mkdir()
    _git(r, "init", "-q")
    _git(r, "config", "core.autocrlf", "false")
    for tree in (C, A):
        _write(r, f"{tree}/SKILL.md", SKILL)
        _write(r, f"{tree}/scripts/run.py", "print('x')\n")
    _write(r, ".agents/skills/codex-only/SKILL.md", "---\nname: codex-only\n---\n")
    _write(r, "readme.txt", "r\n")
    _git(r, "add", ".")
    _git(r, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "base")
    assert installer.main(["--repo", str(r)]) == 0
    return r


def _commit(repo: Path, env: dict, *paths: str) -> subprocess.CompletedProcess:
    args = ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", "x"]
    if paths:
        args += ["--only", "--", *paths]
    return _git(repo, *args, env=env)


# ── refused: one copy changes, the other does not ───────────────────────────

@pytest.mark.parametrize("side,twin", [(C, A), (A, C)], ids=["claude-side", "codex-side"])
def test_a_one_sided_edit_is_refused_and_names_the_twin(repo, env, side, twin):
    _write(repo, f"{side}/SKILL.md", SKILL + "new line\n")
    _git(repo, "add", f"{side}/SKILL.md")
    r = _commit(repo, env)
    assert r.returncode == 1
    assert f"{twin}/SKILL.md" in r.stderr and "cp " in r.stderr


def test_a_pathspec_commit_naming_one_copy_is_refused_on_its_temporary_index(repo, env):
    """Both copies equal in the worktree, but `git commit <one path>` commits HEAD's twin."""
    for tree in (C, A):
        _write(repo, f"{tree}/scripts/run.py", "print('y')\n")
    assert _commit(repo, env, f"{C}/scripts/run.py").returncode == 1
    assert _commit(repo, env, f"{C}/scripts/run.py", f"{A}/scripts/run.py").returncode == 0


def test_a_file_added_to_one_tree_only_is_refused(repo, env):
    _write(repo, f"{C}/references/extra.md", "more\n")
    _git(repo, "add", f"{C}/references/extra.md")
    r = _commit(repo, env)
    assert r.returncode == 1 and "has no twin" in r.stderr


def test_a_file_deleted_from_one_tree_only_is_refused(repo, env):
    _git(repo, "rm", "-q", f"{A}/scripts/run.py")
    r = _commit(repo, env)
    assert r.returncode == 1 and f"{C}/scripts/run.py" in r.stderr


# ── passes ──────────────────────────────────────────────────────────────────

def test_both_copies_changed_alike_pass(repo, env):
    for tree in (C, A):
        _write(repo, f"{tree}/SKILL.md", SKILL + "same\n")
    _git(repo, "add", C, A)
    assert _commit(repo, env).returncode == 0


def test_line_endings_alone_are_not_drift(repo, env):
    _write(repo, f"{C}/SKILL.md", SKILL.replace("\n", "\r\n"))
    _git(repo, "add", f"{C}/SKILL.md")
    assert _commit(repo, env).returncode == 0


def test_a_skill_in_one_tree_only_is_not_gated(repo, env):
    _write(repo, ".agents/skills/codex-only/SKILL.md", "---\nname: codex-only\n---\nchanged\n")
    _git(repo, "add", ".agents/skills/codex-only/SKILL.md")
    assert _commit(repo, env).returncode == 0


@pytest.mark.parametrize("flagged,other", [(C, A), (A, C)], ids=["flag-in-claude", "flag-in-codex"])
def test_an_opt_out_in_either_tree_alone_exempts_the_skill(repo, env, flagged, other):
    """The flag sits in ONE tree; the other copy is edited and never matches."""
    _write(repo, f"{flagged}/SKILL.md", "---\nname: demo\nscript_sync: false\n---\n")
    _write(repo, f"{other}/scripts/run.py", "print('only here')\n")
    _git(repo, "add", flagged, other)
    assert _commit(repo, env).returncode == 0


@pytest.mark.parametrize("rel", ["notes-memory.md", "data.json", "scripts/__pycache__/x.py"])
def test_files_outside_the_mirror_set_are_not_gated(repo, env, rel):
    _write(repo, f"{C}/{rel}", "local\n")
    _git(repo, "add", "-f", f"{C}/{rel}")
    assert _commit(repo, env).returncode == 0


def test_removing_a_shared_skill_from_both_trees_passes(repo, env):
    _git(repo, "rm", "-rq", C, A)
    assert _commit(repo, env).returncode == 0


def test_removing_one_file_from_both_trees_while_the_skill_stays_passes(repo, env):
    _git(repo, "rm", "-q", f"{C}/scripts/run.py", f"{A}/scripts/run.py")
    assert _commit(repo, env).returncode == 0


def test_a_twin_holding_only_unmirrored_files_still_counts_as_present(repo, env):
    """`.agents` keeps the skill only as a data file: a new SKILL.md in `.claude`
    then has no twin, which must be refused, not waved through as one-sided."""
    _git(repo, "rm", "-q", f"{A}/SKILL.md", f"{A}/scripts/run.py")
    _write(repo, f"{A}/data.json", "{}\n")
    _git(repo, "add", f"{A}/data.json")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "prep",
         env={**env, "EOS_SKIP_SKILL_MIRROR": "1"})
    _write(repo, f"{C}/SKILL.md", SKILL + "edited\n")
    _git(repo, "add", f"{C}/SKILL.md")
    r = _commit(repo, env)
    assert r.returncode == 1 and "has no twin" in r.stderr


@pytest.mark.parametrize("new", ["go.py", "run.txt"], ids=["to-mirrored", "out-of-mirror-set"])
def test_renaming_one_copy_only_is_refused(repo, env, new):
    """`run.txt` is not mirrored, so only the vanished `run.py` can say the
    `.agents` twin is orphaned; folding renames would drop that path."""
    _git(repo, "mv", f"{C}/scripts/run.py", f"{C}/scripts/{new}")
    r = _commit(repo, env)
    assert r.returncode == 1 and "has no twin" in r.stderr


def test_a_commit_that_touches_no_skill_passes(repo, env):
    _write(repo, "readme.txt", "changed\n")
    _git(repo, "add", "readme.txt")
    assert _commit(repo, env).returncode == 0


def test_the_escape_lets_a_deliberate_one_sided_commit_through(repo, env):
    _write(repo, f"{C}/SKILL.md", SKILL + "wip\n")
    _git(repo, "add", f"{C}/SKILL.md")
    env["EOS_SKIP_SKILL_MIRROR"] = "0"
    assert _commit(repo, env).returncode == 1, "only the value 1 escapes"
    env["EOS_SKIP_SKILL_MIRROR"] = "1"
    assert _commit(repo, env).returncode == 0


def test_a_large_skill_commit_reads_blobs_in_one_process(repo, env, monkeypatch):
    """A per-file `git` call took ~22 s for 600 files on Windows."""
    for i in range(40):
        for tree in (C, A):
            _write(repo, f"{tree}/references/r{i}.md", f"ref {i}\n")
    _git(repo, "add", C, A)
    calls: list[tuple] = []
    real = mirror._git

    def counting(r, *args, **kw):
        calls.append(args)
        return real(r, *args, **kw)

    monkeypatch.setattr(mirror, "_git", counting)
    assert mirror.findings(repo) == []
    assert len(calls) <= 4, calls


# ── wiring ──────────────────────────────────────────────────────────────────

def test_the_installed_hook_runs_the_mirror_check_before_the_review_gate(repo):
    text = (repo / ".git" / "hooks" / "pre-commit").read_text()
    assert text.index("precommit_skill_mirror.py") < text.index("precommit_review_gate.py")


def test_it_fails_closed_when_git_cannot_answer(monkeypatch, capsys):
    def boom(*_a, **_k):
        raise subprocess.CalledProcessError(128, "git")
    monkeypatch.delenv("EOS_SKIP_SKILL_MIRROR", raising=False)
    monkeypatch.setattr(mirror, "_git", boom)
    assert mirror.main() == 1
    assert "could not read" in capsys.readouterr().err
