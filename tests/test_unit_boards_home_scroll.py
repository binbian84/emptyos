"""The boards home list is its own scroller inside the fixed-height shell.

`.app-shell` is `height: calc(100dvh - nav); overflow: hidden`, a flex column.
Until 2026-11-05 `.boards-home` had no scroll of its own, so on a tree with
many boards everything past the first screen was clipped and unreachable
(the rendered affordance audit measured 4305px of content in an 808px box).
"""
from __future__ import annotations

import re
from pathlib import Path

CSS = Path(__file__).resolve().parents[1] / "apps/public/standard/boards/pages/style.css"


def _rule(selector: str) -> str:
    css = re.sub(r"/\*.*?\*/", "", CSS.read_text(encoding="utf-8"), flags=re.S)
    m = re.search(r"(?:^|\})\s*" + re.escape(selector) + r"\s*\{([^}]*)\}", css)
    assert m, f"{selector} rule missing"
    return m.group(1)


def test_shell_still_clips_so_the_home_must_scroll():
    shell = _rule(".app-shell")
    assert re.search(r"overflow\s*:\s*hidden", shell), "premise changed: re-check the height chain"


def test_boards_home_scrolls_inside_the_shell():
    home = _rule(".boards-home")
    assert re.search(r"overflow-y\s*:\s*(auto|scroll)", home), home
    # A flex child defaults to min-height:auto and would grow past the shell
    # instead of scrolling inside it.
    assert re.search(r"min-height\s*:\s*0", home), home
