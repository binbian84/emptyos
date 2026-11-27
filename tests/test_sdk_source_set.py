"""emptyos.sdk.source_set — specs, resolution, passages, citation checks.

Daemon-free. Resolution runs against a small in-memory stand-in for
``VaultIndex`` (same ``find`` tag semantics: exact or ``tag/`` prefix; ``find()``
lists every note). A ``path:`` spec resolves only to a note this index holds,
so a file that exists on disk but is not indexed must be refused.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from emptyos.sdk.source_set import (
    MAX_SOURCES,
    Passage,
    Source,
    SourceSpec,
    estimate_tokens,
    format_passages,
    parse_spec,
    parse_specs,
    rank_passages,
    resolve_specs,
    validate_citations,
)


class FakeIndex:
    def __init__(self, root: Path, notes: dict[str, dict]):
        self.root = root
        self.notes = notes  # path -> {"tags": [...], "properties": {...}}
        for path in notes:
            f = root / path
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text("x", encoding="utf-8")

    def _row(self, path):
        n = self.notes[path]
        return {"path": path, "name": Path(path).stem, "tags": list(n.get("tags", [])),
                "properties": dict(n.get("properties", {}))}

    def find(self, tags=None, folder=None, **props):
        out = []
        for path in sorted(self.notes):
            ts = self.notes[path].get("tags", [])
            if tags and not all(any(t == q or t.startswith(q + "/") for t in ts) for q in tags):
                continue
            out.append(self._row(path))
        return out

    def get_tags(self, path):
        return list(self.notes.get(path, {}).get("tags", []))

    def get_properties(self, path):
        return dict(self.notes.get(path, {}).get("properties", {}))


def resolve(specs, index, **kw):
    return asyncio.run(resolve_specs(specs, index=index, **kw))


# ── Specs ───────────────────────────────────────────────────────────


class TestSpecs:
    @pytest.mark.parametrize("line", [
        "path:10_Projects/a/a.md",
        "tag:kb/cable",
        "folder:30_Resources/Books",
        "project:acme",
        "path:10_Projects/a/old.md | off",
    ])
    def test_round_trip(self, line):
        assert parse_spec(line).line == line

    def test_spellings_fold_to_one_canonical_path(self):
        assert parse_spec("path:10_Projects//a/./a.md").target == "10_Projects/a/a.md"

    def test_level_and_kind_ignore_case(self):
        assert parse_spec("TAG:kb | OFF") == SourceSpec("tag", "kb", "off")

    def test_level_defaults_to_full_and_is_omitted_from_the_line(self):
        spec = parse_spec("tag:kb")
        assert spec.level == "full" and spec.line == "tag:kb"

    def test_normalises_backslashes_and_hash(self):
        assert parse_spec("path:10_Projects\\a\\a.md").target == "10_Projects/a/a.md"
        assert parse_spec("tag:#kb/cable").target == "kb/cable"

    @pytest.mark.parametrize("line, needle", [
        ("nope", "not a source spec"),
        ("url:https://x", "unknown source kind"),
        ("tag:kb | summary", "unknown level"),  # T6, refused until it exists
        ("path:../outside.md", "vault-relative"),
        ("folder:a/../../b", "vault-relative"),
        ("path:10_Projects/a/a.txt", ".md"),
        ("path:/etc/x.md", "vault-relative"),
        ("path:C:/Windows/x.md", "vault-relative"),
        ("path:D:x.md", "vault-relative"),
        ("folder:C:/Users", "vault-relative"),
    ])
    def test_refuses_with_a_reason(self, line, needle):
        with pytest.raises(ValueError, match=needle):
            parse_spec(line)

    def test_parse_specs_reports_bad_lines_and_keeps_the_rest(self):
        specs, errors = parse_specs(["tag:kb", "", "garbage", "tag:kb", "project:x"])
        assert [s.line for s in specs] == ["tag:kb", "project:x"]
        assert len(errors) == 1 and "garbage" in errors[0]


# ── Resolution ──────────────────────────────────────────────────────


@pytest.fixture
def index(tmp_path):
    return FakeIndex(tmp_path, {
        "30_Resources/Books/one.md": {"tags": ["book"], "properties": {"title": "One"}},
        "30_Resources/Books/two.md": {"tags": ["book"]},
        "30_Resources/Bookshelf/x.md": {"tags": ["shelf"]},
        "kb/cable.md": {"tags": ["kb/cable"]},
        "kb/earth.md": {"tags": ["kb/earthing"]},
        "10_Projects/acme/docs/sources/spec.md": {"tags": ["kb-source/clause"]},
    })


class TestResolve:
    def test_path_spec_needs_an_existing_note(self, index):
        res = resolve([SourceSpec("path", "kb/cable.md"), SourceSpec("path", "kb/gone.md")], index)
        assert [s.path for s in res.sources] == ["kb/cable.md"]
        assert res.errors == ["not a note in the vault index: kb/gone.md"]

    def test_tag_spec_matches_sub_tags(self, index):
        res = resolve([SourceSpec("tag", "kb")], index)
        assert [s.path for s in res.sources] == ["kb/cable.md", "kb/earth.md"]

    def test_folder_spec_is_a_directory_prefix_not_a_name_prefix(self, index):
        res = resolve([SourceSpec("folder", "30_Resources/Books")], index)
        assert [s.path for s in res.sources] == ["30_Resources/Books/one.md", "30_Resources/Books/two.md"]

    def test_title_from_frontmatter_else_file_name(self, index):
        res = resolve([SourceSpec("folder", "30_Resources/Books")], index)
        assert [s.title for s in res.sources] == ["One", "two"]

    def test_first_position_wins_and_origin_names_its_spec(self, index):
        res = resolve([SourceSpec("path", "kb/earth.md"), SourceSpec("tag", "kb")], index)
        assert [s.path for s in res.sources] == ["kb/earth.md", "kb/cable.md"]
        assert [s.origin for s in res.sources] == ["path:kb/earth.md", "tag:kb"]

    @pytest.mark.parametrize("off_first", [True, False])
    def test_off_wins_whatever_its_position(self, index, off_first):
        specs = [SourceSpec("tag", "kb"), SourceSpec("path", "kb/cable.md", "off")]
        if off_first:
            specs.reverse()
        res = resolve(specs, index)
        assert {s.path: s.level for s in res.sources} == {"kb/cable.md": "off", "kb/earth.md": "full"}
        assert [s.path for s in res.active] == ["kb/earth.md"]

    def test_client_flag_from_a_kb_source_sub_tag(self, index):
        res = resolve([SourceSpec("folder", "10_Projects/acme")], index)
        assert [s.client for s in res.sources] == [True]
        assert res.has_client

    def test_an_off_client_source_does_not_count(self, index):
        res = resolve([SourceSpec("folder", "10_Projects/acme"),
                       SourceSpec("path", "10_Projects/acme/docs/sources/spec.md", "off")], index)
        assert not res.has_client

    def test_project_spec_is_delegated_and_keeps_the_owner_flags(self, index):
        seen = []

        async def project_sources(pid):
            seen.append(pid)
            return [{"path": "30_Resources/Books/one.md", "title": "Acme", "role": "main", "client": False},
                    {"path": "kb/cable.md", "role": "doc", "client": True}]

        res = resolve([SourceSpec("project", "acme")], index, project_sources=project_sources)
        assert seen == ["acme"]
        assert [(s.path, s.role, s.client) for s in res.sources] == [
            ("30_Resources/Books/one.md", "main", False), ("kb/cable.md", "doc", True)]
        assert res.sources[0].title == "Acme"

    def test_project_spec_without_a_resolver_is_an_error_not_empty(self, index):
        res = resolve([SourceSpec("project", "acme")], index)
        assert res.sources == [] and res.errors == ["project sources unavailable for acme"]

    def test_a_failing_project_resolver_is_reported(self, index):
        async def boom(pid):
            raise RuntimeError("projects app down")

        res = resolve([SourceSpec("project", "acme"), SourceSpec("tag", "book")], index, project_sources=boom)
        assert res.errors == ["project acme: projects app down"]
        assert len(res.sources) == 2  # the other spec still resolved

    def test_cap_is_counted_not_silent(self, index):
        res = resolve([SourceSpec("tag", "kb"), SourceSpec("tag", "book")], index, max_sources=3)
        assert len(res.sources) == 3 and res.truncated == 1
        assert MAX_SOURCES >= 100


# ── Passages ────────────────────────────────────────────────────────

CABLE = """Cable intro.

