"""Every bundled skill says whether it ships publicly (Kevin, 2026-10-14).

`visibility: public | private` in a skill's SKILL.md frontmatter, or on one
reference file inside a public skill. Three readers act on it, and each is
pinned here at its call site, not only through the shared helper:

- ``release-public.py`` drops what is private and refuses a skill that says
  nothing (``drop_private_skills``, called before the docs filter);
- ``check_skills.py`` gates the same reading at preflight, plus "no public
  release tier lists a private skill";
- ``sync_user_skills.py`` keeps a bundled file whose visibility the user copy
  would change.
"""

from __future__ import annotations

import ast
import importlib.util
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from emptyos.sdk.release_filter import public_exclude_re, skill_visibility, visibility_of  # noqa: E402

EXCLUDE = public_exclude_re(ROOT / "scripts" / "release-public.py")
# Spelled in two parts: the release drops a test that quotes a path it removed
# (release_filter._TREE_PATH_RE), and this one only expects the name.
CLAUDE_RETIRED = ".claude/skills" + "/_retired"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


release = _load("release_public_under_test", ROOT / "scripts" / "release-public.py")
check = _load("check_skills_under_test", ROOT / "scripts" / "check_skills.py")
sync = _load("sync_user_skills_under_test", ROOT / "scripts" / "sync_user_skills.py")


def _skill(root: Path, slug: str, vis: str | None, body: str = "Body.\n", files: dict | None = None) -> Path:
    d = root / slug
    d.mkdir(parents=True)
    line = f"visibility: {vis}\n" if vis is not None else ""
    (d / "SKILL.md").write_text(f"---\nname: {slug}\n{line}description: x\n---\n\n{body}", encoding="utf-8")
    for rel, text in (files or {}).items():
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        (d / rel).write_text(text, encoding="utf-8")
    return d


# ── the reader ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("text,expected", [
    ("# no frontmatter\nvisibility: private\n", None),           # a body line is not the field
    ("---\nname: a\n---\n", None),
    ("---\nname: a\nvisibility: private\n---\n", "private"),
    ("---\r\nname: a\r\nvisibility: public\r\n---\r\n", "public"),
    ("---\nvisibility: \"private\"\n---\n", "private"),
    ("---\nvisibility:\n---\n", ""),
])
def test_visibility_is_read_from_the_frontmatter_only(text, expected):
    assert visibility_of(text) == expected


def test_each_skill_must_say_and_only_public_or_private_counts(tmp_path):
    _skill(tmp_path, "says-public", "public")
    _skill(tmp_path, "says-nothing", None)
    _skill(tmp_path, "says-maybe", "internal")
    (tmp_path / "no-skill-md").mkdir()
    r = skill_visibility(tmp_path)
    assert r.private_skills == [] and len(r.problems) == 3
    assert any("says-nothing" in p and "no `visibility:`" in p for p in r.problems)
    assert any("says-maybe" in p and "'internal'" in p for p in r.problems)
    assert any("no-skill-md" in p for p in r.problems)


def test_private_skills_and_private_files_are_listed(tmp_path):
    _skill(tmp_path, "pub", "public", files={
        "references/secret.md": "---\nvisibility: private\n---\nmethod\n",
        "references/open.md": "plain\n",
        "references/odd.md": "---\nvisibility: hidden\n---\n"})
    _skill(tmp_path, "priv", "private", files={"references/x.md": "---\nvisibility: private\n---\n"})
    r = skill_visibility(tmp_path)
    assert r.private_skills == ["skills/priv"]
    assert r.private_files == ["skills/pub/references/secret.md"]     # inside a private skill: the dir goes whole
    assert r.problems == ["skills/pub/references/odd.md: visibility 'hidden' is not public or private"]


def test_a_public_link_to_a_private_file_is_a_problem_unless_it_is_hidden(tmp_path):
    secret = {"references/secret.md": "---\nvisibility: private\n---\n"}
    _skill(tmp_path, "pub", "public", body="Read [this](references/secret.md).\n", files=secret)
    r = skill_visibility(tmp_path, exclude=EXCLUDE)
    assert r.problems and "references/secret.md" in r.problems[0]

    shutil.rmtree(tmp_path / "pub")
    _skill(tmp_path, "pub", "public", files=secret,
           body="<!-- public-exclude -->\nRead [this](references/secret.md).\n<!-- /public-exclude -->\n")
    assert skill_visibility(tmp_path, exclude=EXCLUDE).problems == []


