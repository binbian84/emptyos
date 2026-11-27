"""Companion-note round trips, including hand edits and damaged anchors."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path


_PATH = Path(__file__).resolve().parent.parent / "apps/public/standard/reader/original_notes.py"
_SPEC = importlib.util.spec_from_file_location("reader_original_notes_test", _PATH)
notes = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = notes
_SPEC.loader.exec_module(notes)


def test_preserves_unrelated_text_and_hand_edits():
    original = "---\r\ntitle: Test\r\n---\r\n\r\nMy own thoughts.\r\n\r\n## Highlights\r\n\r\n"
    ann = notes.BookAnnotation("h-aabbccddeeff", "highlight", "A passage", "First note",
                               {"href": "chapter.xhtml", "locations": {"progression": 0.4}}, "abc")
    saved = notes.upsert_annotation(original, ann)
    assert saved.startswith("---\r\ntitle: Test\r\n---\r\n\r\nMy own thoughts.")
    assert notes.read_annotations(saved, "abc")[0].note == "First note"
    edited = saved.replace("A passage", "An edited quote").replace("First note", "Hand edited")
    loaded = notes.read_annotations(edited, "abc")[0]
    assert (loaded.quote, loaded.note) == ("An edited quote", "Hand edited")
    loaded.note = "App edit"
    updated = notes.upsert_annotation(edited, loaded)
    assert "My own thoughts." in updated
    assert notes.read_annotations(updated)[0].note == "App edit"


def test_changed_source_keeps_quote_and_marks_relocation():
    ann = notes.BookAnnotation("h-0123456789ab", "highlight", "Keep this", "Comment",
                               {"start": 4, "end": 13}, "old-sha")
    saved = notes.upsert_annotation("# Book\n", ann)
    loaded = notes.read_annotations(saved, "new-sha")[0]
    assert loaded.needs_relocation is True
    assert loaded.quote == "Keep this"
    assert loaded.note == "Comment"


def test_exact_multiline_quote_and_code_survive_markdown_roundtrip():
    quote = "  if a == b\\path\n下一行  "
    comment = "line one\nline two\\tail"
    ann = notes.BookAnnotation("h-123456789abc", "highlight", quote, comment,
                               {"start": 0, "end": 23}, "sha")
    saved = notes.upsert_annotation("# Book\n", ann)
    loaded = notes.read_annotations(saved, "sha")[0]
    assert (loaded.quote, loaded.note) == (quote, comment)
    assert loaded.needs_relocation is False


def test_damaged_hidden_locator_keeps_visible_excerpt():
    ann = notes.BookAnnotation("h-123456789abc", "highlight", "Keep == this", "A note",
                               {"start": 0, "end": 12}, "sha")
    saved = notes.upsert_annotation("# Book\n", ann)
    damaged = saved.replace('%%readera:{"kind":"highlight","locator":{"start":0,"end":12},"source_sha256":"sha"}%%',
                            '%%readera:{broken json}%%')
    loaded = notes.read_annotations(damaged, "sha")[0]
    assert (loaded.quote, loaded.note) == ("Keep == this", "A note")
    assert loaded.needs_relocation is True


def _ann(ann_id, quote="q", note="n"):
    kind = "highlight" if ann_id.startswith("h-") else "bookmark"
    return notes.BookAnnotation(ann_id, kind, quote if kind == "highlight" else "", note,
                                {"start": 0, "end": 1}, "sha")


def test_a_crlf_note_stays_crlf_through_add_edit_and_delete():
    text = "# Book\r\n\r\n## Highlights\r\n\r\n"
    a, b = _ann("h-aaaaaaaaaaaa"), _ann("h-bbbbbbbbbbbb")
    text = notes.upsert_annotation(notes.upsert_annotation(text, a), b)
    a.note = "edited"
    text = notes.upsert_annotation(text, a)
    text, removed = notes.remove_annotation(text, b.id)
    assert removed is True
    rest = text.replace("\r\n", "")
    assert "\n" not in rest and "\r" not in rest, repr(text)  # no bare LF, no lone CR
    assert [x.note for x in notes.read_annotations(text)] == ["edited"]


def test_entries_are_kept_apart_by_a_blank_line_and_the_next_section_is_untouched():
    a, b = _ann("h-aaaaaaaaaaaa"), _ann("h-bbbbbbbbbbbb")
    first = "\n".join(notes.format_annotation(a))
    text = "## Highlights\n\n" + first + "\n\n## Mine\nkeep this\n"
    out = notes.upsert_annotation(text, b)
    second = "\n".join(notes.format_annotation(b))
    assert out == "## Highlights\n\n" + first + "\n\n" + second + "\n\n## Mine\nkeep this\n"


def test_a_line_the_user_added_under_an_entry_survives_an_edit():
    a = _ann("h-aaaaaaaaaaaa")
    text = notes.upsert_annotation("## Highlights\n\n", a)
    text = text.replace(notes.format_annotation(a)[1], notes.format_annotation(a)[1] + "\n  - my own thought")
    a.note = "edited"
    out = notes.upsert_annotation(text, a)
    assert "  - my own thought" in out
    assert notes.read_annotations(out)[0].note == "edited"
    assert out.count("  - Note: ") == 1, out  # the old Note line was replaced, not left behind


def test_delete_one_annotation_only():
    first = notes.BookAnnotation("h-0123456789ab", "highlight", "first", "one", {"start": 0, "end": 5}, "sha")
    second = notes.BookAnnotation("b-0123456789ab", "bookmark", "", "two", {"start": 10, "end": 10}, "sha")
    saved = notes.upsert_annotation(notes.upsert_annotation("# Book\n", first), second)
    changed, removed = notes.remove_annotation(saved, first.id)
    assert removed is True
    assert [a.id for a in notes.read_annotations(changed)] == [second.id]
    assert "# Book" in changed
