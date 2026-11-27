"""Pin the skill↔vault drift checker in both directions.

The value of this checker is entirely in what it does NOT fire on. Measured
2026-07-28, a naive byte-compare over every skill present in both places
flagged 12 of 33, and 7 of those were intentional: the tracked copy uses
``{vault}`` / ``{home}`` placeholders because CLAUDE.md rule 13 bans personal
paths from git, while the vault copy has them expanded. So the opt-in marker is
the mechanism, and "an unmarked skill is never checked" is the property most
worth pinning.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_skill_vault_sync.py"


@pytest.fixture(scope="module")
def checker():
    spec = importlib.util.spec_from_file_location("check_skill_vault_sync", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _skill(root: Path, name: str, body: str, *, marked: bool) -> Path:
    d = root / name
    d.mkdir(parents=True, exist_ok=True)
    marker = "\nvault_sync: true" if marked else ""
    text = f"---\nname: {name}\ndescription: x{marker}\n---\n\n{body}\n"
    # write_bytes, not write_text: on Windows write_text translates \n to \r\n,
    # which would make the line-ending test below assert against \r\r\n.
    (d / "SKILL.md").write_bytes(text.encode("utf-8"))
    return d / "SKILL.md"


def _wire(checker, monkeypatch, repo: Path, vault: Path, subs=()):
    monkeypatch.setattr(checker, "REPO_ROOT", repo)
    monkeypatch.setattr(checker, "SKILL_ROOTS", ("skills",))
    monkeypatch.setattr(checker, "vault_skills_dir", lambda: vault)
    # Never this machine's real substitution table: tests must not depend on it.
    monkeypatch.setattr(checker, "load_subs", lambda: list(subs))


def test_unmarked_skill_is_never_checked(checker, tmp_path, monkeypatch):
    """The false-positive guard: placeholder templating must not be flagged."""
    repo, vault = tmp_path / "repo", tmp_path / "vault"
    _skill(repo / "skills", "templated", "path is {vault}/notes", marked=False)
    # A synthetic expanded path, not this machine's real one: the fixture only
    # needs to *differ* from the repo copy's `{vault}` placeholder, and
    # check-personal (CLAUDE.md rule 13) blocks the real value from git — which
    # is the same rule this checker exists to support.
    _skill(vault, "templated", "path is X:/Example Vault/notes", marked=False)
    _wire(checker, monkeypatch, repo, vault)
    findings, checked = checker.check()
    assert checked == []
    assert findings == []


def test_marked_and_identical_is_clean(checker, tmp_path, monkeypatch):
    repo, vault = tmp_path / "repo", tmp_path / "vault"
    _skill(repo / "skills", "synced", "same body", marked=True)
    _skill(vault, "synced", "same body", marked=True)
    _wire(checker, monkeypatch, repo, vault)
    findings, checked = checker.check()
    assert checked == ["synced"]
    assert findings == []


def test_marked_and_drifted_is_reported(checker, tmp_path, monkeypatch):
    repo, vault = tmp_path / "repo", tmp_path / "vault"
    _skill(repo / "skills", "synced", "repo body", marked=True)
    _skill(vault, "synced", "vault body", marked=True)
    _wire(checker, monkeypatch, repo, vault)
    findings, _ = checker.check()
    assert [f["problem"] for f in findings] == ["drifted"]


def test_line_endings_alone_are_not_drift(checker, tmp_path, monkeypatch):
    """A CRLF vault copy of an LF repo file is the same file."""
    repo, vault = tmp_path / "repo", tmp_path / "vault"
    a = _skill(repo / "skills", "synced", "line one\nline two", marked=True)
    b = _skill(vault, "synced", "line one\nline two", marked=True)
    b.write_bytes(a.read_bytes().replace(b"\n", b"\r\n"))
    _wire(checker, monkeypatch, repo, vault)
    findings, _ = checker.check()
    assert findings == []


def _wire_real_layout(checker, monkeypatch, tmp_path):
    """The vault's skills dir at the conventional `_claude/skills` subpath, so
    the checker can derive the vault root that `{vault}` expands to. A synthetic
    root, not this machine's real one (check-personal blocks that from git)."""
    repo, root = tmp_path / "repo", tmp_path / "Example Vault"
    vault = root / "_claude" / "skills"
    monkeypatch.setattr(checker.Path, "home", classmethod(lambda cls: tmp_path / "home"))
    _wire(checker, monkeypatch, repo, vault)
    return repo, root, vault


def test_an_expanded_placeholder_is_not_drift(checker, tmp_path, monkeypatch):
    repo, root, vault = _wire_real_layout(checker, monkeypatch, tmp_path)
    _skill(repo / "skills", "s", "see {vault}/70_Media and {home}/x", marked=True)
    _skill(vault, "s", f"see {root.as_posix()}/70_Media and {(tmp_path / 'home').as_posix()}/x",
           marked=True)
    assert checker.check()[0] == []


def test_a_vault_copy_mixing_literal_and_expanded_is_not_drift(checker, tmp_path, monkeypatch):
    repo, root, vault = _wire_real_layout(checker, monkeypatch, tmp_path)
    _skill(repo / "skills", "s", "a {vault}/one\nb {vault}/two", marked=True)
    _skill(vault, "s", f"a {root.as_posix()}/one\nb {{vault}}/two", marked=True)
    assert checker.check()[0] == []