def test_a_path_into_a_private_skill_is_a_problem_but_its_bare_name_is_not(tmp_path):
    _skill(tmp_path, "priv", "private")
    _skill(tmp_path, "pub", "public", body="NOT for this (use priv).\n")
    assert skill_visibility(tmp_path, exclude=EXCLUDE).problems == []
    (tmp_path / "pub" / "SKILL.md").write_text(
        "---\nname: pub\nvisibility: public\n---\nSee ../priv/SKILL.md.\n", encoding="utf-8")
    assert "priv/" in skill_visibility(tmp_path, exclude=EXCLUDE).problems[0]


def test_the_real_tree_is_marked_and_clean():
    hard, checked = check.bundled_visibility(ROOT)
    assert checked >= 20, f"only {checked} bundled skills read — is the tree or the git listing wrong?"
    assert hard == []


# ── release-public: the drop, and that the release calls it ──────────────────

def test_the_release_drops_private_skills_and_files(tmp_path, monkeypatch):
    monkeypatch.setattr(release, "step", lambda label: None)
    root = tmp_path / "skills"
    _skill(root, "pub", "public", files={"references/secret.md": "---\nvisibility: private\n---\n",
                                         "references/open.md": "plain\n"})
    _skill(root, "priv", "private")
    release.drop_private_skills(tmp_path)
    assert not (root / "priv").exists() and not (root / "pub" / "references" / "secret.md").exists()
    assert (root / "pub" / "SKILL.md").is_file() and (root / "pub" / "references" / "open.md").is_file()


def test_the_release_refuses_an_unmarked_skill_and_drops_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(release, "step", lambda label: None)
    root = tmp_path / "skills"
    _skill(root, "priv", "private")
    _skill(root, "silent", None)
    with pytest.raises(SystemExit):
        release.drop_private_skills(tmp_path)
    assert (root / "priv").is_dir()


def test_the_release_main_drops_private_skills_before_filtering_docs_even_under_all():
    """Deleting the call leaves the helper's own tests green; this reads the call site.
    It must not sit under `if not args.all`: --all skips the tier filter, not privacy."""
    tree = ast.parse((ROOT / "scripts" / "release-public.py").read_text(encoding="utf-8"))
    main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
    parent = {c: n for n in ast.walk(main) for c in ast.iter_child_nodes(n)}

    def call(name):
        hits = [n for n in ast.walk(main) if isinstance(n, ast.Call) and getattr(n.func, "id", None) == name]
        assert len(hits) == 1, f"{name} called {len(hits)} times in main()"
        return hits[0]

    drop, docs = call("drop_private_skills"), call("filter_docs")
    assert drop.lineno < docs.lineno
    node = drop
    while node in parent:
        node = parent[node]
        if isinstance(node, ast.If):
            assert "args.all" not in ast.unparse(node.test), "private skills would ship under --all"


def test_no_skill_is_held_by_the_old_hand_list():
    """Visibility is the one place a skill is made private; a second list would drift from it."""
    assert not [p for p in release.PUBLIC_DOC_DROP if p.startswith("skills/")]


# ── check_skills: the tier cross-check, and that main reports it ────────────

def _repo(tmp_path: Path, tier_skills: list[str]) -> Path:
    (tmp_path / "scripts").mkdir(parents=True)
    shutil.copy(ROOT / "scripts" / "release-public.py", tmp_path / "scripts" / "release-public.py")
    listed = ", ".join(f'"{s}"' for s in tier_skills)
    (tmp_path / "release.toml").write_text(
        f'[tiers.core]\nskills = []\n[tiers.standard]\nextends = "core"\nskills = [{listed}]\n'
        '[tiers.englishos]\nskills = []\n', encoding="utf-8")
    _skill(tmp_path / "skills", "pub", "public")
    _skill(tmp_path / "skills", "priv", "private")
    return tmp_path


