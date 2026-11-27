"""Pin `scripts/check_skills.py`'s store walk and its scope line.

Two defects, both found 2026-10-05:

* Claude Code writes `~/.claude/skills/synced/<account>/<skill>/` — a
  container with no SKILL.md of its own — and the user-store walk linted it as
  a skill, so the `skills` preflight gate failed on every run from 2026-09-19.
* The header said "+ ~/.claude/skills" whenever more than one store was walked,
  which `.agents/skills` alone satisfies, so a run without --user-skills
  claimed to have covered the user store.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_SCRIPT = ROOT / "scripts" / "check_skills.py"


def _load():
    spec = importlib.util.spec_from_file_location("check_skills_under_test", _SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


mod = _load()

_GOOD = (
    "---\nname: {slug}\ndescription: Does a thing. Use when the user says do the "
    "thing. NOT for other things.\n---\n\nbody\n"
)


def _skill(root: Path, slug: str) -> None:
    (root / slug).mkdir(parents=True)
    (root / slug / "SKILL.md").write_text(_GOOD.format(slug=slug), encoding="utf-8")


def _store(tmp_path: Path) -> Path:
    root = tmp_path / "user"
    _skill(root, "real-skill")
    (root / "_retired").mkdir()
    _skill(root / "synced" / "acct", "pdf")  # harness container, no SKILL.md
    return root


def test_user_store_skips_the_harness_container(tmp_path):
    names = [p.name for p in mod.store_dirs(_store(tmp_path), user=True)]
    assert names == ["real-skill"]


def test_a_repo_tree_still_lints_a_dir_named_synced(tmp_path):
    """The skip is scoped to the user store — in a repo tree the name is ours."""
    names = [p.name for p in mod.store_dirs(_store(tmp_path), user=False)]
    assert names == ["real-skill", "synced"]


def test_a_real_skill_without_skill_md_still_fails(tmp_path):
    """The skip must not widen into "ignore anything without SKILL.md"."""
    root = _store(tmp_path)
    (root / "broken").mkdir()
    names = [p.name for p in mod.store_dirs(root, user=True)]
    assert "broken" in names
    hard, _ = mod.lint_one(root / "broken", mirror_root=None)
    assert hard == ["broken: no SKILL.md"]


def _run_main(tmp_path, monkeypatch, capsys, *argv, agents_tree=True, repo_synced=False):
    native = tmp_path / "native"
    agents = tmp_path / "agents"
    _skill(native, "a-skill")
    if repo_synced:
        (native / "synced").mkdir()  # in a REPO tree this is ours, and broken
    if agents_tree:
        _skill(agents, "a-skill")
    monkeypatch.setattr(mod, "NATIVE", native)
    monkeypatch.setattr(mod, "MIRROR", native)  # mirror == itself, no drift
    monkeypatch.setattr(mod, "AGENTS_NATIVE", agents)
    home = tmp_path / "home"
    (home / ".claude" / "skills").mkdir(parents=True)
    _skill(home / ".claude" / "skills", "u-skill")
    _skill(home / ".claude" / "skills" / "synced" / "acct", "pdf")
    monkeypatch.setattr(mod.Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(sys, "argv", ["check_skills.py", *argv])
    rc = mod.main()
    return rc, capsys.readouterr().out


def test_scope_line_does_not_claim_the_user_store_unless_walked(
    tmp_path, monkeypatch, capsys
):
    rc, out = _run_main(tmp_path, monkeypatch, capsys)
    header = out.splitlines()[0]
    assert "~/.claude/skills" not in header
    assert ".agents/skills" in header
    assert "2 skills" in header
    assert rc == 0


def test_user_store_run_names_it_and_passes_past_the_container(
    tmp_path, monkeypatch, capsys
):
    rc, out = _run_main(tmp_path, monkeypatch, capsys, "--user-skills")
    header = out.splitlines()[0]
    assert "~/.claude/skills" in header
    assert "3 skills" in header, header
    assert "synced" not in out
    assert rc == 0


def test_main_still_lints_synced_in_a_repo_tree(tmp_path, monkeypatch, capsys):
    """main() must pass user= per store, not skip `synced` everywhere."""
    rc, out = _run_main(
        tmp_path, monkeypatch, capsys, "--user-skills", repo_synced=True
    )
    assert "synced: no SKILL.md" in out
    assert rc == 1


def test_scope_line_omits_agents_when_that_tree_is_absent(
    tmp_path, monkeypatch, capsys
):
    rc, out = _run_main(tmp_path, monkeypatch, capsys, agents_tree=False)
    header = out.splitlines()[0]
    assert ".agents/skills" not in header
    assert "1 skills" in header, header
