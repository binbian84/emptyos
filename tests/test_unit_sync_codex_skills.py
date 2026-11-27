"""`scripts/sync_codex_skills.py` — keep `~/.codex/skills` in step with
`~/.claude/skills` without overwriting an edit made on the Codex side.

Stores are throwaway directories; the vault-git history is injected (`hist=`)
except in the one test that builds a real git repo, so nothing here reads the
real stores or the real vault. Expected values are stated in the test, not
derived from the module.
"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import sync_codex_skills as sc  # noqa: E402

SKILL = ("---\nname: demo\nvisibility: public\n"
         "description: Do X. Use when the user says \"read <file>\".\nvault_sync: true\n---\n\n"
         "Run `~/.claude/skills/demo/run.py`; the repo copy is `.claude/skills/demo/`.\n")
CODEX = ("---\nname: demo\n"
         "description: Do X. Use when the user says \"read file\".\n---\n\n"
         "Run `~/.codex/skills/demo/run.py`; the repo copy is `.claude/skills/demo/`.\n")
STUB = "---\nname: demo\ndescription: d\n---\n"


def _w(path: Path, text: str | bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text if isinstance(text, bytes) else text.encode())


@pytest.fixture
def stores(tmp_path):
    claude, codex = tmp_path / "claude", tmp_path / "codex"
    for store in (claude, codex):
        _w(store / "demo" / "SKILL.md", STUB)  # a directory is a skill only with a SKILL.md
    return claude, codex, tmp_path / "backup"


def _states(result) -> dict[str, str]:
    return {f"{f['skill']}/{f['file']}": f["state"] for f in result["files"]}


def _one(result, rel):
    return _states(result)[rel]


no_history = lambda _p: []  # noqa: E731


# ── codex_form: what the Codex copy should say ──────────────────────────────

def test_codex_form_rewrites_home_paths_keys_and_the_description():
    assert sc.codex_form(SKILL, "SKILL.md") == CODEX
    body = "a <b> c ~/.claude/skills/x/\n"
    assert sc.codex_form(body, "notes.md") == "a <b> c ~/.codex/skills/x/\n", \
        "only a SKILL.md gets its description and keys rewritten"


def test_only_the_frontmatter_description_loses_its_angle_brackets():
    text = "---\nname: d\ndescription: a <b>\n---\n\n```yaml\ndescription: keep <this>\n```\n"
    assert sc.codex_form(text, "SKILL.md").endswith("description: keep <this>\n```\n")


def test_refused_keys_go_with_their_continuation_lines_and_allowed_ones_stay():
    text = ("---\nname: d\ncompatibility:\n  claude: yes\n  codex: no\n"
            "description: x\nmetadata:\n  owner: me\nvisibility: private\n---\nbody\n")
    assert sc.codex_form(text, "SKILL.md") == (
        "---\nname: d\ndescription: x\nmetadata:\n  owner: me\n---\nbody\n")


def test_codex_form_frontmatter_passes_codex_validator_key_set():
    out = sc.codex_form(SKILL, "SKILL.md")
    keys = {ln.split(":")[0] for ln in out.split("---")[1].splitlines() if ln and ln[0].isalpha()}
    assert keys <= sc.CODEX_KEYS == {"name", "description", "license", "allowed-tools", "metadata"}


def test_the_key_set_matches_codexs_own_validator_when_present():
    validator = Path.home() / ".codex/skills/.system/skill-creator/scripts/quick_validate.py"
    if not validator.is_file():
        pytest.skip("Codex skill-creator validator not installed on this machine")
    for node in ast.walk(ast.parse(validator.read_text(encoding="utf-8"))):
        if (isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id == "allowed_properties"):
            assert ast.literal_eval(node.value) == sc.CODEX_KEYS
            return
    pytest.fail("allowed_properties not found in the validator")


def test_codex_form_drops_claude_only_and_unwraps_codex_only_blocks():
    text = ("one\n<!-- claude-only -->\nUse the Explore agent.\n<!-- /claude-only -->\n"
            "<!-- codex-only -->\nSearch directly.\n<!-- /codex-only -->\ntwo\n")
    assert sc.codex_form(text, "notes.md") == "one\nSearch directly.\ntwo\n"


def test_home_paths_without_a_trailing_slash_and_absolute_ones(monkeypatch):
    monkeypatch.setattr(sc, "HOME", Path("C:/Users/someone"))
    out = sc.codex_form("in ~/.claude/skills. And C:/Users/someone/.claude/skills/x\n"
                        "but not ~/.claude/skills-old/\n", "a.md")
    assert out == ("in ~/.codex/skills. And C:/Users/someone/.codex/skills/x\n"
                   "but not ~/.claude/skills-old/\n")


# ── classification ──────────────────────────────────────────────────────────

def test_in_step_stale_missing_and_codex_edited(stores):
    claude, codex, _ = stores
    _w(claude / "demo" / "SKILL.md", SKILL)
    _w(codex / "demo" / "SKILL.md", CODEX)                          # in step
    _w(claude / "demo" / "ref.md", "new line\n")
    _w(codex / "demo" / "ref.md", "old line\n")                     # an earlier version
    _w(claude / "demo" / "added.md", "only in claude\n")            # missing in Codex
    _w(claude / "demo" / "tip.md", "shared\n")
    _w(codex / "demo" / "tip.md", "shared\nCodex wrote this\n")     # a Codex addition
    hist = lambda p: ["old line\n"] if p.name == "ref.md" else []  # noqa: E731
    assert _states(sc.scan(claude, codex, hist=hist)) == {
        "demo/SKILL.md": "in-step", "demo/ref.md": "stale",
        "demo/added.md": "missing", "demo/tip.md": "codex-edited"}


def test_a_codex_deletion_is_an_edit_not_staleness(stores):
    """Codex removed a line every Claude version has: re-adding it would undo it."""
    claude, codex, _ = stores
    _w(claude / "demo" / "a.md", "keep\nCodex deleted this\nnew\n")
    _w(codex / "demo" / "a.md", "keep\n")
    hist = lambda p: ["keep\nCodex deleted this\n"]  # noqa: E731
    assert _one(sc.scan(claude, codex, hist=hist), "demo/a.md") == "codex-edited"


def test_lines_drawn_from_two_versions_are_not_one_earlier_version(stores):
    claude, codex, _ = stores
    _w(claude / "demo" / "a.md", "v3 intro\nbody\n")
    _w(codex / "demo" / "a.md", "v1 intro\nbody\nv2 tail\n")
    hist = lambda p: ["v1 intro\nbody\n", "v2 intro\nbody\nv2 tail\n"]  # noqa: E731
    assert _one(sc.scan(claude, codex, hist=hist), "demo/a.md") == "codex-edited"


def test_an_old_all_paths_conversion_and_dropped_keys_are_not_codex_edits(stores):
    claude, codex, _ = stores
    _w(claude / "demo" / "a.md", "see `.claude/skills/other/`\nnew\n")
    _w(codex / "demo" / "a.md", "see `.codex/skills/other/`\n")
    hist = lambda p: ["see `.claude/skills/other/`\n"]  # noqa: E731
    assert _one(sc.scan(claude, codex, hist=hist), "demo/a.md") == "stale"


def test_crlf_alone_is_in_step(stores):
    claude, codex, _ = stores
    _w(claude / "demo" / "a.md", "one\ntwo\n")
    _w(codex / "demo" / "a.md", "one\r\ntwo\r\n")
    assert _one(sc.scan(claude, codex, hist=no_history), "demo/a.md") == "in-step"


def test_a_past_version_committed_with_crlf_still_matches(stores):
    """`git show` hands back the blob's own line endings, unlike `read_text`."""
    claude, codex, _ = stores
    _w(claude / "demo" / "a.md", "new\n")
    _w(codex / "demo" / "a.md", "old\nlines\n")
    hist = lambda p: ["old\r\nlines\r\n"]  # noqa: E731
    assert _one(sc.scan(claude, codex, hist=hist), "demo/a.md") == "stale"