def test_a_public_tier_listing_a_private_skill_is_a_hard_error(tmp_path):
    assert check.bundled_visibility(_repo(tmp_path / "ok", ["pub"])) == ([], 2)
    hard, _ = check.bundled_visibility(_repo(tmp_path / "bad", ["pub", "priv"]))
    assert len(hard) == 1 and "skills/priv" in hard[0] and "standard" in hard[0]


def test_check_skills_main_fails_on_a_bundled_visibility_error(monkeypatch, capsys):
    monkeypatch.setattr(check, "bundled_visibility", lambda root=None: (["skills/x/SKILL.md: no `visibility:`"], 1))
    monkeypatch.setattr(sys, "argv", ["check_skills.py"])
    assert check.main() == 1
    assert "[visibility] skills/x/SKILL.md" in capsys.readouterr().out


def test_only_git_tracked_skills_are_checked():
    """A gitignored skill dir (a local-only skill) never reaches a release, so it is not read."""
    tracked = set(check.tracked_bundled_slugs(ROOT))
    dirs = [p.name for p in (ROOT / "skills").iterdir() if p.is_dir() and not p.name.startswith((".", "_"))]
    ignored = {d for d in dirs if subprocess.run(["git", "check-ignore", "-q", f"skills/{d}"], cwd=ROOT).returncode == 0}
    assert tracked and ignored <= set(dirs)
    assert not ignored & tracked
    assert tracked <= set(dirs) - ignored        # a new, not-yet-added skill may sit in neither


# ── sync: a copy never changes a file's visibility ──────────────────────────

def test_sync_keeps_a_file_whose_visibility_the_user_copy_would_change(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sync, "GLOBAL", tmp_path / "user")
    monkeypatch.setattr(sync, "BUNDLED", tmp_path / "bundled")
    _skill(tmp_path / "user", "s", "public", body="New text.\n")
    _skill(tmp_path / "bundled", "s", "private", body="Old text.\n")
    changed, refused, kept = sync.sync("s", [re.compile("^$x")], [], check_only=False, exclude=EXCLUDE)
    assert (changed, refused, kept) == (0, 0, 1)
    assert "visibility" in capsys.readouterr().out
    assert "Old text." in (tmp_path / "bundled" / "s" / "SKILL.md").read_text(encoding="utf-8")

    (tmp_path / "user" / "s" / "SKILL.md").write_text(
        "---\nname: s\nvisibility: private\ndescription: x\n---\n\nNew text.\n", encoding="utf-8")
    assert sync.sync("s", [re.compile("^$x")], [], check_only=False, exclude=EXCLUDE) == (1, 0, 0)


# ── round 2 (hostile review): marks the reader could not see, link forms, odd dirs ──

def test_a_bom_does_not_hide_the_mark():
    assert visibility_of("\ufeff---\nname: a\nvisibility: private\n---\n") == "private"


@pytest.mark.parametrize("ref", [
    "\n---\nvisibility: private\n---\nbody\n",            # a blank line before the frontmatter
    "--- \nvisibility: private\n---\nbody\n",             # a trailing space on the fence
    "# Title\nvisibility: private\n\nbody\n",            # no frontmatter at all
    "---\nvisibility: public\nvisibility: private\n---\n",  # two answers: YAML takes the last
    "# Title\n" + "line\n" * 20 + "visibility: private\n",    # a mark far below the top
])
def test_a_reference_whose_mark_cannot_be_read_is_a_problem_not_public(tmp_path, ref):
    _skill(tmp_path, "pub", "public", files={"references/x.md": ref})
    r = skill_visibility(tmp_path)
    assert r.private_files == [] and len(r.problems) == 1 and "references/x.md" in r.problems[0]


def test_a_skill_md_with_two_marks_is_a_problem(tmp_path):
    d = tmp_path / "s"
    d.mkdir()
    (d / "SKILL.md").write_text("---\nname: s\nvisibility: public\nvisibility: private\n---\n", encoding="utf-8")
    r = skill_visibility(tmp_path)
    assert r.private_skills == [] and "more than one" in r.problems[0]


