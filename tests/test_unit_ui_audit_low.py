"""Low findings of the 2026-11-28 UI audit that need no daemon.

The sign-in page's palette, the translate flag that lets a page say its English
is a fallback, the dark themes' colour scheme, and the readability scan's theme
list.
"""
from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from emptyos.sdk import theme_tokens
from emptyos.web.routes_auth import register_auth
from helpers import requires_dep

ROOT = Path(__file__).resolve().parent.parent
CSS = theme_tokens.load()
THEMES = theme_tokens.parse_themes(CSS)
DARK = {"void-dark", "warm-dark", "nord", "forest", "deep-sea", "vino"}


# --- sign-in page ---------------------------------------------------------------

def _login_html(demo: bool = False) -> str:
    config = SimpleNamespace(auth_token="t" * 32, login_password="pw", demo_enabled=demo,
                             get=lambda key, default=None: default)
    kernel = SimpleNamespace(config=config, apps=SimpleNamespace(manifests={}),
                             services=SimpleNamespace(get_optional=lambda name: None))
    server = FastAPI()
    register_auth(server, kernel)
    res = TestClient(server).get("/login")
    assert res.status_code == 200
    return res.text


def _rule(html: str, selector: str) -> str:
    """The declarations of the first rule whose selector is exactly ``selector``."""
    m = re.search(r"(?:^|[}\n])" + re.escape(selector) + r"\{([^}]*)\}", html)
    assert m, f"no `{selector}{{...}}` rule on the page"
    return m.group(1)


def test_the_sign_in_page_opens_in_the_product_default_theme():
    html = _login_html()
    root = _rule(html, ":root")
    eos = {**theme_tokens.parse_root(theme_tokens.load()), **THEMES["eos"]}
    for token in ("bg", "bg-card", "accent", "accent-ink", "text"):
        assert f"--{token}:{eos[token]}" in root, f"--{token} is not the eos value"
    assert "color-scheme:light" in root


def test_its_controls_paint_from_tokens_not_a_palette_of_their_own():
    """It used to be a hand-picked dark page with a green button (#238636)."""
    html = _login_html()
    assert "background:var(--accent)" in _rule(html, "button")
    assert "color:var(--accent-ink)" in _rule(html, "button")
    assert "background:var(--bg)" in _rule(html, "body")
    assert "background:var(--bg-card)" in _rule(html, ".box")
    style = html.split("<style>", 1)[1].split("</style>", 1)[0]
    # Every literal colour on the page lives in the theme token blocks, which are
    # injected as the one line that opens with `:root{`.
    blocks = [line for line in style.splitlines() if line.startswith(":root{")]
    assert len(blocks) == 1 and ".theme-void-dark{" in blocks[0]
    rules = "\n".join(line for line in style.splitlines() if not line.startswith(":root{"))
    leftovers = re.findall(r"(?<![-\w])#[0-9a-fA-F]{3,8}\b|\b(?:rgb|hsl)a?\(", rules)
    assert leftovers == [], f"literal colours outside the theme blocks: {leftovers}"


def test_controls_are_tap_sized_and_miniature_keeps_its_16px_inputs():
    """docs/FRONTEND-DESIGN-LANGUAGE.md: tap targets of at least 44px on a phone."""
    html = _login_html()
    assert "min-height:44px" in _rule(html, "input")
    assert "min-height:44px" in _rule(html, "button")
    assert "font-size:16px" in _rule(html, ".theme-miniature input")


@pytest.mark.parametrize("tid", sorted(t for t in THEMES if t != "eos"))
def test_each_theme_the_browser_chose_has_a_block(tid):
    html = _login_html()
    block = _rule(html, f".theme-{tid}")
    for token, value in THEMES[tid].items():
        assert f"--{token}:{value}" in block, f".theme-{tid} is missing --{token}"
    assert f"color-scheme:{'dark' if tid in DARK else 'light'}" in block


