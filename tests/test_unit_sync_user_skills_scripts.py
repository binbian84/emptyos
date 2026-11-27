"""Pin `sync_user_skills.script_drift` in both directions.

`sync()` copies only `*.md`, so a skill whose SKILL.md was synced while its
script was not used to read as a clean pair (vault-source-digest, 2026-10-05:
the bundled doc described a `--no-render-pages` flag only the user-store
`digest_pdf.py` had). `script_drift` reports that; it must not fire on a
line-ending difference or on a hand-made backup in the user store.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_SCRIPT = ROOT / "scripts" / "sync_user_skills.py"


def _load():
    sys.path.insert(0, str(ROOT / "scripts"))
    spec = importlib.util.spec_from_file_location("sync_user_skills_under_test", _SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


mod = _load()


def _trees(tmp_path, monkeypatch):
    user, bundled = tmp_path / "user" / "s", tmp_path / "bundled" / "s"
    user.mkdir(parents=True)
    bundled.mkdir(parents=True)
    monkeypatch.setattr(mod, "GLOBAL", tmp_path / "user")
    monkeypatch.setattr(mod, "BUNDLED", tmp_path / "bundled")
    return user, bundled


def test_reports_a_script_that_differs(tmp_path, monkeypatch):
    user, bundled = _trees(tmp_path, monkeypatch)
    (user / "tool.py").write_bytes(b"x = 2\n")
    (bundled / "tool.py").write_bytes(b"x = 1\n")
    assert mod.script_drift("s") == ["tool.py"]


def test_silent_on_a_line_ending_only_difference(tmp_path, monkeypatch):
    user, bundled = _trees(tmp_path, monkeypatch)
    (user / "tool.py").write_bytes(b"x = 1\r\ny = 2\r\n")
    (bundled / "tool.py").write_bytes(b"x = 1\ny = 2\n")
    assert mod.script_drift("s") == []


def test_markdown_is_left_to_sync(tmp_path, monkeypatch):
    user, bundled = _trees(tmp_path, monkeypatch)
    (user / "SKILL.md").write_text("new\n", encoding="utf-8")
    (bundled / "SKILL.md").write_text("old\n", encoding="utf-8")
    assert mod.script_drift("s") == []


def test_user_only_script_is_drift_but_a_backup_is_not(tmp_path, monkeypatch):
    user, _ = _trees(tmp_path, monkeypatch)
    (user / "scripts").mkdir()
    (user / "scripts" / "new.py").write_text("", encoding="utf-8")
    (user / "SKILL.md.pre-promote-2026-08-14").write_text("", encoding="utf-8")
    assert mod.script_drift("s") == ["scripts/new.py (only in user store)"]


def test_bundled_only_file_is_drift(tmp_path, monkeypatch):
    _, bundled = _trees(tmp_path, monkeypatch)
    (bundled / "data.json").write_text("{}", encoding="utf-8")
    assert mod.script_drift("s") == ["data.json (only in bundled tree)"]


def test_pycache_is_ignored(tmp_path, monkeypatch):
    user, _ = _trees(tmp_path, monkeypatch)
    (user / "__pycache__").mkdir()
    (user / "__pycache__" / "tool.cpython-313.pyc").write_bytes(b"\0")
    (user / "__pycache__" / "x.py").write_text("", encoding="utf-8")
    assert mod.script_drift("s") == []


# ── never publish what the bundled copy hides ────────────────────────────────
# The repo wraps private text in `<!-- public-exclude -->` blocks the release
# filter strips. Copying a user text over a marked bundled file must never move a
# hidden line into the public text (four skills were exposed, 2026-10-14). The
# guard is about lines, not marker counts: counts survive a moved closing marker
# and a user copy that mentions the markers in prose (hostile review).

import re  # noqa: E402

import pytest  # noqa: E402

EXCLUDE = mod.release_exclude_re()
MARKED = "<!-- public-exclude -->\nSECRET line\n<!-- /public-exclude -->\nshared\n"


def _sync(user, bundled, text_user, text_bundled, check_only=False):
    (user / "SKILL.md").write_text(text_user, encoding="utf-8")
    (bundled / "SKILL.md").write_text(text_bundled, encoding="utf-8")
    return mod.sync("s", [], [], check_only=check_only, exclude=EXCLUDE)


def test_the_pattern_is_the_release_filters_own():
    variants = ("a\n<!--public-exclude-->\nX\n<!--/public-exclude-->\nb\n"
                "<!--  public-exclude  -->Y<!-- /public-exclude -->\n")
    assert EXCLUDE.sub("", variants) == "a\nb\n"          # a block that starts a line takes its newline


def test_a_missing_release_pattern_refuses_rather_than_guarding_nothing(tmp_path, monkeypatch):
    fake = tmp_path / "release-public.py"
    fake.write_text("OTHER = 1\n", encoding="utf-8")
    monkeypatch.setattr(mod, "RELEASE_SCRIPT", fake)
    with pytest.raises(RuntimeError):
        mod.release_exclude_re()


def test_an_unmarked_user_copy_is_kept(tmp_path, monkeypatch):
    user, bundled = _trees(tmp_path, monkeypatch)
    assert _sync(user, bundled, "SECRET line\nshared\n", MARKED) == (0, 0, 1)
    assert (bundled / "SKILL.md").read_text(encoding="utf-8") == MARKED


def test_check_reports_it_too(tmp_path, monkeypatch):
    user, bundled = _trees(tmp_path, monkeypatch)
    assert _sync(user, bundled, "SECRET line\nshared\n", MARKED, check_only=True) == (0, 0, 1)


def test_a_moved_closing_marker_is_caught_although_the_count_matches(tmp_path, monkeypatch):
    bundled_text = "<!-- public-exclude -->\nA\nSECRET line\n<!-- /public-exclude -->\nshared\n"
    user_text = "<!-- public-exclude -->\nA\n<!-- /public-exclude -->\nSECRET line\nshared\n"
    user, bundled = _trees(tmp_path, monkeypatch)
    assert _sync(user, bundled, user_text, bundled_text) == (0, 0, 1)


def test_markers_mentioned_in_prose_do_not_cancel_the_guard(tmp_path, monkeypatch):
    user_text = "Wrap it in `<!-- public-exclude -->` … `<!-- /public-exclude -->`.\nSECRET line\nshared\n"
    user, bundled = _trees(tmp_path, monkeypatch)
    assert _sync(user, bundled, user_text, MARKED) == (0, 0, 1)


def test_a_variant_marker_the_release_honours_is_protected(tmp_path, monkeypatch):
    bundled_text = "<!--public-exclude-->\nSECRET line\n<!--/public-exclude-->\nshared\n"
    user, bundled = _trees(tmp_path, monkeypatch)
    assert _sync(user, bundled, "SECRET line\nshared\n", bundled_text) == (0, 0, 1)


def test_a_user_copy_that_keeps_the_text_hidden_still_syncs(tmp_path, monkeypatch):
    user, bundled = _trees(tmp_path, monkeypatch)
    assert _sync(user, bundled, MARKED + "new line\n", MARKED) == (1, 0, 0)
    assert (bundled / "SKILL.md").read_text(encoding="utf-8") == MARKED + "new line\n"


def test_a_hidden_line_already_public_elsewhere_is_not_an_exposure():
    bundled_text = "shared\n<!-- public-exclude -->\nshared\n<!-- /public-exclude -->\n"
    assert mod.exposed_lines(bundled_text, "shared\nshared\n", EXCLUDE) == []


def test_reference_markdown_drift_is_reported(tmp_path, monkeypatch):
    user, bundled = _trees(tmp_path, monkeypatch)
    for root, text in ((user, "old\n"), (bundled, MARKED)):
        (root / "references").mkdir()
        (root / "references" / "contract.md").write_text(text, encoding="utf-8")
    (user / "references" / "only-here.md").write_text("x\n", encoding="utf-8")
    assert mod.script_drift("s") == ["references/contract.md", "references/only-here.md (only in user store)"]


# ── the command line ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("argv, code", [(["--help"], 0), (["--bogus"], 2), (["-h"], 0)])
def test_help_and_unknown_flags_write_nothing(tmp_path, monkeypatch, argv, code):
    user, bundled = _trees(tmp_path, monkeypatch)
    (user / "SKILL.md").write_text("new\n", encoding="utf-8")
    (bundled / "SKILL.md").write_text("old\n", encoding="utf-8")
    with pytest.raises(SystemExit) as e:
        mod.main(argv)
    assert e.value.code == code
    assert (bundled / "SKILL.md").read_text(encoding="utf-8") == "old\n"


@pytest.fixture
def unguarded_loaders(monkeypatch):
    """main() refuses to run without its personal-pattern and substitution files; give it inert ones
    (the public snapshot prunes .eos-personal-subs, so a test must not depend on it)."""
    monkeypatch.setattr(mod, "load_personal_patterns", lambda p: [re.compile("^$x")])
    monkeypatch.setattr(mod, "load_subs", lambda p: [("<no-such-path>", "<no-such-path>")])


@pytest.mark.parametrize("argv", [["s"], ["--check"], ["s", "--check"]])
def test_a_kept_file_makes_the_run_fail(tmp_path, monkeypatch, unguarded_loaders, argv):
    user, bundled = _trees(tmp_path, monkeypatch)
    (user / "SKILL.md").write_text("SECRET line\nshared\n", encoding="utf-8")
    (bundled / "SKILL.md").write_text(MARKED, encoding="utf-8")
    monkeypatch.setattr(mod, "_shared_slugs", lambda: ["s"])
    monkeypatch.setattr(mod, "_is_gitignored", lambda d: False)
    assert mod.main(argv) == 1
    assert (bundled / "SKILL.md").read_text(encoding="utf-8") == MARKED


def test_refused_outranks_kept_and_both_are_explained(tmp_path, monkeypatch, unguarded_loaders, capsys):
    user, bundled = _trees(tmp_path, monkeypatch)
    (user / "SKILL.md").write_text("SECRET line\nshared\n", encoding="utf-8")
    (bundled / "SKILL.md").write_text(MARKED, encoding="utf-8")
    (user / "OTHER.md").write_text("leaks <no-such-path>\n", encoding="utf-8")
    (bundled / "OTHER.md").write_text("old\n", encoding="utf-8")
    monkeypatch.setattr(mod, "load_personal_patterns", lambda p: [re.compile("leaks")])
    monkeypatch.setattr(mod, "_is_gitignored", lambda d: False)
    assert mod.main(["s"]) == 2
    out = capsys.readouterr().out
    assert "Refused files were NOT written" in out and "Kept files were NOT overwritten" in out


# ── round 2 (hostile re-review): inline blocks, common lines, scrubbed references ──

def test_a_block_that_closes_mid_line_is_protected():
    bundled_text = "Bind each file by content<!-- public-exclude --> with `scripts/mv/bind_clips.py`<!-- /public-exclude -->.\n"
    user_text = "Bind each file by content with `scripts/mv/bind_clips.py`.\n"
    assert mod.exposed_lines(bundled_text, user_text, EXCLUDE) == ["with `scripts/mv/bind_clips.py`"]


def test_a_common_hidden_line_does_not_block_a_ported_copy():
    """The user ported the block and added a public code fence: ``` is hidden in the bundled
    copy and public in the user copy, but a fence is not a secret."""
    block = "<!-- public-exclude -->\n```\npython scripts/private_tool.py\n```\n<!-- /public-exclude -->\n"
    bundled_text = "Intro\n" + block
    user_text = "Intro\n" + block + "Example:\n```\nls\n```\n"
    assert mod.exposed_lines(bundled_text, user_text, EXCLUDE) == []


def test_every_real_hidden_block_is_detected_when_its_markers_are_lost():
    """Regression net over the real bundled tree: drop one block's markers at a time
    (what a sync from an unmarked user copy does) and the guard must see it — unless
    the block holds no piece long enough to be a secret."""
    missed, checked = [], 0
    for f in sorted((ROOT / "skills").rglob("*.md")):
        text = f.read_text(encoding="utf-8")
        for m in EXCLUDE.finditer(text):
            if not mod._fragments(m.group(0)):
                continue
            checked += 1
            user = text[:m.start()] + mod._MARKER.sub("", m.group(0)) + text[m.end():]
            if not mod.exposed_lines(text, user, EXCLUDE):
                missed.append(f"{f.relative_to(ROOT)} @{m.start()}")
    assert checked >= 20, f"only {checked} marked blocks found — is the tree or the pattern wrong?"
    assert missed == []


def test_a_reference_that_differs_only_by_a_scrubbed_path_is_not_drift(tmp_path, monkeypatch):
    user, bundled = _trees(tmp_path, monkeypatch)
    (user / "references").mkdir()
    (bundled / "references").mkdir()
    (user / "references" / "a.md").write_text("open D:/Personal/Vault/x.md\n", encoding="utf-8")
    (bundled / "references" / "a.md").write_text("open {vault}/x.md\n", encoding="utf-8")
    subs = [("D:/Personal/Vault", "{vault}")]
    monkeypatch.setattr(mod, "scrub", lambda text, s: text.replace(s[0][0], s[0][1]))
    assert mod.script_drift("s", subs) == []
    (user / "references" / "a.md").write_text("open D:/Personal/Vault/y.md\n", encoding="utf-8")
    assert mod.script_drift("s", subs) == ["references/a.md"]


def test_a_reshaped_release_pattern_refuses_with_exit_2(tmp_path, monkeypatch, unguarded_loaders):
    fake = tmp_path / "release-public.py"
    fake.write_text("import re\n_PUBLIC_EXCLUDE_RE = re.compile(PATTERN)\n", encoding="utf-8")
    monkeypatch.setattr(mod, "RELEASE_SCRIPT", fake)
    _trees(tmp_path, monkeypatch)
    assert mod.main(["s"]) == 2


# ── round 3 (final review): rewrapped copies, markup-only fragments ──

def _rewrap(text: str) -> str:
    import textwrap
    return "\n\n".join(textwrap.fill(p, 72, break_on_hyphens=False, break_long_words=False)
                       for p in text.split("\n\n"))


def test_every_real_hidden_block_is_detected_in_a_rewrapped_copy():
    """The user copy breaks the same sentences at other points (adding inline markers made
    the repo author rewrap; the user copy kept its old breaks)."""
    missed, checked = [], 0
    for f in sorted((ROOT / "skills").rglob("*.md")):
        text = f.read_text(encoding="utf-8")
        for m in EXCLUDE.finditer(text):
            if not mod._fragments(m.group(0)):
                continue
            checked += 1
            user = _rewrap(text[:m.start()] + mod._MARKER.sub("", m.group(0)) + text[m.end():])
            if not mod.exposed_lines(text, user, EXCLUDE):
                missed.append(f"{f.relative_to(ROOT)} @{m.start()}")
    assert checked >= 20, f"only {checked} marked blocks found — is the tree or the pattern wrong?"
    assert missed == []


def test_a_wrapped_hidden_sentence_is_caught_at_other_line_breaks():
    bundled_text = "Check each clip with<!-- public-exclude -->\n`scripts/mv/clip_qc.py motion` / `luma`<!-- /public-exclude -->.\n"
    user_text = "Check each clip with `scripts/mv/clip_qc.py\nmotion` / `luma`.\n"
    assert mod.exposed_lines(bundled_text, user_text, EXCLUDE) == ["`scripts/mv/clip_qc.py motion` / `luma`"]


@pytest.mark.parametrize("markup", ["```python", "```markdown", "</details>", "<details open>"])
def test_a_markup_only_hidden_line_does_not_block_a_ported_copy(markup):
    block = f"<!-- public-exclude -->\n{markup}\npython scripts/private_tool.py\n<!-- /public-exclude -->\n"
    bundled_text = "Intro\n" + block
    user_text = "Intro\n" + block + f"Example:\n{markup}\nprint(1)\n"
    assert mod.exposed_lines(bundled_text, user_text, EXCLUDE) == []