@pytest.mark.parametrize("link", [
    "[x](references\\secret.md)",            # a Windows backslash
    "[x](references/sec%72et.md)",          # %-escaped
])
def test_link_forms_are_normalised(tmp_path, link):
    _skill(tmp_path, "pub", "public", body=f"Read {link}.\n",
           files={"references/secret.md": "---\nvisibility: private\n---\n"})
    assert skill_visibility(tmp_path, exclude=EXCLUDE).problems


def test_a_link_from_the_same_folder_needs_only_the_file_name(tmp_path):
    _skill(tmp_path, "pub", "public", files={"references/secret.md": "---\nvisibility: private\n---\n",
                                             "references/open.md": "See [it](secret.md).\n"})
    problems = skill_visibility(tmp_path, exclude=EXCLUDE).problems
    assert len(problems) == 1 and problems[0].startswith("skills/pub/references/open.md")


def test_a_script_in_a_public_skill_is_read_for_links(tmp_path):
    _skill(tmp_path, "pub", "public", files={"references/secret.md": "---\nvisibility: private\n---\n",
                                             "tool.py": "DOC = 'references/secret.md'\n"})
    problems = skill_visibility(tmp_path, exclude=EXCLUDE).problems
    assert len(problems) == 1 and "tool.py" in problems[0]


def test_an_upper_case_md_is_read_like_any_markdown(tmp_path):
    _skill(tmp_path, "pub", "public", files={"references/UPPER.MD": "---\nvisibility: private\n---\nSECRET\n"})
    assert skill_visibility(tmp_path).private_files == ["skills/pub/references/UPPER.MD"]


# ── round 3 (2026-10-15): the internal skill trees ──────────────────────────

def test_the_release_drops_private_skills_in_every_tree(tmp_path, monkeypatch):
    monkeypatch.setattr(release, "step", lambda label: None)
    for tree in (".claude/skills", ".agents/skills", ".agent-bus/skills"):
        _skill(tmp_path / tree, "eos-pub", "public")
        _skill(tmp_path / tree, "eos-priv", "private")
    (tmp_path / ".claude/skills/_retired/old-skill").mkdir(parents=True)
    _skill(tmp_path / "skills", "pub", "public")
    release.drop_private_skills(tmp_path)
    for tree in (".claude/skills", ".agents/skills", ".agent-bus/skills"):
        assert not (tmp_path / tree / "eos-priv").exists() and (tmp_path / tree / "eos-pub").is_dir()
    assert not (tmp_path / CLAUDE_RETIRED).exists()


def test_an_unmarked_internal_skill_stops_the_release_before_anything_is_dropped(tmp_path, monkeypatch):
    monkeypatch.setattr(release, "step", lambda label: None)
    _skill(tmp_path / "skills", "priv", "private")
    _skill(tmp_path / ".agents/skills", "eos-silent", None)
    with pytest.raises(SystemExit):
        release.drop_private_skills(tmp_path)
    assert (tmp_path / "skills" / "priv").is_dir()


def test_a_retired_container_is_private_and_its_name_in_prose_is_not_a_link(tmp_path):
    (tmp_path / "_retired" / "old").mkdir(parents=True)
    _skill(tmp_path, "pub", "public", body="Skip apps/_retired/ and plugins/_retired/x.\n")
    r = skill_visibility(tmp_path, exclude=EXCLUDE, prefix=".claude/skills")
    assert r.private_skills == [CLAUDE_RETIRED] and r.problems == []
    (tmp_path / "pub" / "SKILL.md").write_text(
        "---\nname: pub\nvisibility: public\n---\nSee .claude/skills/_retired/old/SKILL.md.\n", encoding="utf-8")
    assert skill_visibility(tmp_path, exclude=EXCLUDE, prefix=".claude/skills").problems


def test_the_gate_reads_the_internal_trees_and_their_tier_entries(tmp_path):
    repo = _repo(tmp_path, ["pub", "eos-priv"])
    _skill(repo / ".agents/skills", "eos-priv", "private")
    _skill(repo / ".agents/skills", "eos-silent", None)
    hard, checked = check.bundled_visibility(repo)
    assert checked == 4
    assert any(".agents/skills/eos-silent" in h for h in hard)
    assert any(".agents/skills/eos-priv" in h and "standard" in h for h in hard)