@pytest.mark.skipif(not shutil.which("node"), reason="needs node to run the page's script")
@pytest.mark.parametrize("stored, added", [
    ("void-dark", ["theme-void-dark"]),
    ("miniature", ["theme-miniature"]),
    (None, []),
    ("", []),
    ('x" onload="alert(1)', []),
    ("Void-Dark", []),
])
def test_the_stored_theme_is_applied_before_paint(stored, added):
    """Runs the head script itself against a fake localStorage and classList."""
    head = _login_html().split("<style>", 1)[0]
    script = re.search(r"<script>(.*?)</script>", head, re.S).group(1)
    harness = (
        "const added = [];"
        f"const localStorage = {{getItem: k => k === 'eos-theme' ? {json.dumps(stored)} : null}};"
        "const document = {documentElement: {classList: {add: c => added.push(c)}}};"
        + script + ";process.stdout.write(JSON.stringify(added));"
    )
    out = subprocess.run(["node", "-e", harness], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout) == added


def test_the_public_demo_hint_still_renders():
    assert 'class="demo-hint"' in _login_html(demo=True)


def _scheme(tid, css):
    return theme_tokens.theme_schemes(css).get(tid, "light")


@pytest.mark.parametrize("tid", sorted(THEMES))
def test_the_scheme_is_read_from_theme_css(tid):
    assert theme_tokens.theme_schemes(CSS)[tid] == ("dark" if tid in DARK else "light")


def test_the_scheme_reader_stays_inside_its_block():
    css = (".theme-a {\n  --bg: #000;\n}\n.theme-a body {\n  color-scheme: dark;\n}\n"
           ".theme-b {\n  color-scheme: dark;  /* why */\n}\n")
    assert _scheme("a", css) == "light", "a later `.theme-a body` rule is not the theme block"
    assert _scheme("b", css) == "dark"
    assert _scheme("missing", css) == "light"
    # A theme split over two blocks is dark if either block says so, in either order.
    dark_first = ".theme-c {\n  color-scheme: dark;\n}\n.theme-c {\n  --bg: #000;\n}\n"
    dark_last = ".theme-c {\n  --bg: #000;\n}\n.theme-c {\n  color-scheme: dark;\n}\n"
    assert _scheme("c", dark_first) == "dark"
    assert _scheme("c", dark_last) == "dark"
    # A theme class nested in an @media rule is not the theme's own block.
    nested = ".theme-d {\n  --bg: #fff;\n}\n@media (prefers-contrast: more) {\n  .theme-d { color-scheme: dark; }\n}\n"
    assert _scheme("d", nested) == "light"


@pytest.mark.parametrize("colour, lum", [
    ("#ffffff", 1.0), ("#fff", 1.0), ("#000000", 0.0), ("rgb(255, 255, 255)", 1.0),
    ("#777777", 0.1845), ("#757575", 0.1779), ("#ede9e3", 0.8183),
])
def test_relative_luminance_is_wcag(colour, lum):
    """Reference values: WCAG 2.x formula, 0.03928 knee (#777 is the usual worked example)."""
    assert theme_tokens.relative_luminance(colour) == pytest.approx(lum, abs=0.0005)


@pytest.mark.parametrize("colour", ["var(--bg)", "white", "hsl(0 0% 100%)", "#ffff", "#ggg", ""])
def test_relative_luminance_refuses_what_it_cannot_read(colour):
    assert theme_tokens.relative_luminance(colour) is None


# --- theme.css: native controls follow a dark theme ------------------------------

def _theme_block(css: str, tid: str) -> str:
    m = re.search(r"\.theme-" + re.escape(tid) + r"\s*\{(.*?)\n\}", css, re.S)
    assert m, f".theme-{tid} block not found"
    return m.group(1)


