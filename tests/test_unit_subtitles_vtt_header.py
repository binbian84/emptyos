"""generate_vtt can say what language its captions are in and where they came
from: a NOTE block (part of WebVTT) and a legacy ``Language:`` header line that
WebVTT parsers read past. A malformed tag or a note that would break the file
is refused."""

from __future__ import annotations

from emptyos.sdk.media.subtitles import generate_vtt

CUES = [{"start_ms": 0, "end_ms": 750, "speaker": "A", "text": "Hello"}]


def _vtt(tmp_path, **kw):
    out = tmp_path / "c.vtt"
    generate_vtt(CUES, out, **kw)
    return out.read_text(encoding="utf-8")


def test_without_extras_the_file_is_unchanged(tmp_path):
    assert _vtt(tmp_path) == "WEBVTT\n\n00:00:00.000 --> 00:00:00.750\nHost A: Hello\n\n"


def test_a_language_is_a_header_line(tmp_path):
    assert _vtt(tmp_path, language="zh").startswith("WEBVTT\nLanguage: zh\n\n00:00:00.000")
    assert _vtt(tmp_path, language="en-AU").startswith("WEBVTT\nLanguage: en-AU\n\n")


def test_a_malformed_language_is_left_out(tmp_path):
    for bad in ("", "e", "en\n\n00:00:00.000 --> 00:00:09.000", "zh cn", "toolongtag",
                "en-x\n\n00:00:00.000 --> 00:00:01.000\nfake", "en-", "en--au"):
        assert _vtt(tmp_path, language=bad).startswith("WEBVTT\n\n00:00:00.000"), bad


def test_a_note_is_one_line_that_cannot_end_itself_or_start_a_cue(tmp_path):
    text = _vtt(tmp_path, note="render abc.\n\n00:00:01.000 --> 00:00:02.000\nfake cue")
    assert text.startswith("WEBVTT\n\nNOTE\nrender abc. 00:00:01.000 -> 00:00:02.000 fake cue\n\n00:00:00.000")
    assert text.count("-->") == 1


def test_a_longer_arrow_in_a_note_does_not_leave_a_cue_arrow_behind(tmp_path):
    for note, kept in (("00:00:01.000 ---> 00:00:02.000 fake", "00:00:01.000 -> 00:00:02.000 fake"),
                       ("x ----> y", "x -> y"), ("a --> b", "a -> b"), ("plain - dash -> ok", "plain - dash -> ok")):
        text = _vtt(tmp_path, note=note)
        assert text.startswith("WEBVTT\n\nNOTE\n" + kept + "\n\n00:00:00.000"), note
        assert text.count("-->") == 1, note


def test_an_empty_note_writes_no_block(tmp_path):
    assert "NOTE" not in _vtt(tmp_path, note="  \n ")
