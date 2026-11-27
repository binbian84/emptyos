"""Pin FRONTEND-DESIGN-LANGUAGE §5 "never animate width" across app pages.

The 2026-09-12 audit fixed the shared `.eos-bar-fill { transition:width 0.5s }`
(pinned by `test_unit_eos_components_design_language.py`), but tracked app
pages still carried their own copies. The 2026-10-04 audit removed them: bars
rebuilt through `innerHTML` never animated anyway (no transition fires on first
paint), bars updated in place now snap as `.eos-bar-fill` does, and the three
where the motion carried meaning (gesture's per-frame confidence bars,
soundcheck's answer countdown) became `transform: scaleX` transitions.

No brand-island exemption: §12 keeps "Motion is still a whisper —
transform/opacity only" locked on islands, and `eos-ui: exempt` opts a page out
of the shared *bundle*, not out of the design language.

`transition: all` is the same §5 class — it animates whatever geometry a
hover rule happens to change. The 2026-11-05 audit replaced all 65 tracked
uses with the shared bundle's explicit list (background, color, border-color,
box-shadow, transform, opacity), so it is pinned here too, as is the
shorthand that names no property (`transition: .2s` leaves
`transition-property` at its initial `all`). height/top/left named directly
are still a separate pass. Out of reach: a property hidden behind a custom
property (`transition: var(--t)`) and JS forms other than `.style.transition =`
(`Object.assign(el.style, …)`, `style.setProperty('transition', …)`).
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from scanner_lib import page_files  # noqa: E402

# CSS: the property (optionally vendor-prefixed, never a `--custom-` name)
# whose value — up to `;`/`}`, across lines — names `width` (not max-/min-)
# or `all`.
CSS_WIDTH = re.compile(
    r"(?<![\w-])(?:-webkit-|-moz-)?transition(?:-property)?\s*:[^;}\"'`]*?(?<![\w-])(?:width|all)\b",
    re.I,
)
# JS: `el.style.transition = 'width ' + ms + 'ms'` / `.transitionProperty = 'width'`.
# A shorthand list item made only of timings (durations, easings) names no
# property, so `transition-property` keeps its initial value — `all`:
# `transition: .2s ease`, `transition: ease .2s`, `opacity .2s, .3s`. A
# property may follow the duration (`.2s opacity` is valid and named), and a
# zero duration animates nothing.
TRANSITION_DECL = re.compile(
    r"(?<![\w-])(?:-webkit-|-moz-)?transition\s*:\s*([^;}\"'`]+)", re.I)
_DURATION = re.compile(r"^(\d*\.?\d+)(m?s)$", re.I)
_EASING = re.compile(r"^(?:ease(?:-in-out|-in|-out)?|linear|step-start|step-end"
                     r"|(?:cubic-bezier|steps)\([^)]*\))$", re.I)


def _implicit_all(value: str) -> bool:
    """True when some list item is timings only, with a non-zero duration."""
    for item in re.split(r",(?![^(]*\))", value):
        toks = re.findall(r"[\w.-]+\([^)]*\)|[^\s]+", item.strip())
        if not toks or not all(_DURATION.match(t) or _EASING.match(t) for t in toks):
            continue
        if any(float(m.group(1)) > 0 for t in toks if (m := _DURATION.match(t))):
            return True
    return False
JS_WIDTH = re.compile(
    r"\.style\.(?:webkit)?transition(?:property)?\s*=\s*[^;\n]*?(?<![\w-])(?:width|all)\b",
    re.I,
)
SKIP = ("/personal/", "/_retired/", "/legacy/", ".legacy.", "/dist/")


def _strip_comments(text: str) -> str:
    # CSS block comments only (`//` would eat `https://`); keep newlines so
    # reported line numbers stay real.
    return re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), text, flags=re.S)


def scan_text(text: str) -> list[int]:
    """Line numbers where a width transition starts."""
    src = _strip_comments(text)
    hits = {src.count("\n", 0, m.start()) + 1
            for rx in (CSS_WIDTH, JS_WIDTH) for m in rx.finditer(src)}
    hits |= {src.count("\n", 0, m.start()) + 1
             for m in TRANSITION_DECL.finditer(src) if _implicit_all(m.group(1))}
    return sorted(hits)


def _tracked_pages() -> list[Path]:
    out = subprocess.run(["git", "ls-files", "apps"], cwd=ROOT, capture_output=True, text=True)
    tracked = set(out.stdout.splitlines())
    pages = page_files(ROOT, suffixes=(".html", ".js", ".css"))
    return [p for p in pages
            if p.relative_to(ROOT).as_posix() in tracked
            and not any(s in p.as_posix() for s in SKIP)]


def test_no_tracked_app_page_animates_width():
    pages = _tracked_pages()
    # Vacuity guard: an empty walk passes every assertion below. The public
    # snapshot ships fewer pages (158 at v0.8.1) than the private tree.
    from helpers import public_snapshot
    floor = 100 if public_snapshot() else 200
    assert len(pages) > floor, f"walked only {len(pages)} page files"
    offenders = []
    for p in pages:
        for line in scan_text(p.read_text(encoding="utf-8", errors="replace")):
            offenders.append(f"{p.relative_to(ROOT).as_posix()}:{line}")
    assert not offenders, (
        "§5 forbids animating width (and `transition: all`, which animates it "
        "whenever a hover rule changes geometry) — drop the transition, name "
        "the paint properties, or animate transform: scaleX: "
        + ", ".join(offenders))


def test_scan_catches_each_width_shape():
    assert scan_text(".fill { height:100%; transition:width 0.5s }") == [1]
    assert scan_text(".fill { transition: opacity .2s, width .3s ease }") == [1]
    assert scan_text(".fill { transition-property: width; }") == [1]
    assert scan_text(".fill { -webkit-transition: width .3s }") == [1]
    assert scan_text(".fill { TRANSITION: WIDTH .3s }") == [1]
    assert scan_text(".fill {\n  transition:\n    width .3s;\n}") == [2]
    assert scan_text('<div style="width:40%;transition:width .4s ease"></div>') == [1]
    assert scan_text("bar.style.transition = 'width ' + ms + 'ms linear';") == [1]
    assert scan_text("el.style.transitionProperty = 'width';") == [1]


def test_scan_catches_transition_all():
    assert scan_text(".btn { transition:all 0.15s }") == [1]
    assert scan_text(".btn { transition: opacity .2s, all .3s ease }") == [1]
    assert scan_text(".btn { transition-property: all; }") == [1]
    assert scan_text('<a style="transition:all .2s">') == [1]
    assert scan_text("el.style.transition = 'all .2s';") == [1]
    # No property named → transition-property stays at its initial `all`.
    assert scan_text(".slider { transition: 0.2s; }") == [1]
    assert scan_text(".toast { transition: .16s ease; }") == [1]
    assert scan_text(".toast { -webkit-transition: 200ms linear }") == [1]
    assert scan_text(".toast { transition: ease .2s; }") == [1]
    assert scan_text(".x { transition: opacity .2s, .3s; }") == [1]
    assert scan_text(".x { transition: .2s cubic-bezier(0.4,0,0.2,1); }") == [1]


def test_scan_spares_legal_transitions():
    assert scan_text(".fill { transition: transform .25s ease-out }") == []
    assert scan_text(".panel { transition: max-width .2s, min-width .2s }") == []
    assert scan_text("/* transition: width 0.5s was here */ .fill { height:100% }") == []
    assert scan_text(":root { --bar-transition: width .3s }") == []
    assert scan_text("bar.style.transition = 'transform ' + ms + 'ms'; bar.style.width = '0%';") == []
    # The value stops at `;` — a later width declaration is not the transition's.
    assert scan_text(".fill { transition: opacity .2s; width: 40% }") == []
    # A property after the duration is named; a zero duration animates nothing.
    assert scan_text(".x { transition: .2s opacity; }") == []
    assert scan_text(".x { transition: 0s; }") == []
    assert scan_text(".x { transition: transform .3s cubic-bezier(0.4,0,0.2,1); }") == []
    # `all` only as the whole word, never inside another identifier.
    assert scan_text(".x { transition: background .15s, color .15s, box-shadow .15s }") == []
    assert scan_text(".x { transition: opacity .2s, overall-glow .2s }") == []


def test_brand_island_is_not_exempt():
    # §12: motion rules stay locked on islands; eos-ui: exempt is a bundle opt-out.
    page = ("<!-- eos-ui: exempt — full-bleed canvas -->\n"
            ":root { --p-bg:#000; --p-ink:#fff; --p-rule:#333 }\n"
            ".fill { transition:width .3s }")
    assert scan_text(page) == [3]
