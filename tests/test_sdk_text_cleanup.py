"""Unit tests for emptyos.sdk.text_cleanup — pure, no daemon.

clean_dictation takes a think_fn closure, so we exercise every branch with a
fake think_fn (no model, no kernel). Run: python -m pytest tests/test_sdk_text_cleanup.py
"""

import asyncio

from emptyos.sdk.text_cleanup import CLEANUP_PROMPT, build_cleanup_system, clean_dictation


def _run(coro):
    return asyncio.run(coro)


def test_empty_returns_empty_without_calling_model():
    called = {"n": 0}

    async def fake(text, *, system="", domain="", temperature=0):
        called["n"] += 1
        return "SHOULD NOT RUN"

    assert _run(clean_dictation(fake, "   ")) == ""
    assert called["n"] == 0


def test_passthrough_strips_whitespace():
    async def fake(text, *, system="", domain="", temperature=0):
        return "  Cleaned up.  "

    assert _run(clean_dictation(fake, "raw text here")) == "Cleaned up."


def test_quote_wrapped_reply_unwrapped():
    async def fake(text, *, system="", domain="", temperature=0):
        return '"Quoted reply."'

    assert _run(clean_dictation(fake, "x")) == "Quoted reply."


def test_empty_model_reply_falls_back_to_input():
    async def fake(text, *, system="", domain="", temperature=0):
        return "   "

    assert _run(clean_dictation(fake, "keep me")) == "keep me"


def test_model_raise_falls_back_to_input():
    async def fake(text, *, system="", domain="", temperature=0):
        raise RuntimeError("model exploded")

    assert _run(clean_dictation(fake, "keep me")) == "keep me"


def test_vocabulary_injected_into_system_prompt():
    captured = {}

    async def fake(text, *, system="", domain="", temperature=0):
        captured["system"] = system
        return "ok"

    _run(clean_dictation(fake, "mention CAB-700502 and HDD", vocabulary="CAB-700502, HDD"))
    assert "CAB-700502" in captured["system"]
    assert "HDD" in captured["system"]


def test_think_fn_called_with_text_domain_temperature():
    captured = {}

    async def fake(text, *, system="", domain="", temperature=0):
        captured.update(text=text, domain=domain, temperature=temperature)
        return "ok"

    _run(clean_dictation(fake, "hello world"))
    assert captured["text"] == "hello world"
    assert captured["domain"] == "text"
    assert captured["temperature"] == 0.2


def test_build_cleanup_system_no_vocab_is_base_prompt():
    assert build_cleanup_system("") == CLEANUP_PROMPT
    assert build_cleanup_system("   ") == CLEANUP_PROMPT


def test_build_cleanup_system_with_vocab_extends_base():
    s = build_cleanup_system("Foo,\nBar")
    assert s.startswith(CLEANUP_PROMPT)
    assert "Foo" in s and "Bar" in s
    assert "PRESERVE" in s


# ── count_words — the polish threshold ──────────────────────────────────────
# Same table as tests/js/eos_count_words.test.mjs (the browser mirror,
# EOS.countWords). Whitespace-splitting counted a spoken Chinese sentence as one
# word, so it never reached the polish step.
from emptyos.sdk.text_cleanup import count_words  # noqa: E402

COUNT_CASES = [
    ("", 0),
    ("   ", 0),
    ("add milk to the list", 5),
    ("今天天气很好", 6),
    ("明天下午三点开会", 8),
    ("call 张伟 tomorrow", 4),
    ("これはテストです", 8),
    ("오늘 날씨가 좋다", 3),
    ("CAB-700502 is late", 3),
    # CJK touching Latin / digits with no space (a CJK char must split, not glue).
    ("明天meeting改到3点", 7),
    # Full-width punctuation between ideographs is not a word.
    ("好的，明天见。", 5),
    (" — ", 0),
    # The two outer ranges: Extension A (U+3400) and compatibility ideographs (U+F900).
    ("㐀豈", 2),
]


def test_count_words_table():
    for text, want in COUNT_CASES:
        assert count_words(text) == want, text


def test_count_words_none_is_zero():
    assert count_words(None) == 0  # type: ignore[arg-type]


def test_long_chinese_sentence_clears_default_threshold():
    assert count_words("我想把这个会议改到下周三上午十点") > 8


# ── Non-English transcripts (2026-11-05) ────────────────────────────────────
# Counting CJK characters means Chinese/Japanese transcripts now reach the
# polish call, so the prompt must say not to translate or answer them, and a
# reply in another script must never replace the user's words.


def test_prompt_forbids_translating_and_answering():
    assert "Do NOT translate" in CLEANUP_PROMPT
    assert "Do NOT answer it" in CLEANUP_PROMPT


def _reply(text):
    async def think(_t, **_k):
        return text
    return think


def test_cjk_in_english_out_keeps_the_original():
    out = asyncio.run(clean_dictation(_reply("Write an email to Zhang Wei."), "帮我写一封邮件给张伟"))
    assert out == "帮我写一封邮件给张伟"


def test_english_in_cjk_out_keeps_the_original():
    out = asyncio.run(clean_dictation(_reply("明天开会"), "meeting tomorrow at ten"))
    assert out == "meeting tomorrow at ten"


def test_spoken_chinese_digits_may_become_numerals():
    out = asyncio.run(clean_dictation(_reply("12345678910"), "一二三四五六七八九十"))
    assert out == "12345678910"


def test_cjk_polish_in_the_same_script_is_used():
    out = asyncio.run(clean_dictation(_reply("帮我写一封邮件给张伟。"), "帮我写一封邮件给张伟"))
    assert out == "帮我写一封邮件给张伟。"
