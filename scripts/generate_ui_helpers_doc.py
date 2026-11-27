#!/usr/bin/env python3
"""generate_ui_helpers_doc — the EOS_UI helper catalog, from the bundle itself.

`emptyos/web/static/eos-components.js` and three feature bundles define ~130
public `EOS_UI.*` helper functions in ~8k lines, and until 2026-11-10 there was
no list of them anywhere: the rules file names a dozen, `APP-DEVELOPMENT.md` a
dozen more, and the rest were discoverable only by reading the source. A library
nobody can browse gets reinvented beside itself, which is the drift the
design-system audit keeps finding.

The catalog is generated, never hand-written, so it cannot describe a helper
that no longer exists. It holds only facts that change when the bundle
changes — name, signature, the first sentence of the comment above the
definition — so `--check` stays green while apps adopt helpers. Adoption counts
move with every page edit, so they are printed by `--stats`, never committed.

Scope: functions defined directly on `EOS_UI` (members of the `EOS_UI = {...}`
literal, and `EOS_UI.x = function` assignments). Namespace objects such as
`EOS_UI.pwaInstall` are not listed. `tests/js/eos_ui_catalog.test.mjs` loads
the bundles in Node and checks this list against the functions `EOS_UI` really
has, so the parse cannot quietly lose helpers.

    python scripts/generate_ui_helpers_doc.py           # write docs/EOS-UI-HELPERS.md
    python scripts/generate_ui_helpers_doc.py --check   # exit 1 if out of date
    python scripts/generate_ui_helpers_doc.py --stats   # adoption per helper (stdout)
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
STATIC = REPO / "emptyos" / "web" / "static"
BUNDLE = STATIC / "eos-components.js"
OUT = REPO / "docs" / "EOS-UI-HELPERS.md"

#: `    name: function(args) {` — a member of the `EOS_UI = {...}` literal, at the
#: literal's own indent (4 spaces). Read only between the literal's opening and
#: closing lines (`_literal_span`); deeper indents are nested objects.
_MEMBER = re.compile(r"^    ([A-Za-z]\w*):\s*(async\s+)?function\s*\(([^)]*)\)")
#: `EOS_UI.name = function(args) {` — helpers attached after the literal closes.
_ASSIGN = re.compile(r"^\s*EOS_UI\.([A-Za-z]\w*)\s*=\s*(async\s+)?function\s*\(([^)]*)\)")
_COMMENT_LINE = re.compile(r"^\s*(//+|/\*+|\*+/?|\*/)")
_LITERAL_OPEN = re.compile(r"^(?:var|let|const)\s+EOS_UI\s*=\s*\{")


def _literal_span(lines: list[str]) -> tuple[int, int]:
    """Line range of the `EOS_UI = {...}` literal (start inclusive, end exclusive)."""
    start = next((i for i, ln in enumerate(lines) if _LITERAL_OPEN.match(ln)), None)
    if start is None:
        raise SystemExit(f"no `var EOS_UI = {{` literal in {BUNDLE} — the bundle moved")
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("};")), len(lines))
    return start, end


def _comment_above(lines: list[str], i: int, name: str = "") -> str:
    """The comment block ending on the line above `lines[i]`.

    A `/* ... */` block whose inner lines carry no leading `*` is read back to
    its opening `/*`, or `EOS_UI.store`'s prose reads as undocumented. When the
    block holds this helper's own echo (`// typesetMath(root) — ...`) below its
    first line, it starts there: a neighbour's comment running straight into
    this one (no blank line between) is not this helper's description.
    """
    block: list[str] = []
    j = i - 1
    if j >= 0 and lines[j].rstrip().endswith("*/"):
        while j >= 0:
            block.append(lines[j])
            if "/*" in lines[j]:
                j -= 1
                break
            j -= 1
    while j >= 0 and _COMMENT_LINE.match(lines[j]):
        block.append(lines[j])
        j -= 1
    block.reverse()
    if name:
        echo = re.compile(rf"^\s*(?://+|/\*+|\*+)\s*(?:EOS_UI\.)?{re.escape(name)}\s*\(")
        hits = [k for k, ln in enumerate(block) if echo.match(ln)]
        if hits and hits[-1] > 0:
            block = block[hits[-1]:]
    text = " ".join(
        re.sub(r"^\s*(//+|/\*+|\*+/?|\*/)\s?", "", ln).replace("*/", "").strip()
        for ln in block
    )
    return re.sub(r"\s+", " ", text).strip()


def _summary(name: str, comment: str) -> str:
    """First sentence, minus a leading echo of the signature."""
    if not comment:
        return ""
    # Section banners (`--- Stat Cards ---`, `── aiFormFill — x ─────`) open
    # many blocks; they name a section, not what the helper does. A banner
    # ends at its first run of 3+ rule characters, and its title may itself
    # contain a hyphen (`tool-permission`), so match lazily up to that run.
    comment = re.sub(r"^(?:[-─=]{2,}.*?[-─=]{3,}\s*)+", "", comment).strip()
    # An open-only banner (`--- Provenance chip — required on …`) has no
    # closing run; drop just its leading rule.
    comment = re.sub(r"^[-─=]{3,}\s*", "", comment)
    # `toast(msg, ok?) — does X` / `EOS_UI.x(opts) -> does X`: drop the echo.
    m = re.match(rf"(?:EOS_UI\.)?{re.escape(name)}\s*\(.*?\)\s*(?:[—–:>-]+\s*)?(.*)", comment)
    if m:
        comment = m.group(1)
    # A usage dump or an options list is not a description. Rather than guess
    # where the prose ends, call it undocumented: a wrong one-liner in a
    # catalog misleads, an honest gap is a worklist.
    if not comment or re.match(r"(?:Usage\b|opts\b|options\b|Returns\s*\{|\w+\s*[:=]|[\[{(])", comment):
        return ""
    # A sentence ends at . ! ? — but not inside "e.g." / "i.e.".
    first = re.split(r"(?<!e\.g\.)(?<!i\.e\.)(?<=[.!?])\s+", comment, maxsplit=1)[0]
    # Stop where a code sample starts: `Usage:`, or a colon introducing code.
    first = re.split(r"\s(?:Usage:|opts:)|:\s+(?=function\b|var\b|const\b|return\b)", first)[0].strip()
    first = first[:1].upper() + first[1:]
    if len(first) > 180:
        first = first[:177].rstrip() + "…"
    # Markdown table cell: escape the pipe, and keep `<tag>` text from
    # rendering as HTML (a cut-off `<div ...` would swallow the rest of the table).
    return first.replace("|", "\\|").replace("<", "&lt;").replace(">", "&gt;")


def _sources() -> list[Path]:
    """eos-components.js first, then every other TRACKED top-level bundle.

    Tracked only: the doc is tracked and CI regenerates it from a clean
    checkout, so a local untracked `.js` must not reach it
    (`.claude/rules/dev-gotchas.md`, the doc-generator row). Outside a git
    checkout every file counts.
    """
    rest = sorted(p for p in STATIC.glob("*.js") if p != BUNDLE and ".min." not in p.name)
    try:
        out = subprocess.run(
            ["git", "ls-files", "--", *(p.relative_to(REPO).as_posix() for p in rest)],
            cwd=REPO, capture_output=True, text=True, check=True,
        ).stdout.split()
        tracked = {REPO / r for r in out}
        rest = [p for p in rest if p in tracked]
    except (OSError, subprocess.CalledProcessError, ValueError):
        pass
    return [BUNDLE, *rest]


def helpers() -> list[tuple[str, str, str, str]]:
    """(name, signature, summary, bundle) for every helper, sorted by name.

    A name defined twice keeps its LAST definition, which is the one that runs.
    """
    found: dict[str, tuple[str, str, str]] = {}
    for src in _sources():
        lines = src.read_text(encoding="utf-8").splitlines()
        lo, hi = _literal_span(lines) if src == BUNDLE else (0, 0)
        for i, line in enumerate(lines):
            m = (_MEMBER.match(line) if lo < i < hi else None) or _ASSIGN.match(line)
            if not m:  # both patterns need a letter first, so `_private` never matches
                continue
            name = m.group(1)
            sig = ("async " if m.group(2) else "") + "(" + re.sub(r"\s+", " ", m.group(3)).strip() + ")"
            found[name] = (sig, _summary(name, _comment_above(lines, i, name)), src.name)
    # The real check is the Node parity test; this only stops a broken pattern
    # from writing an almost-empty catalog over a good one.
    if len(found) < 50:
        raise SystemExit(f"only {len(found)} helpers parsed under {STATIC} — the pattern is wrong")
    return [(n, *v) for n, v in sorted(found.items(), key=lambda kv: kv[0].lower())]


def render(rows: list[tuple[str, str, str, str]]) -> str:
    undocumented = [n for n, _, s, _ in rows if not s]
    out = [
        "# EOS_UI helper catalog",
        "",
        "<!-- GENERATED by scripts/generate_ui_helpers_doc.py — do not edit by hand. -->",
        "",
        f"Every function defined on `EOS_UI` in the shared bundle `emptyos/web/static/` "
        f"({len(rows)} helpers; all in `eos-components.js` unless the last column names "
        "another file, which a page must load itself). Namespace objects such as "
        "`EOS_UI.pwaInstall` are not listed. Check this list before hand-rolling a component: "
        "a helper that already exists and goes unused is a migration, not an extraction. "
        "The one-line description is the first sentence of the comment above the "
        "definition, so the fix for a missing or wrong line is a comment in the bundle.",
        "",
        "How to use the common ones, with their contracts: `.claude/rules/shared-frontend.md`. "
        "Visual rules: `docs/FRONTEND-DESIGN-LANGUAGE.md`. Rough adoption: "
        "`python scripts/generate_ui_helpers_doc.py --stats` (read its caveat before "
        "calling a helper unused).",
        "",
        "| Helper | Signature | What it does | Bundle |",
        "|---|---|---|---|",
    ]
    for name, sig, summary, src in rows:
        where = "" if src == BUNDLE.name else f"`{src}`"
        out.append(f"| `{name}` | `{sig}` | {summary or '—'} | {where} |")
    out += [
        "",
        f"## Undocumented ({len(undocumented)})",
        "",
        "No usable description sits directly above these definitions. Add a one-line "
        "comment in the bundle and re-run the generator.",
        "",
        ", ".join(f"`{n}`" for n in undocumented) or "None.",
        "",
    ]
    return "\n".join(out)


def stats(rows: list[tuple[str, str, str, str]]) -> None:
    """Callers per helper: app pages, and references inside the platform itself."""
    def tracked(*specs: str) -> list[str]:
        return subprocess.run(
            ["git", "ls-files", "--", *specs], cwd=REPO, capture_output=True, text=True, check=True,
        ).stdout.split()

    apps: dict[str, set[str]] = {}
    for rel in tracked("apps/*pages/*.html", "apps/*pages/*.js"):
        if "/_retired/" in rel or ".min." in rel:
            continue
        text = (REPO / rel).read_text(encoding="utf-8", errors="replace")
        app = rel.split("/pages/")[0]
        for h in set(re.findall(r"EOS_UI\.(\w+)\b", text)):
            apps.setdefault(h, set()).add(app)
    platform: dict[str, int] = {}
    for rel in tracked("emptyos/*.py", "emptyos/*.js", "emptyos/*.html"):
        if "/vendor/" in rel:
            continue
        text = (REPO / rel).read_text(encoding="utf-8", errors="replace")
        for h in re.findall(r"EOS_UI\.(\w+)\b(?!\s*=\s*(?:async\s+)?function)", text):
            platform[h] = platform.get(h, 0) + 1
    print(f"{len(rows)} helpers · apps = tracked app page dirs naming EOS_UI.<x> · "
          "platform = other references under emptyos/")
    print("CAVEAT: a helper reached through an alias (var esc = EOS_UI.esc), an attribute "
          "the platform auto-mounts (data-suggest-field), or a bundle's own boot code may "
          "show 0 here and still be live. Grep the whole tree before calling one unused.")
    print("  apps  platform  helper")
    for name, *_ in sorted(rows, key=lambda r: (-len(apps.get(r[0], ())), -platform.get(r[0], 0))):
        print(f"  {len(apps.get(name, ())):4d}  {platform.get(name, 0):8d}  {name}")


def main(argv: list[str]) -> int:
    rows = helpers()
    if "--stats" in argv:
        stats(rows)
        return 0
    text = render(rows)
    if "--check" in argv:
        current = OUT.read_text(encoding="utf-8") if OUT.exists() else ""
        if current.replace("\r\n", "\n") != text:
            print(f"{OUT.relative_to(REPO)} is out of date — run python scripts/generate_ui_helpers_doc.py")
            return 1
        print(f"{OUT.relative_to(REPO)} is up to date ({len(rows)} helpers)")
        return 0
    OUT.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote {OUT.relative_to(REPO)} ({len(rows)} helpers)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