def test_binary_files_compare_as_bytes(stores):
    claude, codex, _ = stores
    _w(claude / "demo" / "img.png", b"\x89PNG\xff\x00")
    _w(codex / "demo" / "img.png", b"\x89PNG\xff\x00")
    _w(claude / "demo" / "b.png", b"\xff\x01")
    _w(codex / "demo" / "b.png", b"\xff\x02")
    states = _states(sc.scan(claude, codex, hist=no_history))
    assert states["demo/img.png"] == "in-step" and states["demo/b.png"] == "codex-edited"


def test_secrets_state_sidecars_caches_and_non_skills_are_left_alone(stores):
    claude, codex, _ = stores
    for rel in ("notes-memory.md", "__pycache__/x.pyc", ".env", "scripts/.cache/k.md",
                "usage.json", "cache.json"):
        _w(claude / "demo" / rel, "x\n")
    _w(claude / "_retired" / "old" / "SKILL.md", "x")
    _w(claude / "synced" / "bucket" / "SKILL.md", "x")
    _w(claude / "synced" / "SKILL.md", "x")
    _w(claude / "no-skill-md" / "README.md", "x")
    _w(codex / ".system" / "skill-creator" / "SKILL.md", "codex's own")
    _w(codex / "codex-only-skill" / "SKILL.md", "x")
    _w(codex / "demo" / "codex-extra.md", "x")
    result = sc.scan(claude, codex, hist=no_history)
    assert _states(result) == {"demo/SKILL.md": "in-step"}
    assert result["codex_only"] == ["codex-only-skill"]
    assert result["codex_only_files"] == ["demo/codex-extra.md"]