def test_mirrors_that_disagree_are_a_problem(tmp_path):
    """Each tree read alone would ship the copy that says public."""
    from emptyos.sdk.release_filter import skill_trees_visibility

    _skill(tmp_path / ".claude/skills", "eos-x", "private")
    _skill(tmp_path / ".agents/skills", "eos-x", "public")
    r = skill_trees_visibility(tmp_path, exclude=EXCLUDE)
    assert any(p.startswith(".agents/skills/eos-x") and "another tree" in p for p in r.problems)


def test_a_link_into_a_skill_private_in_another_tree_is_dead(tmp_path):
    from emptyos.sdk.release_filter import skill_trees_visibility

    _skill(tmp_path / ".claude/skills", "eos-shot", "private")
    _skill(tmp_path / "skills", "pub", "public", body="Run .claude/skills/eos-shot/shoot.py.\n")
    r = skill_trees_visibility(tmp_path, exclude=EXCLUDE)
    assert any(p.startswith("skills/pub/SKILL.md") for p in r.problems)


def test_a_private_file_must_be_marked_in_every_mirror(tmp_path):
    """Read alone, the unmarked mirror ships the file's content."""
    from emptyos.sdk.release_filter import skill_trees_visibility

    secret = {"references/secret.md": "---\nvisibility: private\n---\nSECRET\n"}
    _skill(tmp_path / ".claude/skills", "eos-x", "public", files=secret)
    _skill(tmp_path / ".agents/skills", "eos-x", "public", files={"references/secret.md": "SECRET\n"})
    r = skill_trees_visibility(tmp_path, exclude=EXCLUDE)
    assert any(p.startswith(".agents/skills/eos-x/references/secret.md") and "another tree" in p
               for p in r.problems)


def test_a_link_to_a_file_private_in_another_tree_is_dead(tmp_path):
    from emptyos.sdk.release_filter import skill_trees_visibility

    _skill(tmp_path / ".claude/skills", "eos-x", "public",
           files={"references/secret.md": "---\nvisibility: private\n---\n"})
    _skill(tmp_path / "skills", "pub", "public", body="Read .claude/skills/eos-x/references/secret.md.\n")
    r = skill_trees_visibility(tmp_path, exclude=EXCLUDE)
    assert any(p.startswith("skills/pub/SKILL.md") for p in r.problems)


def test_the_retired_skills_tree_is_dropped_whole(tmp_path, monkeypatch):
    monkeypatch.setattr(release, "step", lambda label: None)
    (tmp_path / ".agents/skills-retired/old").mkdir(parents=True)
    (tmp_path / ".agents/skills-retired/old/SKILL.md").write_text("# no frontmatter\n", encoding="utf-8")
    _skill(tmp_path / ".agents/skills", "eos-pub", "public")
    release.drop_private_skills(tmp_path)
    assert not (tmp_path / ".agents/skills-retired").exists() and (tmp_path / ".agents/skills/eos-pub").is_dir()


# ── security review (2026-10-16): parser differential, a skipped dir ─────────

@pytest.mark.parametrize("ref", [
    '---\n"visibility": private\n---\nSECRET\n',          # quoted key: YAML reads it, the strict reader does not
    "---\n'visibility': private\n---\nSECRET\n",
    "---\n{visibility: private}\n---\nSECRET\n",          # flow mapping
    "---\nname: a\nVisibility: private\n---\nSECRET\n",   # a key YAML keeps under another case
])
def test_a_mark_only_a_yaml_reader_sees_is_a_problem_not_public(tmp_path, ref):
    _skill(tmp_path, "pub", "public", files={"references/x.md": ref})
    r = skill_visibility(tmp_path)
    assert r.private_files == [] and any("references/x.md" in p for p in r.problems)


def test_a_dot_dir_skill_is_read_not_skipped(tmp_path):
    _skill(tmp_path, ".hidden", None)
    assert any(".hidden" in p for p in skill_visibility(tmp_path).problems)


def test_an_underscore_dir_is_read_too(tmp_path):
    """The release reads with no slug list; a `_drafts/` skill must not ship unread."""
    _skill(tmp_path, "_drafts", None)
    assert any("_drafts" in p for p in skill_visibility(tmp_path).problems)
