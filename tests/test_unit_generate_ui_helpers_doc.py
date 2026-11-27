"""Pin generate_ui_helpers_doc in both directions.

The catalog is only worth having if it lists what the bundle really defines and
describes each helper with what its comment really says. Two failure shapes
matter: a parse that silently finds less (a catalog that looks complete and is
not), and a description pulled from the wrong text (a usage dump or a section
banner presented as what the helper does). Fixtures are written in the shapes
the real bundle uses, because a fixture not shaped like the real input tests a
parser you do not ship (`.claude/rules/audits-casebook.md`).
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_SPEC = importlib.util.spec_from_file_location(
    "generate_ui_helpers_doc", ROOT / "scripts" / "generate_ui_helpers_doc.py"
)
assert _SPEC and _SPEC.loader
gen = importlib.util.module_from_spec(_SPEC)
sys.modules["generate_ui_helpers_doc"] = gen
_SPEC.loader.exec_module(gen)


def _bundle(tmp_path: Path, monkeypatch, components: str, others: dict | None = None) -> None:
    static = tmp_path / "static"
    static.mkdir()
    (static / "eos-components.js").write_text(components, encoding="utf-8")
    for name, body in (others or {}).items():
        (static / name).write_text(body, encoding="utf-8")
    monkeypatch.setattr(gen, "STATIC", static)
    monkeypatch.setattr(gen, "BUNDLE", static / "eos-components.js")


def _filler(n: int = 60) -> str:
    """Enough members to clear the parse floor, each documented."""
    return "".join(f"    // Helper number {i}.\n    h{i}: function() {{}},\n" for i in range(n))


def _rows(**kw):
    return {name: (args, desc, src) for name, args, desc, src in gen.helpers()}


# --- the real bundle -------------------------------------------------------

def test_real_bundle_lists_the_core_helpers():
    rows = {r[0]: r for r in gen.helpers()}
    assert len(rows) >= 100, f"only {len(rows)} helpers — the parse lost most of the bundle"
    for name in ("toast", "entityCard", "settingsPanel", "hashRoute", "errorState"):
        assert name in rows, f"{name} missing from the catalog"
    # Attached with `EOS_UI.x = function` after the literal closes.
    assert "kanbanLayout" in rows and "store" in rows
    # Attached from a feature bundle, which a page must load itself.
    assert rows["parallelText"][3] == "eos-parallel.js"
    assert not any(n.startswith("_") for n in rows), "private helpers leaked into the catalog"


def test_the_committed_catalog_is_current():
    assert gen.main(["--check"]) == 0, "run python scripts/generate_ui_helpers_doc.py"


# --- parsing shapes --------------------------------------------------------

def test_both_definition_forms_and_a_feature_bundle_are_read(tmp_path, monkeypatch):
    comp = (
        "var EOS_UI = {\n" + _filler()
        + "    // Show a thing.\n    member: function(a, b) {},\n"
        + "    _private: function() {},\n"
        + "        nested: function() {},\n"   # a nested object's member, not a helper
        + "};\n"
        + "// Attach late.\nEOS_UI.assigned = function(opts) {};\n"
    )
    _bundle(tmp_path, monkeypatch, comp, {"eos-extra.js": "// From elsewhere.\nEOS_UI.extra = function() {};\n"})
    rows = _rows()
    assert rows["member"] == ("(a, b)", "Show a thing.", "eos-components.js")
    assert rows["assigned"][1] == "Attach late."
    assert rows["extra"] == ("()", "From elsewhere.", "eos-extra.js")
    assert "_private" not in rows and "nested" not in rows


def test_an_async_helper_is_listed_and_marked(tmp_path, monkeypatch):
    """pinButton, quickrefAvailable and libraryPicker are async; a pattern that
    forgets `async` drops them from the catalog without a word."""
    comp = ("var EOS_UI = {\n" + _filler()
            + "    // Pin it.\n    pin: async function(opts) {},\n};\n"
            + "// Later.\nEOS_UI.late = async function() {};\n")
    _bundle(tmp_path, monkeypatch, comp)
    rows = _rows()
    assert rows["pin"][:2] == ("async (opts)", "Pin it.")
    assert rows["late"][0] == "async ()"


def test_members_are_read_only_inside_the_eos_ui_literal(tmp_path, monkeypatch):
    """A 4-space `name: function` in some other object after the literal closes
    is not an EOS_UI helper."""
    comp = ("var EOS_UI = {\n" + _filler() + "};\n"
            + "var OTHER = {\n    // Not ours.\n    stranger: function() {},\n};\n")
    _bundle(tmp_path, monkeypatch, comp)
    assert "stranger" not in _rows()


def test_a_neighbours_comment_does_not_become_the_description(tmp_path, monkeypatch):
    """The typesetMath case: another helper's comment ran straight into this
    one's echo line, and the catalog described the wrong helper."""
    comp = ("var EOS_UI = {\n" + _filler()
            + "    // --- Note body render ---\n"
            + "    // Prose chunks render via renderMarkdown.\n"
            + "    // EOS_UI.math(root) — upgrade carriers into real math.\n"
            + "    //   More detail.\n"
            + "    math: function(root) {},\n};\n")
    _bundle(tmp_path, monkeypatch, comp)
    assert _rows()["math"][1] == "Upgrade carriers into real math."


