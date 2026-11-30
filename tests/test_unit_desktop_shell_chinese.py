"""The desktop shell's Chinese check: Quick's draft through the IME broker.

Daemon-free and GUI-free, like ``test_unit_desktop_shell.py``. Control
characters are built with ``chr()`` so no escape layer can change them.
"""

from __future__ import annotations

import subprocess
import sys
import types
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "products"))

from _shared import shell as sh  # noqa: E402
from _shared import shell_core as sc  # noqa: E402

BEL, LS, NL, TAB, CR = chr(7), chr(0x2028), chr(10), chr(9), chr(13)
TEXT = "结果：接地电阻的侧量结果正常。"


def test_chinese_check_text_allows_paragraphs_but_not_other_controls():
    assert sc.ime_check_text("第一段。" + NL + "第二段。" + CR + NL + TAB + "第三段。")
    assert not sc.ime_check_text("a" + BEL + "b")
    assert not sc.ime_check_text("a" + LS + "b"), "a line separator is not a paragraph break the page sends"
    assert not sc.ime_check_text("   ")
    assert not sc.ime_check_text("字" * 4001)
    assert not sc.ime_check_text(None)


def test_the_guard_admits_one_checkable_string():
    assert sc.bridge_args("check_chinese", '["' + TEXT + '"]') == (TEXT,)
    assert sc.bridge_args("check_chinese", '["a' + chr(92) + 'u0007b"]') is None
    assert sc.bridge_args("check_chinese", "[42]") is None
    assert sc.bridge_args("check_chinese", '["a","b"]') is None
    assert "check_chinese" in sc.BRIDGE_NAMES


def test_only_the_quick_window_may_ask():
    raw = '["check_chinese", "[\\"' + TEXT + '\\"]", "abc123"]'
    quick_page = "http://127.0.0.1:9000/portal/?quick=1"
    assert sc.message_allowed(quick_page, raw, 9000, window_uid="quick", quick_uid="quick")
    assert not sc.message_allowed(quick_page, raw, 9000, window_uid="main", quick_uid="quick")
    # Like the other IME verbs: only Quick's own page, not any page the
    # quick window might have navigated to.
    for other in ("http://127.0.0.1:9000/portal/", "http://127.0.0.1:9000/task/"):
        assert not sc.message_allowed(other, raw, 9000, window_uid="quick", quick_uid="quick"), other


def test_chinese_findings_must_fit_the_text_they_answer():
    ok = ("8" + TAB + "9" + TAB + "侧" + TAB + "测" + NL).encode()
    assert sc.zh_findings(ok, TEXT) == [{"start": 8, "end": 9, "original": "侧", "replacement": "测"}]
    assert sc.zh_findings(b"", TEXT) == []
    # Offsets are UTF-16 units: a character outside the BMP before it counts two.
    wide = chr(0x1D465) + " " + TEXT
    assert sc.zh_findings(("11" + TAB + "12" + TAB + "侧" + TAB + "测" + NL).encode(), wide)[0]["start"] == 11
    for fields in (["9", "10", "侧", "测"],     # points at another character
                   ["8", "9", "侧", "测量"],    # more than one character
                   ["8", "99", "侧", "测"],     # past the end
                   ["x", "9", "侧", "测"],      # not a number
                   ["8", "9", "侧"]):           # too few fields
        assert sc.zh_findings((TAB.join(fields) + NL).encode(), TEXT) == [], fields
    for fields in (["8", "9", "侧", "侧"],      # no change
                   ["8", "9", "侧", BEL],       # not a character to write
                   ["8", "9", "侧", "a"]):      # not Chinese
        assert sc.zh_findings((TAB.join(fields) + NL).encode(), TEXT) == [], fields
    ok_line = TAB.join(["8", "9", "侧", "测"]) + NL
    assert sc.zh_findings((ok_line * 2).encode(), TEXT) == [], "the same span twice"
    early = TAB.join(["3", "4", "接", "街"]) + NL
    assert len(sc.zh_findings((early + ok_line).encode(), TEXT)) == 2
    assert sc.zh_findings((ok_line + early).encode(), TEXT) == [], "out of order"
    # A span that cuts a surrogate pair names no character, even as U+FFFD.
    astral = chr(0x1F600) + TEXT
    assert sc.zh_findings(TAB.join(["1", "2", chr(0xFFFD), "测"]).encode() + NL.encode(), astral) == []
    assert sc.zh_findings(("9" * 4400 + TAB + "9" + TAB + "侧" + TAB + "测" + NL).encode(), TEXT) == [],         "a huge offset is refused, not an int() error"
    bad_line = ("9" + TAB + "10" + TAB + "侧" + TAB + "测" + NL).encode()
    assert sc.zh_findings(ok + bad_line, TEXT) == [], "one bad line drops the whole answer"
    assert sc.zh_findings(b"\xff", TEXT) == []


def _shell():
    return sh.AttachShell(port=9000, start_path="/portal/", title="t", width=800, height=600,
                          log=lambda m: None, probe=lambda p: {"status": "ok"}, listening=lambda p: True)


def test_the_quick_window_is_handed_the_check_and_the_main_window_is_not():
    s = _shell()
    assert "check_chinese" in {f.__name__ for f in s.exposed("quick")}
    assert "check_chinese" not in {f.__name__ for f in s.exposed()}


@pytest.mark.skipif(sys.platform != "win32", reason="the broker is a Windows program")
def test_chinese_check_sends_the_draft_on_stdin_and_reads_the_findings(monkeypatch):
    s = _shell()
    seen = {}

    def fake_run(argv, **kw):
        seen.update(argv=argv, input=kw.get("input"), timeout=kw.get("timeout"),
                    flags=kw.get("creationflags"))
        return types.SimpleNamespace(stdout=("8" + TAB + "9" + TAB + "侧" + TAB + "测" + NL).encode())

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert s.check_chinese(TEXT) == [{"start": 8, "end": 9, "original": "侧", "replacement": "测"}]
    assert seen["argv"][1:] == ["--check-chinese"], "the text is not on the command line"
    assert seen["input"] == TEXT.encode("utf-8")
    assert seen["argv"][0].endswith("eos-ime-settings.exe")
    assert seen["timeout"] == 4, "a wedged broker must not hold the bridge thread"
    assert seen["flags"] & subprocess.CREATE_NO_WINDOW, "no console window flashes"
    seen.clear()
    assert s.check_chinese("a" + BEL + "b") == [] and not seen, "refused text never reaches the broker"

    def failing(argv, **kw):
        raise subprocess.TimeoutExpired(argv, 4)

    monkeypatch.setattr(subprocess, "run", failing)
    assert s.check_chinese(TEXT) == [], "no IME, or a slow one: no findings, no error"
