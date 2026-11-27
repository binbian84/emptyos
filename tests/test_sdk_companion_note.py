"""emptyos.sdk.companion_note — the line surgery behind a companion note's
``## Highlights`` section, shared by the PDF Reader and the Reader."""

import re

from emptyos.sdk.companion_note import (
    HIGHLIGHTS, add_section, children_end, eol_of, find_entry, find_section,
    insert_entry, join, lines_of, remove_entry, upsert_entry,
)

_ID = re.compile(r"\^([a-z]-\d+)\s*$")


def id_of(line):
    m = _ID.search(line.rstrip("\r")) if line.startswith("- ") else None
    return m.group(1) if m else None


def bullet_only(lines, i, end):
    return i + 1


NOTE = """---
title: A book
tags:
  - reading-note
---

# A book

Intro the user wrote.

## Highlights

- first ^h-1
  - my sub-note on the first
- second ^h-2

### Chapter two
- third ^h-3

## My thoughts

Free text.
"""


def test_lines_round_trip_byte_for_byte():
    for text in (NOTE, NOTE.replace("\n", "\r\n"), "", "no newline", "a b\fc\n"):
        assert join(lines_of(text)) == text
    assert lines_of(None) == [""]


def test_eol_follows_the_note():
    assert eol_of(lines_of(NOTE)) == ""
    assert eol_of(lines_of(NOTE.replace("\n", "\r\n"))) == "\r"


def test_the_section_ends_at_the_next_h1_or_h2_but_keeps_an_h3():
    lines = lines_of(NOTE)
    h, end = find_section(lines)
    assert lines[h] == HIGHLIGHTS
    assert lines[end] == "## My thoughts"
    assert "### Chapter two" in lines[h:end]


def test_a_dashed_line_inside_frontmatter_or_body_is_not_a_section_end():
    note = "## Highlights\n- a ^h-1\n---\n- b ^h-2\n"
    lines = lines_of(note)
    h, end = find_section(lines)
    assert end == len(lines) and find_entry(lines, (h, end), id_of, "h-2") is not None


def test_no_section_is_none():
    assert find_section(lines_of("# Title\n\nbody\n")) is None


def test_children_are_the_indented_non_blank_lines_under_a_bullet():
    lines = lines_of(NOTE)
    span = find_section(lines)
    i = find_entry(lines, span, id_of, "h-1")
    assert children_end(lines, i, span[1]) == i + 2       # one sub-note
    j = find_entry(lines, span, id_of, "h-2")
    assert children_end(lines, j, span[1]) == j + 1       # none


def test_replace_keeps_every_other_byte():
    out = upsert_entry(NOTE, "h-2", ["- second, edited ^h-2"], id_of, bullet_only)
    assert out == NOTE.replace("- second ^h-2", "- second, edited ^h-2")


def test_replace_in_a_crlf_note_stays_crlf():
    crlf = NOTE.replace("\n", "\r\n")
    out = upsert_entry(crlf, "h-2", ["- second, edited ^h-2"], id_of, bullet_only)
    assert out == crlf.replace("- second ^h-2", "- second, edited ^h-2")
    assert "\n" not in out.replace("\r\n", "")


def test_replace_spans_what_the_app_says_the_entry_is():
    out = upsert_entry(NOTE, "h-1", ["- first, edited ^h-1"], id_of, children_end)
    assert "my sub-note" not in out and "- first, edited ^h-1\n- second ^h-2" in out


def test_a_new_entry_goes_after_the_last_line_of_the_section():
    out = upsert_entry(NOTE, "h-9", ["- ninth ^h-9"], id_of, bullet_only)
    assert out == NOTE.replace("- third ^h-3\n", "- third ^h-3\n- ninth ^h-9\n")


def test_blank_between_separates_the_new_entry():
    out = upsert_entry(NOTE, "h-9", ["- ninth ^h-9"], id_of, bullet_only, blank_between=True)
    assert out == NOTE.replace("- third ^h-3\n", "- third ^h-3\n\n- ninth ^h-9\n")


def test_an_empty_section_keeps_one_blank_line_under_its_heading():
    out = upsert_entry("# T\n\n## Highlights\n", "h-1", ["- a ^h-1"], id_of, bullet_only)
    assert out == "# T\n\n## Highlights\n\n- a ^h-1\n"


