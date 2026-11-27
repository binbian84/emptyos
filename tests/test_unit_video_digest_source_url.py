"""The server-built caption link is the link Listen builds.

Global Search links a caption hit straight to its row in Listen, using
``transcript_source_url`` from Video Digest's ``shared.py``. Listen checks the
link's ``cue`` (row index + a hash of the caption) before it selects the row,
so the two builders must agree to the character. Both are held to the same
measured links in ``tests/fixtures/transcript_source_urls.json``; the JS half
is ``tests/js/video_digest_source_url.test.mjs``.
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path

import pytest

shared = importlib.import_module("apps.public.standard.video-digest.shared")
CASES = json.loads((Path(__file__).parent / "fixtures" / "transcript_source_urls.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_the_server_builds_listens_link(case):
    got = shared.transcript_source_url(case["digest_path"], case["video_id"], case["line"], case["index"])
    assert got == case["expected"]


@pytest.mark.parametrize("line", [
    {"text": "said", "start": True, "duration": 1},
    {"text": "said", "start": "12", "duration": 1},
    {"text": "said", "duration": 1},
    {"text": "said", "start": float("inf"), "duration": 1},
    {"text": "said", "start": float("nan"), "duration": 1},
    {"text": 7, "start": 1, "duration": 1},
    "not a caption",
])
def test_a_caption_without_a_usable_start_or_text_has_no_link(line):
    assert shared.transcript_source_url("x.md", "PLAYWRTSTA1", line, 0) is None


def test_no_link_without_a_digest_or_a_video():
    line = {"text": "said", "start": 1.5, "duration": 1}
    assert shared.transcript_source_url("", "PLAYWRTSTA1", line, 0) is None
    assert shared.transcript_source_url("x.md", "", line, 0) is None