@pytest.mark.parametrize("tid", sorted(THEMES))
def test_a_dark_theme_tells_the_browser_it_is_dark(tid):
    """Scrollbars, date pickers and autofill stayed light on the six dark themes."""
    block = _theme_block(theme_tokens.load(), tid)
    has = re.search(r"color-scheme:\s*dark", block) is not None
    assert has == (tid in DARK), f".theme-{tid}: color-scheme dark={has}, expected {tid in DARK}"


# --- translate: say when the English is a fallback ------------------------------

class _Cap:
    def __init__(self, value=None, raises=False):
        self.value, self.raises, self.calls = value, raises, 0

    async def execute(self, **kw):
        self.calls += 1
        if self.raises:
            raise RuntimeError("no translate provider")
        return SimpleNamespace(value=self.value(kw["texts"]) if callable(self.value) else self.value)


def _kernel(tmp_path, cap):
    return SimpleNamespace(config=SimpleNamespace(data_dir=tmp_path), capability=lambda name: cap)


@pytest.mark.parametrize("cap", [_Cap(raises=True), _Cap(value=None), _Cap(value=["only one"])],
                         ids=["raises", "no-value", "wrong-length"])
def test_a_failed_translation_is_reported(tmp_path, cap):
    from emptyos.sdk.i18n import translate_cached
    status: dict = {}
    out = asyncio.run(translate_cached(_kernel(tmp_path, cap), "zh", ["Save", "Open"], status=status))
    assert cap.calls == 1
    assert out == {"Save": "Save", "Open": "Open"}, "the English is still returned"
    assert status.get("unavailable") is True


def test_a_working_translation_is_not_reported(tmp_path):
    from emptyos.sdk.i18n import translate_cached
    status: dict = {}
    cap = _Cap(value=lambda texts: ["译" + t for t in texts])
    out = asyncio.run(translate_cached(_kernel(tmp_path, cap), "zh", ["Save"], status=status))
    assert out == {"Save": "译Save"}
    assert "unavailable" not in status
    # Cached now: a second call asks nothing and reports nothing.
    status2: dict = {}
    asyncio.run(translate_cached(_kernel(tmp_path, cap), "zh", ["Save"], status=status2))
    assert cap.calls == 1 and "unavailable" not in status2


def test_the_status_argument_is_optional(tmp_path):
    from emptyos.sdk.i18n import translate_cached
    assert asyncio.run(translate_cached(_kernel(tmp_path, _Cap(raises=True)), "zh", ["Save"])) == {"Save": "Save"}


def test_a_reply_with_no_usable_string_is_reported(tmp_path):
    """The right length with every entry empty is as untranslated as no reply."""
    from emptyos.sdk.i18n import translate_cached
    status: dict = {}
    cap = _Cap(value=lambda texts: ["" for _ in texts])
    out = asyncio.run(translate_cached(_kernel(tmp_path, cap), "zh", ["Save", "Open"], status=status))
    assert out == {"Save": "Save", "Open": "Open"}
    assert status.get("unavailable") is True


@pytest.mark.parametrize("works", [False, True])
def test_the_batch_route_passes_the_flag_on(tmp_path, works):
    """Through the real translate_cached, with a provider that fails or answers."""
    from emptyos.web.routes_sdk import register_sdk_routes
    cap = _Cap(value=lambda texts: ["译" + t for t in texts]) if works else _Cap(raises=True)
    kernel = SimpleNamespace(config=SimpleNamespace(data_dir=tmp_path), capability=lambda name: cap, settings=None)
    server = FastAPI()
    register_sdk_routes(server, kernel)
    body = TestClient(server).post("/api/i18n/batch", json={"lang": "zh", "strings": ["Save"]}).json()
    expected = {"Save": "译Save"} if works else {"Save": "Save"}
    assert body == {"translations": expected, "unavailable": not works}


# --- the readability scan covers every theme ------------------------------------

@requires_dep("playwright")
def test_the_readability_scan_lists_every_theme():
    sys.path.insert(0, str(ROOT / "scripts"))
    import check_readability
    assert check_readability.THEMES == list(THEMES)
    assert "miniature" in check_readability.THEMES