def test_history_reads_only_this_files_past_from_a_real_repo(tmp_path):
    repo = tmp_path / "vault"
    f = repo / "skills" / "demo" / "SKILL.md"
    other = repo / "skills" / "demo" / "other.md"
    g = lambda *a: subprocess.run(["git", *a], cwd=repo, check=True, capture_output=True)  # noqa: E731
    repo.mkdir()
    g("init", "-q")
    for text in ("v1\n", "v2\n"):
        _w(f, text)
        _w(other, "other " + text)
        g("add", ".")
        g("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", text)
    _w(other, "a sibling-only commit\n")
    g("add", ".")
    g("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "sibling")
    assert [t.replace("\r\n", "\n") for t in sc.history(f)] == ["v2\n", "v1\n"]
    assert sc.history(tmp_path / "not-a-repo" / "x.md") == []


# ── apply ───────────────────────────────────────────────────────────────────

def _apply_fixture(stores):
    claude, codex, backup = stores
    _w(claude / "demo" / "ref.md", "new ~/.claude/skills/demo/\n")
    _w(codex / "demo" / "ref.md", "old\n")
    _w(claude / "demo" / "tip.md", "shared\n")
    _w(codex / "demo" / "tip.md", "shared\nCodex wrote this\n")
    _w(claude / "fresh" / "SKILL.md", SKILL.replace("demo", "fresh"))
    hist = lambda p: ["old\n"] if p.name == "ref.md" else []  # noqa: E731
    return claude, codex, backup, sc.scan(claude, codex, hist=hist)


def test_apply_writes_stale_and_missing_in_codex_form_and_backs_up(stores):
    claude, codex, backup, result = _apply_fixture(stores)
    written = sc.apply(result, claude, codex, backup)
    assert sorted(written) == ["demo/ref.md", "fresh/SKILL.md"]
    assert (codex / "demo" / "ref.md").read_text() == "new ~/.codex/skills/demo/\n"
    fresh = (codex / "fresh" / "SKILL.md").read_text()
    assert "read file" in fresh and "visibility" not in fresh
    baks = list(backup.rglob("ref.md"))
    assert len(baks) == 1 and baks[0].read_text() == "old\n"
    assert baks[0].relative_to(backup).parts[1:] == ("demo", "ref.md"), "under a timestamp folder"


def test_apply_never_writes_a_codex_edit(stores):
    claude, codex, backup, result = _apply_fixture(stores)
    sc.apply(result, claude, codex, backup)
    assert (codex / "demo" / "tip.md").read_text() == "shared\nCodex wrote this\n"


def test_take_claude_replaces_a_merged_codex_edit_with_a_backup(stores):
    claude, codex, backup, result = _apply_fixture(stores)
    written = sc.apply(result, claude, codex, backup, take_claude=frozenset({"demo"}))
    assert "demo/tip.md" in written
    assert (codex / "demo" / "tip.md").read_text() == "shared\n"
    assert [p.read_text() for p in backup.rglob("tip.md")] == ["shared\nCodex wrote this\n"]


# ── main ────────────────────────────────────────────────────────────────────

def _point(monkeypatch, claude, codex):
    monkeypatch.setattr(sc, "CLAUDE_STORE", claude)
    monkeypatch.setattr(sc, "CODEX_STORE", codex)
    monkeypatch.setattr(sc, "history", no_history)


def test_exit_code_is_1_on_drift_and_0_when_in_step(stores, monkeypatch, capsys):
    claude, codex, _ = stores
    _point(monkeypatch, claude, codex)
    assert sc.main([]) == 0
    _w(codex / "demo" / "SKILL.md", STUB + "Codex line\n")
    assert sc.main([]) == 1
    assert "codex-edited" in capsys.readouterr().out


def test_take_claude_needs_apply(tmp_path, monkeypatch):
    _point(monkeypatch, tmp_path / "none", tmp_path / "none")
    with pytest.raises(SystemExit):
        sc.main(["--take-claude", "demo"])
