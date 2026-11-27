"""Generate the Android client's colour resources from the web theme.

The web theme (``emptyos/web/static/theme.css``) is the one place colours are chosen. The
Android client follows the system's light/dark setting with two of its themes: ``eos`` in the
light and ``void-dark`` in the dark. This script writes them as Android resources, so a colour
changed on the web changes on the phone at the next build instead of drifting.

    python scripts/generate_android_tokens.py           # write the two colors.xml files
    python scripts/generate_android_tokens.py --check   # exit 1 if they are out of date

Android views here need opaque colours, so a translucent web colour (``rgba(...)``) is
flattened over the theme's own page background.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
THEME_CSS = ROOT / "emptyos" / "web" / "static" / "theme.css"
RES = ROOT / "clients" / "android" / "app" / "src" / "main" / "res"

# Which web theme each Android resource folder takes its colours from.
THEMES = {"values": "eos", "values-night": "void-dark"}

# Web token -> Android colour name. Every theme must define every one of these.
TOKENS = {
    "bg": "eos_bg",
    "bg-surface": "eos_bg_surface",
    "bg-card": "eos_bg_card",
    "bg-input": "eos_bg_input",
    "text": "eos_text",
    "text-heading": "eos_text_heading",
    "text-secondary": "eos_text_secondary",
    "text-muted": "eos_text_muted",
    "border": "eos_border",
    "border-strong": "eos_border_strong",
    "accent": "eos_accent",
    "accent-ink": "eos_accent_ink",
    "success": "eos_success",
    "warning": "eos_warning",
    "danger": "eos_danger",
    "info": "eos_info",
}

_HEX = re.compile(r"^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
_RGBA = re.compile(r"^rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*(?:,\s*([0-9.]+)\s*)?\)$")


class TokenError(ValueError):
    """The theme file does not say what this script needs, in a form it can read."""


def theme_block(css: str, theme: str) -> dict[str, str]:
    """The ``--name: value`` declarations of ``.theme-<theme> { ... }``, comments removed."""
    name = re.escape(".theme-" + theme)
    plain = re.sub(r"/\*.*?\*/", lambda found: re.sub(r"[^\n]", " ", found.group(0)), css, flags=re.S)
    # Every rule whose selector names this theme and which sets a colour this script reads.
    # More than one, or one shared with another selector, would mean a value set somewhere
    # this script does not look, so it is refused instead of half-read.
    setting = []
    for rule in re.finditer(r"^([^{}\n]*" + name + r"(?![\w-])[^{}\n]*)\{([^{}]*)\}", plain, re.M):
        if any(re.search(r"--" + re.escape(token) + r"\s*:", rule.group(2)) for token in TOKENS):
            setting.append(rule.group(1).strip())
    if not setting:
        raise TokenError(f"theme.css has no .theme-{theme} block")
    if setting != [f".theme-{theme}"]:
        raise TokenError(f".theme-{theme} colours are set in more than one place or with another selector: {setting}")
    match = re.search(r"^" + name + r"\s*\{(.*?)^\}", css, re.S | re.M)
    body = re.sub(r"/\*.*?\*/", "", match.group(1), flags=re.S)
    out: dict[str, str] = {}
    for name, value in re.findall(r"--([a-z0-9-]+)\s*:\s*([^;]+);", body):
        out[name] = value.strip()
    return out


def _channels(value: str) -> tuple[int, int, int, float]:
    """A CSS colour as (r, g, b, alpha). Only the two forms the theme file uses for these tokens."""
    hexed = _HEX.match(value)
    if hexed:
        digits = hexed.group(1)
        if len(digits) == 3:
            digits = "".join(ch * 2 for ch in digits)
        return int(digits[0:2], 16), int(digits[2:4], 16), int(digits[4:6], 16), 1.0
    rgba = _RGBA.match(value)
    if rgba:
        r, g, b = (int(rgba.group(i)) for i in (1, 2, 3))
        alpha = float(rgba.group(4)) if rgba.group(4) is not None else 1.0
        if max(r, g, b) > 255 or not 0.0 <= alpha <= 1.0:
            raise TokenError(f"colour out of range: {value}")
        return r, g, b, alpha
    raise TokenError(f"not a colour this script can read: {value!r}")


def opaque(value: str, background: str) -> str:
    """``value`` as ``#rrggbb``, flattened over ``background`` when it is translucent."""
    r, g, b, alpha = _channels(value)
    if alpha < 1.0:
        br, bg_, bb, back_alpha = _channels(background)
        if back_alpha < 1.0:
            raise TokenError(f"the page background must be opaque, got {background!r}")
        r, g, b = (round(alpha * top + (1 - alpha) * under) for top, under in ((r, br), (g, bg_), (b, bb)))
    return f"#{r:02x}{g:02x}{b:02x}"


def colours_for(css: str, theme: str) -> dict[str, str]:
    """Android colour name -> ``#rrggbb`` for one web theme."""
    declared = theme_block(css, theme)
    missing = [token for token in TOKENS if token not in declared]
    if missing:
        raise TokenError(f".theme-{theme} does not define: {', '.join('--' + m for m in missing)}")
    background = declared["bg"]
    return {android: opaque(declared[token], background) for token, android in TOKENS.items()}


def render(theme: str, colours: dict[str, str]) -> str:
    lines = [
        '<?xml version="1.0" encoding="utf-8"?>',
        "<!-- Generated by scripts/generate_android_tokens.py from the web theme",
        f'     ".theme-{theme}" in emptyos/web/static/theme.css. Do not edit: change the theme',
        "     and run the script. -->",
        "<resources>",
    ]
    lines += [f'    <color name="{name}">{value}</color>' for name, value in colours.items()]
    lines += ["</resources>", ""]
    return "\n".join(lines)


def outputs(css: str) -> dict[Path, str]:
    return {RES / folder / "colors.xml": render(theme, colours_for(css, theme)) for folder, theme in THEMES.items()}


def stale(css: str) -> list[Path]:
    """The generated files whose content on disk is not what the theme file gives now."""
    out = []
    for path, text in outputs(css).items():
        on_disk = path.read_text(encoding="utf-8").replace("\r\n", "\n") if path.is_file() else None
        if on_disk != text:
            out.append(path)
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--check", action="store_true", help="report drift instead of writing")
    args = parser.parse_args(argv)
    try:
        css = THEME_CSS.read_text(encoding="utf-8")
        if args.check:
            behind = stale(css)
            for path in behind:
                print(f"out of date: {path.relative_to(ROOT).as_posix()}")
            if behind:
                print("run: python scripts/generate_android_tokens.py")
            return 1 if behind else 0
        for path, text in outputs(css).items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="\n")
            print(f"wrote {path.relative_to(ROOT).as_posix()}")
        return 0
    except TokenError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