## Ampacity
The ampacity of a buried cable depends on soil thermal resistivity and depth.

## History
Cables were first buried in the 1880s.
"""

EARTH = """## Soil
Soil resistivity governs the earth grid resistance.

## Touch voltage
Touch voltage limits come from body current tolerances.
"""


def _srcs(*paths, levels=None):
    levels = levels or {}
    return [Source(path=p, title=p.split("/")[-1], level=levels.get(p, "full")) for p in paths]


class TestRankPassages:
    BODIES = {"kb/cable.md": CABLE, "kb/earth.md": EARTH}

    def test_best_coverage_first_and_numbered_from_one(self):
        ps = rank_passages(_srcs("kb/cable.md", "kb/earth.md"), self.BODIES, "soil thermal resistivity of a buried cable")
        assert ps[0].section == "Ampacity" and ps[0].path == "kb/cable.md"
        assert [p.n for p in ps] == list(range(1, len(ps) + 1))
        assert all(p.matched for p in ps)

    def test_covering_more_terms_beats_repeating_one(self):
        bodies = {"a.md": "## Repeats\nalpha alpha alpha alpha alpha alpha",
                  "b.md": "## Covers\nalpha beta gamma"}
        ps = rank_passages(_srcs("a.md", "b.md"), bodies, "alpha beta gamma")
        assert [p.section for p in ps] == ["Covers", "Repeats"]

    def test_unmatched_sections_are_left_out(self):
        ps = rank_passages(_srcs("kb/cable.md", "kb/earth.md"), self.BODIES, "touch voltage")
        assert [(p.path, p.section) for p in ps] == [("kb/earth.md", "Touch voltage")]

    def test_ties_keep_set_order(self):
        bodies = {"a.md": "## X\nalpha", "b.md": "## Y\nalpha"}
        ps = rank_passages(_srcs("b.md", "a.md"), bodies, "alpha")
        assert [p.path for p in ps] == ["b.md", "a.md"]

    def test_off_sources_never_appear(self):
        ps = rank_passages(_srcs("kb/cable.md", "kb/earth.md", levels={"kb/earth.md": "off"}),
                           self.BODIES, "soil resistivity")
        assert {p.path for p in ps} == {"kb/cable.md"}

    def test_no_match_falls_back_to_each_sources_opening_marked_unmatched(self):
        ps = rank_passages(_srcs("kb/cable.md", "kb/earth.md"), self.BODIES, "summarise these")
        assert [(p.path, p.section) for p in ps] == [("kb/cable.md", ""), ("kb/earth.md", "Soil")]
        assert not any(p.matched for p in ps)

    def test_top_k_and_total_budget(self):
        bodies = {f"n{i}.md": f"## S\nalpha {'x' * 100}" for i in range(6)}
        srcs = _srcs(*bodies)
        assert len(rank_passages(srcs, bodies, "alpha", top_k=4)) == 4
        assert len(rank_passages(srcs, bodies, "alpha", max_chars=250)) == 2

    def test_long_section_is_cut_to_a_window_on_the_hit(self):
        body = "## Long\n" + "filler " * 400 + "needle here " + "tail " * 400
        [p] = rank_passages(_srcs("a.md"), {"a.md": body}, "needle", passage_chars=200)
        assert "needle" in p.text and len(p.text) <= 202

    def test_a_window_keeps_line_breaks_and_whole_rows(self):
        nl = chr(10)
        body = "## Table" + nl + ("| filler | 1 |" + nl) * 200 + "| needle row | 5 |" + nl + ("| tail | 2 |" + nl) * 200
        [p] = rank_passages(_srcs("a.md"), {"a.md": body}, "needle", passage_chars=300)
        assert nl + "| needle row | 5 |" + nl in p.text
        assert len(p.text) <= 302 and p.text.startswith("…") and p.text.endswith("…")
        inner = p.text[1:-1]
        assert inner.startswith("| ") and inner.endswith(" |")  # whole rows at both cut ends

    def test_format_names_title_and_section(self):
        ps = [Passage(1, "kb/cable.md", "Cable", "Ampacity", "text one"), Passage(2, "b.md", "B", "", "two")]
        assert format_passages(ps) == "[1] Cable — Ampacity\ntext one\n\n[2] B\ntwo"

    def test_anchor_is_path_hash_section(self):
        assert Passage(1, "kb/a.md", "A", "Ampacity", "t").anchor == "kb/a.md#Ampacity"
        assert Passage(1, "kb/a.md", "A", "", "t").anchor == "kb/a.md"


# ── Citations ───────────────────────────────────────────────────────

PS = [Passage(1, "a.md", "A", "S", "t"), Passage(2, "b.md", "B", "", "t")]


class TestValidateCitations:
    def test_unknown_numbers_are_stripped_and_reported(self):
        r = validate_citations("Claim [1]. Wrong [7]. Mixed [2, 9].", PS)
        assert r["text"] == "Claim [1]. Wrong. Mixed [2]."
        assert r["cited"] == [1, 2] and r["unknown"] == [7, 9]

    def test_uncited_sentences_are_counted(self):
        r = validate_citations("Claim [1]. Unsupported claim. Another [2].", PS)
        assert (r["sentences"], r["uncited"]) == (3, 1)

    def test_a_marker_after_the_full_stop_belongs_to_its_sentence(self):
        r = validate_citations("Claim one. [1]\nClaim two. [2]", PS)
        assert (r["sentences"], r["uncited"]) == (2, 0)

    def test_decimals_and_clause_numbers_do_not_split_a_sentence(self):
        r = validate_citations("Fault level is 2.5 kA per §4.1 of the spec [1].", PS)
        assert (r["sentences"], r["uncited"]) == (1, 0)

    def test_markdown_links_are_not_citations(self):
        r = validate_citations("See [the note](x.md) and [^1].", PS)
        assert r["cited"] == [] and r["unknown"] == [] and r["text"] == "See [the note](x.md) and [^1]."

    def test_cited_is_first_use_order_without_repeats(self):
        assert validate_citations("A [2]. B [1]. C [2].", PS)["cited"] == [2, 1]


def test_estimate_tokens():
    assert estimate_tokens("") == 0
    assert estimate_tokens("abcd") == 1
    assert estimate_tokens("abcde") == 2
    assert estimate_tokens(4000) == 1000


# ── Review findings, 2026-10-12: client flag, off and the cap fail closed ──


CLIENT = "10_Projects/acme/docs/sources/spec.md"


class TestFailsClosed:
    @pytest.mark.parametrize("spelling", [
        "10_Projects/acme/docs/sources/./spec.md",
        "10_Projects//acme/docs/sources/spec.md",
        "10_projects/ACME/docs/sources/spec.md",
    ])
    def test_any_spelling_of_a_client_path_is_still_client(self, index, spelling):
        res = resolve([parse_spec(f"path:{spelling}")], index)
        assert [(s.path, s.client) for s in res.sources] == [(CLIENT, True)]
        assert res.has_client

    def test_a_file_on_disk_the_index_does_not_hold_is_refused(self, index, tmp_path):
        stray = tmp_path / ".stversions" / "spec~1.md"
        stray.parent.mkdir(parents=True)
        stray.write_text("---\ntags:\n  - kb-source\n---\nsecret", encoding="utf-8")
        res = resolve([SourceSpec("path", ".stversions/spec~1.md")], index)
        assert res.sources == [] and res.errors == ["not a note in the vault index: .stversions/spec~1.md"]

    @pytest.mark.parametrize("off_line", [
        "path:kb/./cable.md | off", "path:KB/Cable.md | off",
        "tag:kb/cable | off", "folder:kb | off",
    ])
    def test_off_of_any_kind_and_spelling_wins(self, index, off_line):
        res = resolve([SourceSpec("tag", "kb"), parse_spec(off_line)], index)
        assert {s.path: s.level for s in res.sources}["kb/cable.md"] == "off"

    def test_off_from_a_project_spec_wins(self, index):
        async def project_sources(pid):
            return [{"path": "kb/cable.md", "role": "doc"}]

        res = resolve([SourceSpec("tag", "kb"), SourceSpec("project", "acme", "off")], index,
                      project_sources=project_sources)
        assert {s.path: s.level for s in res.sources}["kb/cable.md"] == "off"

    def test_two_spellings_of_one_note_are_one_source(self, index):
        res = resolve([parse_spec("path:kb/cable.md"), parse_spec("path:kb//cable.md")], index)
        assert [s.path for s in res.sources] == ["kb/cable.md"]

    @pytest.mark.parametrize("project_first", [True, False])
    def test_client_is_or_ed_across_specs_whatever_the_order(self, index, project_first):
        async def project_sources(pid):
            return [{"path": CLIENT, "role": "doc", "client": False}]

        specs = [SourceSpec("project", "acme"), SourceSpec("tag", "kb-source")]
        if not project_first:
            specs.reverse()
        res = resolve(specs, index, project_sources=project_sources)
        assert [(s.path, s.client) for s in res.sources] == [(CLIENT, True)]

    def test_a_project_row_outside_the_vault_is_refused(self, index):
        async def project_sources(pid):
            return [{"path": "../../outside.md"}, {"path": "C:/abs.md"}, {"path": "kb/cable.md"}]

        res = resolve([SourceSpec("project", "acme")], index, project_sources=project_sources)
        assert [s.path for s in res.sources] == ["kb/cable.md"]
        assert len(res.errors) == 2

    @pytest.mark.parametrize("spec, error", [
        (SourceSpec("tag", "nope"), "no notes tagged nope"),
        (SourceSpec("folder", "nowhere"), "no notes under nowhere/"),
        (SourceSpec("project", "ghost"), "no such project, or it has no notes: ghost"),
    ])
    def test_an_empty_match_is_an_error_not_silence(self, index, spec, error):
        async def project_sources(pid):
            return []

        assert resolve([spec], index, project_sources=project_sources).errors == [error]

    def test_cap_counts_distinct_notes_and_off_takes_no_slot(self, index):
        specs = [SourceSpec("path", "kb/cable.md", "off"), SourceSpec("tag", "kb"),
                 SourceSpec("tag", "book"), SourceSpec("folder", "30_Resources/Books")]
        res = resolve(specs, index, max_sources=2)
        assert [s.path for s in res.active] == ["kb/earth.md", "30_Resources/Books/one.md"]
        assert res.truncated == 1  # two.md, matched by two specs, counted once


class TestCitationForms:
    @pytest.mark.parametrize("marker", ["[9,]", "[ 9 ]", "[9 ]", "[5-7]", "[5\u20137]", "[1000]"])
    def test_out_of_range_in_any_form_is_removed_and_reported(self, marker):
        r = validate_citations(f"Claim {marker}.", PS)
        assert r["text"] == "Claim." and r["unknown"] and r["cited"] == []

    def test_semicolon_list_keeps_the_valid_one(self):
        r = validate_citations("Claim [9; 1].", PS)
        assert r["text"] == "Claim [1]." and (r["cited"], r["unknown"]) == ([1], [9])

    def test_a_range_cites_every_number_in_it(self):
        r = validate_citations("Claim [1-2].", PS)
        assert r["text"] == "Claim [1, 2]." and r["cited"] == [1, 2]

    def test_code_is_never_touched_or_counted(self):
        answer = "```\nx = arr[5]\ny = m[3, 4]\n```\nInline `items[7]` holds [1]."
        r = validate_citations(answer, PS)
        assert r["text"] == answer and r["unknown"] == []
        assert (r["sentences"], r["uncited"]) == (1, 0)

    @pytest.mark.parametrize("text", ["See [12](https://x.y/12).", "Nested [[9]]."])
    def test_numbered_links_and_wikilinks_are_not_citations(self, text):
        r = validate_citations(text, PS)
        assert r["text"] == text and r["unknown"] == [] and r["cited"] == []

    @pytest.mark.parametrize("text, expected", [
        ("arr[5] here.", "arr here."),
        ("See [the spec][7].", "See [the spec]."),
        ("[7]: https://x", ": https://x"),
        ("[9]: The rating is 400 A.", ": The rating is 400 A."),
    ])
    def test_any_other_bracketed_number_is_a_citation_and_fails_closed(self, text, expected):
        r = validate_citations(text, PS)
        assert r["text"] == expected and r["unknown"] and r["cited"] == []

    def test_a_removed_leading_marker_leaves_no_gap(self):
        assert validate_citations("[9] Leading text [2].", PS)["text"] == "Leading text [2]."

    def test_unknown_is_reported_once(self):
        assert validate_citations("A [9]. B [9].", PS)["unknown"] == [9]


def test_estimate_tokens_counts_cjk_per_character():
    assert estimate_tokens("\u7535\u7f06\u8f7d\u6d41") == 4
    assert estimate_tokens("abcd\u7535") == 2


class TestReviewGaps:
    """Each case isolates one mechanism the others would otherwise cover."""

    def test_a_later_owner_flag_marks_an_untagged_note_client(self, index):
        async def project_sources(pid):
            return [{"path": "kb/cable.md", "role": "doc", "client": True}]

        res = resolve([SourceSpec("tag", "kb"), SourceSpec("project", "acme")], index,
                      project_sources=project_sources)
        assert {s.path: s.client for s in res.sources}["kb/cable.md"] is True

    def test_an_owner_saying_not_client_cannot_clear_the_tag(self, index):
        async def project_sources(pid):
            return [{"path": CLIENT, "role": "doc", "client": False}]

        res = resolve([SourceSpec("project", "acme")], index, project_sources=project_sources)
        assert [s.client for s in res.sources] == [True]

    def test_a_range_fills_its_middle(self):
        three = PS + [Passage(3, "c.md", "C", "", "t")]
        assert validate_citations("Claim [1-3].", three)["cited"] == [1, 2, 3]

    def test_a_free_standing_marker_inside_code_is_left_alone(self):
        answer = "```\nx = [5]\n```\nSee `[7]` and [1]."
        r = validate_citations(answer, PS)
        assert r["text"] == answer and r["unknown"] == []


class TestSecondReview:
    """Findings of the 2026-10-12 re-review, one case per shape."""

    @pytest.mark.parametrize("text", ["Meeting on [2026-10-12] went well [1].", "[1-2-3] then [1].", "[12345] and [1]."])
    def test_bracketed_non_citations_never_crash_and_are_left_alone(self, text):
        r = validate_citations(text, PS)
        assert r["cited"] == [1] and r["unknown"] == []
        assert "[2026-10-12]" in r["text"] or "[1-2-3]" in r["text"] or "[12345]" in r["text"]

    def test_a_huge_number_is_not_parsed(self):
        assert validate_citations("[" + "9" * 5000 + "] and [1].", PS)["cited"] == [1]

    def test_citations_after_cjk_text_are_checked(self):
        r = validate_citations("电缆载流量[1]。土壤[9]。", PS)
        assert r["text"] == "电缆载流量[1]。土壤。"
        assert (r["cited"], r["unknown"], r["sentences"], r["uncited"]) == ([1], [9], 2, 1)

    @pytest.mark.parametrize("text, expected", [
        ("Claim [7][8].", "Claim."),
        ("The value[9] is wrong.", "The value is wrong."),
        ("Claim [,9] and [1;;9] and [9 -] and [9—12].", "Claim and [1] and and."),
    ])
    def test_markers_glued_to_anything_are_still_checked(self, text, expected):
        r = validate_citations(text, PS)
        assert r["text"] == expected and r["unknown"]

    def test_list_numbers_and_abbreviations_are_not_sentences(self):
        r = validate_citations("1. First [1]\n2. Second [2]\n3. Third [1]", PS)
        assert (r["sentences"], r["uncited"]) == (3, 0)
        assert validate_citations("e.g. this is one [1].", PS)["sentences"] == 1

    @pytest.mark.parametrize("text", [
        "Use ``` to open a fence. Claim [9].",
        "Text\n````\ninner ``` not a close\n````\nClaim [9].",
    ])
    def test_an_unclosed_or_nested_fence_hides_nothing_after_it(self, text):
        r = validate_citations(text, PS)
        assert 9 in r["unknown"] and "Claim." in r["text"]

    def test_a_tilde_fence_is_held_out(self):
        answer = "~~~\nx = [9]\n~~~\nSee [1]."
        assert validate_citations(answer, PS)["text"] == answer

    def test_a_removed_marker_keeps_the_lines_indentation(self):
        assert validate_citations("  [9] indented.", PS)["text"] == "  indented."
        assert validate_citations("Claim [9] more.", PS)["text"] == "Claim more."

    def test_a_wide_range_reports_its_ends(self):
        r = validate_citations("Claim [1-9000].", PS)
        assert r["cited"] == [1] and r["unknown"] == [9000]

    def test_the_first_passage_is_kept_even_over_budget(self):
        [p] = rank_passages(_srcs("a.md"), {"a.md": "## S\nalpha " + "x" * 500}, "alpha", max_chars=10)
        assert p.n == 1

    def test_a_window_never_cuts_off_its_own_hit(self):
        body = "## S\n" + "x" * 745 + "\n" + "x" * 199 + "\n" + "x" * 49 + " needle " + "x" * 1000
        [p] = rank_passages(_srcs("a.md"), {"a.md": body}, "needle", passage_chars=300)
        assert "needle" in p.text

    def test_a_window_finds_the_hit_after_a_lowercase_length_shift(self):
        body = "## S\n" + "İ" * 1000 + " needle " + "y" * 1000
        [p] = rank_passages(_srcs("a.md"), {"a.md": body}, "needle", passage_chars=100)
        assert "needle" in p.text


class TestSecondReviewResolution:
    def test_an_off_line_that_cannot_be_applied_blocks(self, index):
        async def boom(pid):
            raise RuntimeError("projects down")

        res = resolve([SourceSpec("tag", "kb"), SourceSpec("project", "acme", "off")], index, project_sources=boom)
        assert res.blocked == ["project:acme | off"]

    def test_an_off_line_matching_nothing_blocks(self, index):
        res = resolve([SourceSpec("tag", "kb"), SourceSpec("tag", "kb/typo", "off")], index)
        assert res.blocked == ["tag:kb/typo | off"]

    def test_a_working_off_line_does_not_block(self, index):
        assert resolve([SourceSpec("tag", "kb"), SourceSpec("tag", "kb/cable", "off")], index).blocked == []

    def test_a_non_dict_project_row_is_reported(self, index):
        async def rows(pid):
            return ["kb/cable.md", {"path": "kb/earth.md"}]

        res = resolve([SourceSpec("project", "acme")], index, project_sources=rows)
        assert [s.path for s in res.sources] == ["kb/earth.md"] and len(res.errors) == 1

    def test_an_upper_case_extension_is_a_note(self, index, tmp_path):
        idx = FakeIndex(tmp_path / "v2", {"a/Spec.MD": {"tags": ["kb-source"]}})
        res = resolve([parse_spec("path:a/Spec.MD")], idx)
        assert [(s.path, s.client) for s in res.sources] == [("a/Spec.MD", True)]

    def test_case_twins_are_ambiguous_but_an_exact_key_wins(self, tmp_path):
        idx = FakeIndex(tmp_path / "v3", {"a/Spec.md": {"tags": ["note"]}, "a/spec.md": {"tags": ["kb-source"]}})
        assert [s.path for s in resolve([parse_spec("path:a/spec.md")], idx).sources] == ["a/spec.md"]
        res = resolve([parse_spec("path:a/SPEC.md")], idx)
        assert res.sources == [] and "ambiguous" in res.errors[0]


class TestBesideAClientDocument:
    """kb writes a client document's extracted text untagged, beside its notes."""

    @pytest.fixture
    def kb_index(self, tmp_path):
        return FakeIndex(tmp_path / "kb", {
            "10_Projects/acme/docs/sources/spec.md": {"tags": ["kb-source"], "properties": {
                "source_file": "10_Projects/acme/docs/sources/_fulltext/spec.md"}},
            "10_Projects/acme/docs/sources/_fulltext/spec.md": {},
            "10_Projects/acme/docs/sources/_fulltext/unnamed-copy.md": {},
            "10_Projects/acme/docs/basis.md": {"tags": ["note"]},
            "elsewhere/full.md": {},
            "30_Resources/x/ref.md": {"tags": ["kb-source"], "properties": {"source_file": "elsewhere/full.md"}},
        })

    def test_the_untagged_full_text_is_client(self, kb_index):
        res = resolve([parse_spec("path:10_Projects/acme/docs/sources/_fulltext/spec.md")], kb_index)
        assert [s.client for s in res.sources] == [True] and res.has_client

    def test_excluding_the_tagged_notes_still_leaves_the_full_text_client(self, kb_index):
        res = resolve([parse_spec("folder:10_Projects/acme/docs/sources"), parse_spec("tag:kb-source | off")], kb_index)
        assert [(s.path.rsplit("/", 1)[-1], s.level, s.client) for s in res.sources if s.level != "off"] == [
            ("spec.md", "full", True), ("unnamed-copy.md", "full", True)]
        assert res.has_client

    def test_an_unnamed_file_in_a_client_folder_is_client(self, kb_index):
        res = resolve([parse_spec("path:10_Projects/acme/docs/sources/_fulltext/unnamed-copy.md")], kb_index)
        assert [s.client for s in res.sources] == [True]

    def test_a_file_named_as_source_file_is_client_wherever_it_lives(self, kb_index):
        assert [s.client for s in resolve([parse_spec("path:elsewhere/full.md")], kb_index).sources] == [True]

    def test_the_folder_above_a_client_folder_is_not_client(self, kb_index):
        res = resolve([parse_spec("path:10_Projects/acme/docs/basis.md")], kb_index)
        assert [s.client for s in res.sources] == [False]


@pytest.mark.parametrize("line", ["project:../x", "project:C:/x", "project:a/b", "project:.hidden", "project:a" + chr(92) + "b"])
def test_a_project_target_must_be_a_name(line):
    with pytest.raises(ValueError, match="project name"):
        parse_spec(line)