def test_a_note_without_the_section_gets_one_at_the_end():
    out = upsert_entry("# T\n\nbody\n\n\n", "h-1", ["- a ^h-1"], id_of, bullet_only)
    assert out == "# T\n\nbody\n\n## Highlights\n\n- a ^h-1\n"
    crlf = upsert_entry("# T\r\n\r\nbody\r\n", "h-1", ["- a ^h-1"], id_of, bullet_only)
    assert crlf == "# T\r\n\r\nbody\r\n\r\n## Highlights\r\n\r\n- a ^h-1\r\n"


def test_an_empty_note_gets_just_the_section():
    assert upsert_entry("", "h-1", ["- a ^h-1"], id_of, bullet_only) == "## Highlights\n\n- a ^h-1\n"


def test_an_entry_outside_the_section_is_not_touched():
    note = "## Other\n- stray ^h-1\n\n## Highlights\n- kept ^h-2\n"
    out = upsert_entry(note, "h-1", ["- new ^h-1"], id_of, bullet_only)
    assert out.startswith("## Other\n- stray ^h-1\n")
    assert out.endswith("- kept ^h-2\n- new ^h-1\n")


def test_remove_drops_the_entry_and_reports_how_many_lines():
    out, n = remove_entry(NOTE, "h-1", id_of, children_end)
    assert n == 2 and out == NOTE.replace("- first ^h-1\n  - my sub-note on the first\n", "")


def test_remove_of_a_missing_id_returns_the_text_unchanged():
    assert remove_entry(NOTE, "h-9", id_of, children_end) == (NOTE, 0)
    assert remove_entry("# no section\n", "h-1", id_of, children_end) == ("# no section\n", 0)
    assert remove_entry(None, "h-1", id_of, children_end) == ("", 0)


def _clean_crlf(text):
    rest = text.replace("\r\n", "")
    return "\n" not in rest and "\r" not in rest


def test_a_crlf_note_without_a_final_line_ending_stays_clean_crlf():
    note = "## Highlights\r\n\r\n- a ^h-1"
    added = upsert_entry(note, "h-2", ["- b ^h-2"], id_of, bullet_only)
    assert added == "## Highlights\r\n\r\n- a ^h-1\r\n- b ^h-2\r\n"
    edited = upsert_entry(note, "h-1", ["- a, edited ^h-1"], id_of, bullet_only)
    assert edited == "## Highlights\r\n\r\n- a, edited ^h-1"
    removed, n = remove_entry("## Highlights\r\n- a ^h-1\r\n- b ^h-2", "h-2", id_of, bullet_only)
    assert (removed, n) == ("## Highlights\r\n- a ^h-1", 1)
    section = upsert_entry("x\r\nbody", "h-1", ["- a ^h-1"], id_of, bullet_only)
    assert section == "x\r\nbody\r\n\r\n## Highlights\r\n\r\n- a ^h-1\r\n"
    heading_only = upsert_entry("x\r\n## Highlights", "h-1", ["- a ^h-1"], id_of, bullet_only)
    assert heading_only == "x\r\n## Highlights\r\n\r\n- a ^h-1\r\n"
    for out in (added, edited, removed, section, heading_only):
        assert _clean_crlf(out), repr(out)


def test_an_lf_note_without_a_final_line_ending_is_unchanged_in_shape():
    # The PDF Reader's notes behaved this way before the extraction; keep it.
    assert upsert_entry("## Highlights\n- a ^h-1", "h-2", ["- b ^h-2"], id_of, bullet_only) == \
        "## Highlights\n- a ^h-1\n- b ^h-2"


def test_an_empty_id_finds_nothing():
    lines = lines_of(NOTE)
    assert find_entry(lines, find_section(lines), id_of, "") is None
    assert find_entry(lines, find_section(lines), id_of, None) is None
    assert remove_entry(NOTE, None, id_of, children_end) == (NOTE, 0)


def test_insert_and_add_work_in_place():
    lines = lines_of("## Highlights\n- a ^h-1\n\n## Next\n")
    insert_entry(lines, find_section(lines), ["- b ^h-2"])
    assert join(lines) == "## Highlights\n- a ^h-1\n- b ^h-2\n\n## Next\n"
    lines = lines_of("body")
    add_section(lines, ["- a ^h-1"])
    assert join(lines) == "body\n\n## Highlights\n\n- a ^h-1\n"