def test_a_later_definition_wins(tmp_path, monkeypatch):
    comp = "var EOS_UI = {\n" + _filler() + "    // Old.\n    x: function() {},\n};\n// New.\nEOS_UI.x = function(y) {};\n"
    _bundle(tmp_path, monkeypatch, comp)
    assert _rows()["x"][:2] == ("(y)", "New.")


def test_a_parse_that_finds_almost_nothing_fails_loud(tmp_path, monkeypatch):
    _bundle(tmp_path, monkeypatch, "var EOS_UI = {\n    a: function() {},\n};\n")
    with pytest.raises(SystemExit):
        gen.helpers()


def test_a_block_comment_without_leading_stars_is_read(tmp_path, monkeypatch):
    comp = "var EOS_UI = {\n" + _filler() + "};\n/* EOS_UI.store(initial, render) — keep state.\n   More prose.\n*/\nEOS_UI.store = function(initial, render) {};\n"
    _bundle(tmp_path, monkeypatch, comp)
    assert _rows()["store"][1] == "Keep state."


# --- description extraction ------------------------------------------------

@pytest.mark.parametrize(
    "comment, want",
    [
        # signature echo dropped, first sentence kept
        ("toast(msg, ok?) — show a message. opts.action = {label}", "Show a message."),
        ("EOS_UI.refLinks(refs) -> escaped HTML for a list.", "Escaped HTML for a list."),
        # closed and open-only section banners dropped
        ("--- Stat Cards --- Render a row of stat cards.", "Render a row of stat cards."),
        ("── aiFormFill — chat filler ───── Fill a form by chatting.", "Fill a form by chatting."),
        ("--- Provenance chip — required on AI content.", "Provenance chip — required on AI content."),
        # a banner title holding a hyphen
        ("--- Agent tool-permission UX ------- Show a permission modal.", "Show a permission modal."),
        # code after a colon is cut
        ("Makes the convention easy (x §1): function row(it) { return 1; }", "Makes the convention easy (x §1)"),
        # a pipe would break the markdown table
        ("Pick a | b.", "Pick a \\| b."),
        # a tag would render as HTML, and a cut-off one swallows the table
        ("Wrap it in <mark class=x> for a moment.", "Wrap it in &lt;mark class=x&gt; for a moment."),
        # "e.g." does not end the sentence
        ("Writes text (e.g. a stat box) when mounted. More.", "Writes text (e.g. a stat box) when mounted."),
        # a colon that introduces prose is not a code sample
        ("Modal with two tabs: Vault (search) / Upload.", "Modal with two tabs: Vault (search) / Upload."),
    ],
)
def test_summary_keeps_the_prose(comment, want):
    assert gen._summary("toast" if "toast" in comment else "refLinks" if "refLinks" in comment else "x", comment) == want


@pytest.mark.parametrize(
    "comment",
    [
        "Usage: EOS_UI.compareTable({container: '#d'})",
        "opts: {mode?, phases?}",
        "type = 'text' | 'select'",
        "{title, body}",
        "toast(msg, ok?)",            # an echo with nothing after it
        "",
    ],
)
def test_code_or_nothing_reads_as_undocumented(comment):
    """A wrong one-liner misleads; an honest gap is a worklist."""
    assert gen._summary("toast", comment) == ""


def test_undocumented_helpers_are_listed(tmp_path, monkeypatch):
    comp = "var EOS_UI = {\n" + _filler() + "    bare: function() {},\n};\n"
    _bundle(tmp_path, monkeypatch, comp)
    text = gen.render(gen.helpers())
    assert "## Undocumented (1)" in text and "`bare`" in text.split("## Undocumented")[1]
