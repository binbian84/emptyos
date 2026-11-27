"""Call-site tests: the polish threshold counts Chinese/Japanese words (2026-11-05).

The defect lived at five call sites, not in a helper: each decided "long enough
to polish?" by splitting on spaces, so a spoken Chinese sentence counted as one
word and was never polished. tests/test_sdk_text_cleanup.py pins count_words
itself; this file proves the sites use it.

The two server handlers are executed (no daemon: the app classes load
standalone and the kernel seams are faked). The three browser sites live
inside the overlays' IIFEs, which cannot run without a DOM, so they are pinned
by source: comments are stripped first, and EVERY threshold comparison in the
file must use EOS.countWords, so a second, older comparison cannot hide beside
a correct one.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]

CJK_SENTENCE = "我想把这个会议改到下周三上午十点"  # 16 characters, no spaces
SHORT_ENGLISH = "add milk"


def _load(name: str, rel: str):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, REPO / rel)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class _Req:
    def __init__(self, payload):
        self._body = json.dumps(payload).encode("utf-8")

    async def body(self):
        return self._body


async def _polish(text, **_kwargs):
    return text + "。" if re.search(r"[一-鿿]", text) else text + "."


# ── dictation ───────────────────────────────────────────────────────────────

dictation = _load("dictation_app_under_test", "apps/public/standard/dictation/app.py")


class _FakeDictation(dictation.DictationApp):
    def __init__(self):  # bypass BaseApp.__init__ (needs a kernel)
        pass

    def _get(self, key):
        return {"dictation.feature.enabled": True,
                "dictation.cleanup_threshold_words": 6,
                "dictation.vocabulary": ""}.get(key, dictation.SETTINGS[key][1])

    think = staticmethod(_polish)


def test_dictation_polishes_a_long_chinese_sentence():
    out = asyncio.run(_FakeDictation().api_cleanup(_Req({"text": CJK_SENTENCE})))
    assert "skipped" not in out, out
    assert out["cleaned"] == CJK_SENTENCE + "。"


def test_dictation_skips_a_short_utterance():
    out = asyncio.run(_FakeDictation().api_cleanup(_Req({"text": SHORT_ENGLISH})))
    assert out == {"cleaned": SHORT_ENGLISH, "skipped": "below_threshold"}


def test_dictation_non_string_text_is_not_a_500():
    out = asyncio.run(_FakeDictation().api_cleanup(_Req({"text": 12345})))
    assert out["cleaned"] == "12345"


# ── hands-free ──────────────────────────────────────────────────────────────

handsfree = _load("handsfree_app_under_test", "apps/public/standard/hands-free/app.py")


class _FakeHandsFree(handsfree.HandsFreeApp if hasattr(handsfree, "HandsFreeApp") else object):
    def __init__(self, threshold=None):  # bypass BaseApp.__init__
        self._threshold_cfg = threshold

    def app_config(self, key, default=None):
        if key == "cleanup_threshold_words" and self._threshold_cfg is not None:
            return self._threshold_cfg
        return default

    think = staticmethod(_polish)


def test_handsfree_class_found():
    assert hasattr(handsfree, "HandsFreeApp"), "hands-free app class renamed; update this test"


def test_handsfree_polishes_a_long_chinese_sentence():
    out = asyncio.run(_FakeHandsFree().api_cleanup(_Req({"text": CJK_SENTENCE})))
    assert "skipped" not in out, out
    assert out["cleaned"] == CJK_SENTENCE + "。"


def test_handsfree_bad_threshold_config_falls_back():
    out = asyncio.run(_FakeHandsFree(threshold="abc").api_cleanup(_Req({"text": SHORT_ENGLISH})))
    assert out["skipped"] == "below_threshold"


# ── browser overlays ────────────────────────────────────────────────────────

def _code(rel):
    """The file with comments removed, so a commented-out line cannot satisfy a pin.
    (Naive about `//` inside strings; neither overlay has one on these lines.)"""
    s = (REPO / rel).read_text(encoding="utf-8")
    s = re.sub(r"/\*.*?\*/", "", s, flags=re.S)
    return re.sub(r"(?m)//.*$", "", s)


def test_dictate_overlay_thresholds_use_count_words():
    s = _code("emptyos/web/static/eos-dictate.js")
    compares = re.findall(r"[^\n]*>\s*threshold[^\n]*", s)
    assert len(compares) == 2, compares
    for line in compares:
        assert re.search(r"if \(EOS\.countWords\((?:text|raw)\) > threshold\)", line), line


def test_handsfree_overlay_threshold_uses_count_words():
    s = _code("emptyos/web/static/eos-hands-free.js")
    assert re.findall(r"[^\n]*>\s*threshold[^\n]*", s) == ["        if (wc > threshold) {"]
    # Every write to `wc` is the shared counter.
    assert re.findall(r"\bwc\s*=[^=][^\n]*", s) == ["wc = EOS.countWords(text);"]
