"""PDF Reader — the one parser/serializer for a PDF's companion note.

Every annotation on a PDF lives as one bullet in the `## Highlights` section
of the PDF's companion note. The note is the source of truth: the reader
draws what the note says, and an edit the user makes to a quote, comment or tag
in the note shows up the next time the PDF opens.

A bullet carries a readable part and a machine part:

    - 🟨 "quote" — comment · #tag [p.38](/pdf-reader/?path=…&a=h-3f9c1a) ^h-3f9c1a %%pdfa:{"t":"hl",…}%%

- the readable part (colour marker, quote, comment, tags after ` · `) is what
  the user edits, so it is parsed back and wins over the JSON;
- `%%pdfa:{…}%%` holds type, page, colour, date and geometry. Markdown editors
  hide `%%…%%` and the PDF renderer strips it, so the vault keeps everything
  without the reader seeing JSON;
- `^h-3f9c1a` is a markdown block id, so an outline or another note can embed
  or link the highlight.

Editing is line-surgical: :func:`upsert_in_note` and :func:`remove_from_note`
take the whole note text and change only the one bullet (and, for a delete,
the indented lines under it). Every other byte — frontmatter, other
sections, the user's own lines, line endings — comes back exactly as it went
in. Lines this module does not recognise are the user's, not noise.

Pure functions only — no `self`, no kernel, no I/O.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import secrets
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from urllib.parse import quote as _urlquote

from emptyos.sdk import companion_note as cnote

SECTION = "Highlights"
HEADING = f"## {SECTION}"
COMPANION_TAG = "reading-note"
TYPES = ("hl", "ul", "note", "ink")
QUOTED_TYPES = ("hl", "ul")  # carry a quote slot; note/ink never do
ID_PREFIX = {"hl": "h", "ul": "u", "note": "n", "ink": "k"}

# Colour key → marker at the start of a highlight bullet. Underline, sticky
# note and pen carry a type marker instead (their colour stays in the JSON).
COLOR_MARKERS = {"y": "🟨", "g": "🟩", "b": "🟦", "p": "🟪", "r": "🟥", "o": "🟧"}
COLOR_NAMES = {"yellow": "y", "green": "g", "blue": "b", "purple": "p", "red": "r", "orange": "o"}
TYPE_MARKERS = {"ul": "〰️", "note": "📝", "ink": "✏️"}
_MARKER_TO_COLOR = {v: k for k, v in COLOR_MARKERS.items()}
_ALL_MARKERS = sorted(
    list(COLOR_MARKERS.values()) + list(TYPE_MARKERS.values()), key=len, reverse=True
)

DEFAULT_COLOR = "y"
SEP = " — "          # quote — comment
TAG_SEP = " · "      # … · #tag #tag

_PDFA_RE = re.compile(r"\s*%%pdfa:(\{.*?\})%%")
_BLOCK_RE = re.compile(r"\s\^([A-Za-z0-9-]+)(?=\s|$)")
_LINK_RE = re.compile(r"\s+\[p\.\d+\]\([^)]*\)\s*$")
_TAGS_RE = re.compile(r"(?:^|\s)·((?:\s+#[^\s#\"]+)+)\s*$")
_BULLET_RE = re.compile(r"^-\s+")
# Library's pre-reader bullet (apps/public/standard/library/highlights.py):
# `- p.<page> — "<quote>" — <note> (<date>)`. Recognised only when it opens
# with a page or a quote — a dated bullet of the user's own is left alone.
_LEGACY_RE = re.compile(r"^-\s+(?P<body>(?:p\.\d+|\").*?)\s*\((?P<date>\d{4}-\d{2}-\d{2})\)\s*$")
_WIN_RESERVED = {"con", "prn", "aux", "nul"} | {f"com{i}" for i in range(1, 10)} | {f"lpt{i}" for i in range(1, 10)}


@dataclass
class Annotation:
    """One annotation. `rects`, `point` and `strokes` are page-normalised
    (0..1 of the page's width and height), so they stay correct at any zoom.
    `tail` is any text the user typed after the hidden JSON — kept verbatim."""

    id: str
    type: str = "hl"
    page: int = 1
    color: str = DEFAULT_COLOR
    quote: str = ""
    comment: str = ""
    tags: list[str] = field(default_factory=list)
    date: str = ""
    rects: list[list[float]] = field(default_factory=list)
    offsets: list[int] = field(default_factory=list)
    point: list[float] = field(default_factory=list)
    strokes: list[list[list[float]]] = field(default_factory=list)
    tail: str = ""
    legacy: bool = False

    def to_dict(self) -> dict:
        return {
            "id": self.id, "type": self.type, "page": self.page, "color": self.color,
            "quote": self.quote, "comment": self.comment, "tags": list(self.tags),
            "date": self.date, "rects": self.rects, "offsets": self.offsets,
            "point": self.point, "strokes": self.strokes, "tail": self.tail,
            "legacy": self.legacy,
        }


# ── single-line hygiene ───────────────────────────────────────────────────


def one_line(text: str) -> str:
    """Collapse all whitespace (incl. U+2028, form feed) to single spaces."""
    return " ".join((text or "").split())


def _no_comment_marker(text: str) -> str:
    # `%%` opens a markdown-editor comment and would hide the rest of the line.
    while "%%" in text:
        text = text.replace("%%", "%")
    return text


def clean_tag(tag: str) -> str:
    """A tag the parser can read back: no '#', spaces, quotes or `%%`."""
    return re.sub(r"[\s#\"%·]+", "-", one_line(str(tag))).strip("-")


def _clean_quote(text: str) -> str:
    # A straight double quote would end the quoted span early on re-parse.
    return _no_comment_marker(one_line(text)).replace('"', "”")


def _clean_comment(text: str) -> str:
    # ` · ` would start the tag list early on re-parse.
    return _no_comment_marker(one_line(text)).replace(TAG_SEP, " • ")


# ── ids and links ─────────────────────────────────────────────────────────


def new_id(kind: str, existing: set[str] | frozenset[str] = frozenset()) -> str:
    """A short block id unique within the note, e.g. ``h-3f9c1a`` (24 random
    bits: ample for one note, and short enough to read in a bullet)."""
    prefix = ID_PREFIX.get(kind, "h")
    while True:
        cand = f"{prefix}-{secrets.token_hex(3)}"
        if cand not in existing:
            return cand


def _hash_id(prefix: str, text: str) -> str:
    return f"{prefix}-" + hashlib.sha1(text.strip().encode("utf-8")).hexdigest()[:8]


def legacy_id(line: str) -> str:
    """A stable id for a pre-reader Library bullet, which carries none."""
    return _hash_id("legacy", line)


def reader_link(pdf_path: str, ann_id: str, *, link_base: str = "", prefix: str = "/pdf-reader") -> str:
    """The URL that opens the PDF at this annotation."""
    base = (link_base or "").rstrip("/")
    return f"{base}{prefix}/?path={_urlquote(pdf_path, safe='/')}&a={_urlquote(ann_id)}"


# ── format ────────────────────────────────────────────────────────────────


def format_bullet(ann: Annotation, pdf_path: str, *, link_base: str = "") -> str:
    """Serialise one annotation to its bullet line (no line ending)."""
    if ann.type not in TYPES:
        raise ValueError(f"unknown annotation type: {ann.type!r}")
    if ann.type == "hl":
        marker = COLOR_MARKERS.get(ann.color, COLOR_MARKERS[DEFAULT_COLOR])
    else:
        marker = TYPE_MARKERS[ann.type]
    parts = [f"- {marker}"]
    comment = _clean_comment(ann.comment)
    if ann.type in QUOTED_TYPES:
        parts.append(f' "{_clean_quote(ann.quote)}"')
        if comment:
            parts.append(f"{SEP}{comment}")
    elif comment:
        parts.append(f" {comment}")
    tags = [t for t in (clean_tag(t) for t in ann.tags) if t]
    if tags:
        parts.append(TAG_SEP + " ".join(f"#{t}" for t in tags))
    parts.append(f" [p.{int(ann.page)}]({reader_link(pdf_path, ann.id, link_base=link_base)})")
    parts.append(f" ^{ann.id}")
    meta: dict = {"t": ann.type, "p": int(ann.page), "c": ann.color}
    if ann.date:
        meta["d"] = ann.date
    if ann.rects:
        meta["r"] = [[round(float(v), 4) for v in r] for r in ann.rects]
    if ann.offsets:
        meta["o"] = [int(v) for v in ann.offsets]
    if ann.point:
        meta["pt"] = [round(float(v), 4) for v in ann.point]
    if ann.strokes:
        meta["s"] = [[[round(float(x), 4), round(float(y), 4)] for x, y in s] for s in ann.strokes]
    parts.append(" %%pdfa:" + json.dumps(meta, separators=(",", ":"), ensure_ascii=False) + "%%")
    if ann.tail:
        parts.append(" " + ann.tail.strip())
    return "".join(parts)


# ── parse ─────────────────────────────────────────────────────────────────


def _split_visible(text: str, quoted: bool) -> tuple[str, str, str, list[str]]:
    """Visible text after the bullet → (marker, quote, comment, tags)."""
    text = text.strip()
    marker = ""
    for m in _ALL_MARKERS:
        if text.startswith(m):
            marker, text = m, text[len(m):].strip()
            break
    tags: list[str] = []
    found = _TAGS_RE.search(text)
    if found:
        tags = [clean_tag(t) for t in found.group(1).split() if clean_tag(t)]
        text = text[: found.start()].rstrip()
    if not quoted or not text.startswith('"'):
        return marker, "", text, tags
    # closing quote = first '"' followed by the end of text or the separator
    i = 1
    while True:
        j = text.find('"', i)
        if j < 0:
            return marker, "", text, tags
        rest = text[j + 1:]
        if not rest.strip():
            return marker, text[1:j], "", tags
        if rest.startswith(SEP):
            return marker, text[1:j], rest[len(SEP):].strip(), tags
        i = j + 1


def _floats(v, width: int) -> list[float] | None:
    if isinstance(v, list) and len(v) == width and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in v):
        if all(math.isfinite(x) for x in v):
            return [float(x) for x in v]
    return None


def _clean_geometry(meta: dict) -> tuple[list, list, list, list]:
    """Hand-tweaked or malformed geometry is dropped, never trusted (a broken
    shape must not reach the client or make the next rewrite crash)."""
    raw_rects = meta.get("r") if isinstance(meta.get("r"), list) else []
    rects = [r for r in (_floats(x, 4) for x in raw_rects) if r]
    offsets = meta.get("o") if isinstance(meta.get("o"), list) else []
    offsets = [int(x) for x in offsets if isinstance(x, int) and not isinstance(x, bool)][:2]
    point = _floats(meta.get("pt"), 2) or []
    strokes = []
    if isinstance(meta.get("s"), list):
        for s in meta["s"]:
            pts = [p for p in (_floats(x, 2) for x in (s if isinstance(s, list) else [])) if p]
            if pts:
                strokes.append(pts)
    return rects, offsets, point, strokes


def _parse_legacy(line: str) -> Annotation | None:
    m = _LEGACY_RE.match(line)
    if not m:
        return None
    parts = [p.strip() for p in m.group("body").split(SEP) if p.strip()]
    page = 0
    if parts and re.fullmatch(r"p\.\d+", parts[0]):
        page = int(parts.pop(0)[2:])
    quote = ""
    if parts and len(parts[0]) >= 2 and parts[0].startswith('"') and parts[0].endswith('"'):
        quote = parts.pop(0)[1:-1]
    comment = SEP.join(parts)
    return Annotation(id=legacy_id(line), type="hl", page=page, quote=quote, comment=comment,
                      date=m.group("date"), legacy=True)


def parse_bullet(line: str) -> Annotation | None:
    """One line (line ending allowed) → an Annotation, or None when the line is not ours."""
    stripped = line.rstrip("\r\n").rstrip()
    if not _BULLET_RE.match(stripped):
        return None
    pdfa = _PDFA_RE.search(stripped)
    if not pdfa:
        return _parse_legacy(stripped)
    try:
        meta = json.loads(pdfa.group(1))
    except ValueError:
        return None
    if not isinstance(meta, dict) or meta.get("t") not in TYPES:
        return None
    head = stripped[: pdfa.start()]
    tail = stripped[pdfa.end():].strip()
    blocks = list(_BLOCK_RE.finditer(head))
    if blocks:
        ann_id = blocks[-1].group(1)
        head = head[: blocks[-1].start()]
    else:
        # the user deleted the block id: derive a stable one from the JSON
        ann_id = _hash_id(ID_PREFIX[meta["t"]], pdfa.group(1))
    link = _LINK_RE.search(head)
    if link:
        head = head[: link.start()]
    kind = meta["t"]
    marker, quote, comment, tags = _split_visible(_BULLET_RE.sub("", head, count=1), kind in QUOTED_TYPES)
    color = meta.get("c") if meta.get("c") in COLOR_MARKERS else DEFAULT_COLOR
    if kind == "hl" and marker in _MARKER_TO_COLOR:
        color = _MARKER_TO_COLOR[marker]  # the visible marker is what the user edits
    page = meta.get("p")
    # 0 = page unknown (an old Library highlight typed without one)
    page = page if isinstance(page, int) and not isinstance(page, bool) and page >= 0 else 1
    rects, offsets, point, strokes = _clean_geometry(meta)
    date = meta.get("d") if isinstance(meta.get("d"), str) else ""
    return Annotation(id=ann_id, type=kind, page=page, color=color, quote=quote, comment=comment,
                      tags=tags, date=date, rects=rects, offsets=offsets, point=point,
                      strokes=strokes, tail=tail)


# ── the section inside a whole note ───────────────────────────────────────
# The line surgery (section bounds, line endings, sub-lines, where a new
# bullet goes) is the shared companion-note core; this module keeps only what
# a PDF annotation bullet looks like.


def _id_of(line: str) -> str | None:
    found = parse_bullet(line)
    return found.id if found else None


def _bullet_only(lines: list[str], i: int, end: int) -> int:
    # An edit rewrites the bullet; the user's indented sub-notes stay.
    return i + 1


def read_annotations(note_text: str) -> list[Annotation]:
    """Every annotation in the note's `## Highlights` section, in note order."""
    lines = cnote.lines_of(note_text)
    span = cnote.find_section(lines, HEADING)
    if not span:
        return []
    out = []
    for line in lines[span[0] + 1: span[1]]:
        ann = parse_bullet(line)
        if ann:
            out.append(ann)
    return out


def upsert_in_note(note_text: str, ann: Annotation, pdf_path: str, *, link_base: str = "") -> str:
    """Replace the bullet with ``ann.id`` (its indented children stay), or add
    it at the end of the section — creating the section if the note has none.
    Every other line is returned byte for byte."""
    return cnote.upsert_entry(note_text, ann.id, [format_bullet(ann, pdf_path, link_base=link_base)],
                              _id_of, _bullet_only, heading=HEADING)


def sub_note_counts(note_text: str) -> dict[str, int]:
    """Annotation id → how many indented lines sit under its bullet: the
    user's sub-notes, which a delete removes with it (the reader warns first)."""
    lines = cnote.lines_of(note_text)
    span = cnote.find_section(lines, HEADING)
    if not span:
        return {}
    out = {}
    for i in range(span[0] + 1, span[1]):
        found = parse_bullet(lines[i])
        if found:
            out[found.id] = cnote.children_end(lines, i, span[1]) - i - 1
    return out


def remove_from_note(note_text: str, ann_id: str) -> tuple[str, int]:
    """Drop the bullet with ``ann_id`` and the indented lines under it (the
    user's sub-notes on that highlight go with it — the UI says so before
    deleting). Returns (text, lines removed); 0 = not found, text unchanged."""
    return cnote.remove_entry(note_text, ann_id, _id_of, cnote.children_end, heading=HEADING)


# ── companion note ────────────────────────────────────────────────────────


def title_from_pdf(pdf_path: str) -> str:
    """A readable title from a PDF filename: ``road-rules_handbook.pdf``
    → ``road rules handbook``."""
    stem = PurePosixPath(pdf_path).stem
    return one_line(re.sub(r"[_\-]+", " ", stem)) or "Untitled PDF"


_UNSAFE_NAME = re.compile(r'[\\/:*?"<>|#^\[\]%]+')
MAX_NAME = 120  # well under the 255-char filename limit, leaving room for " (n).md"


def companion_filename(name: str) -> str:
    """A filename-safe note name (no extension). Trailing dots and the
    Windows device names (`nul`, `con`, …) are refused on every OS, as in
    ``emptyos.sdk.utils.safe_path_segment``: Windows would drop the dots or
    turn the note into a device that discards writes."""
    out = one_line(_UNSAFE_NAME.sub(" ", name))[:MAX_NAME].strip(" .")
    if not out:
        return "Untitled PDF"
    head, dot, rest = out.partition(".")
    if head.strip().lower() in _WIN_RESERVED:
        out = f"{head} notes{dot}{rest}"  # Windows reads the part before the first dot
    return out


def companion_path(notes_dir: str, name: str, taken: set[str]) -> str:
    """Vault-relative path for a new companion note, never one in ``taken``.
    Compared case-insensitively: on Windows `Handbook.md` and `handbook.md`
    are one file, and taking either would overwrite the other."""
    folder = (notes_dir or "").replace("\\", "/").strip("/")
    taken_cf = {t.replace("\\", "/").casefold() for t in taken}
    base = companion_filename(name)
    n = 1
    while True:
        file = base if n == 1 else f"{base} ({n})"
        rel = f"{folder}/{file}.md" if folder else f"{file}.md"
        if rel.casefold() not in taken_cf:
            return rel
        n += 1


def companion_frontmatter(pdf_path: str, title: str) -> dict:
    return {"tags": [COMPANION_TAG], "title": title, "source_pdf": pdf_path, "author": "user"}