def test_content_drift_is_still_reported_after_folding(checker, tmp_path, monkeypatch):
    repo, root, vault = _wire_real_layout(checker, monkeypatch, tmp_path)
    _skill(repo / "skills", "s", "see {vault}/70_Media", marked=True)
    _skill(vault, "s", f"see {root.as_posix()}/70_Media\nplus a section the repo lacks",
           marked=True)
    assert [f["problem"] for f in checker.check()[0]] == ["drifted"]


def test_a_vault_under_home_folds_to_vault_not_home(checker, tmp_path, monkeypatch):
    # Longest value first: the root's own path contains the home path.
    repo, vault_root = tmp_path / "repo", tmp_path / "home" / "Vault"
    monkeypatch.setattr(checker.Path, "home", classmethod(lambda cls: tmp_path / "home"))
    _wire(checker, monkeypatch, repo, vault_root / "_claude" / "skills")
    _skill(repo / "skills", "s", "see {vault}/notes", marked=True)
    _skill(vault_root / "_claude" / "skills", "s", f"see {vault_root.as_posix()}/notes",
           marked=True)
    assert checker.check()[0] == []


def test_a_backslash_form_from_the_sync_table_is_not_drift(checker, tmp_path, monkeypatch):
    # The sync scrubs with .eos-personal-subs, which carries forms the derived
    # values cannot (backslash, other machines); the fold must use it too.
    repo, vault = tmp_path / "repo", tmp_path / "vault"
    _wire(checker, monkeypatch, repo, vault, subs=[(r"X:\Example Vault", "{vault}")])
    _skill(repo / "skills", "s", r"see {vault}\70_Media", marked=True)
    _skill(vault, "s", r"see X:\Example Vault\70_Media", marked=True)
    assert checker.check()[0] == []


def test_a_repo_copy_carrying_a_literal_path_is_drift(checker, tmp_path, monkeypatch):
    # Only the vault side folds: a literal path in the tracked copy is a leak,
    # and the checker must not certify it as in sync.
    repo, root, vault = _wire_real_layout(checker, monkeypatch, tmp_path)
    _skill(repo / "skills", "s", f"see {root.as_posix()}/70_Media", marked=True)
    _skill(vault, "s", "see {vault}/70_Media", marked=True)
    assert [f["problem"] for f in checker.check()[0]] == ["drifted"]


def test_the_vault_root_needs_the_whole_subpath_component(checker, tmp_path, monkeypatch):
    monkeypatch.setattr(checker, "load_subs", lambda: [])
    lookalike = tmp_path / "x" / "my_claude" / "skills"
    assert "{vault}" not in [ph for _, ph in checker.placeholder_pairs(lookalike)]
    real = tmp_path / "x" / "_claude" / "skills"
    assert ((tmp_path / "x").as_posix(), "{vault}") in checker.placeholder_pairs(real)


def test_missing_vault_copy_is_reported(checker, tmp_path, monkeypatch):
    repo, vault = tmp_path / "repo", tmp_path / "vault"
    _skill(repo / "skills", "synced", "body", marked=True)
    vault.mkdir(parents=True, exist_ok=True)
    _wire(checker, monkeypatch, repo, vault)
    findings, _ = checker.check()
    assert [f["problem"] for f in findings] == ["missing in vault"]


def test_marker_must_be_in_frontmatter_not_the_body(checker, tmp_path, monkeypatch):
    """Prose mentioning the marker must not silently opt a skill in."""
    repo, vault = tmp_path / "repo", tmp_path / "vault"
    _skill(
        repo / "skills", "prose",
        "Set `vault_sync: true` to opt in.", marked=False,
    )
    _skill(vault, "prose", "totally different", marked=False)
    _wire(checker, monkeypatch, repo, vault)
    _findings, checked = checker.check()
    assert checked == []


def test_no_vault_configured_reports_rather_than_crashes(
    checker, tmp_path, monkeypatch,
):
    repo = tmp_path / "repo"
    _skill(repo / "skills", "synced", "body", marked=True)
    monkeypatch.setattr(checker, "REPO_ROOT", repo)
    monkeypatch.setattr(checker, "SKILL_ROOTS", ("skills",))
    monkeypatch.setattr(checker, "vault_skills_dir", lambda: None)
    findings, _ = checker.check()
    assert [f["problem"] for f in findings] == ["no vault configured"]


def test_live_tree_is_clean(checker):
    """The real repo must stay in sync — this is the regression net.

    Needs a configured vault: a fresh clone has no emptyos.toml (it ships
    emptyos.example.toml), so `check()` returns the "no vault configured"
    finding and this read as drift rather than as an unconfigured machine.
    The no-vault behaviour is pinned by its own test above.
    """
    findings, checked = checker.check()
    # One "no vault configured" finding per synced skill, so compare them all —
    # matching a one-item list skipped only while exactly one skill was synced.
    if findings and all(f["problem"] == "no vault configured" for f in findings):
        pytest.skip("no vault configured; nothing to reconcile against")
    assert checked, "expected at least one skill marked vault_sync: true"
    assert findings == [], f"skill/vault drift: {findings}"
