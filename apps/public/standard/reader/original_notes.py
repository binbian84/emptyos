"""Human-editable companion notes for original EPUB and TXT books.

Only bullets carrying ``%%readera:...%%`` belong to this parser. Other note
content is kept byte-for-byte during annotation edits.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from emptyos.sdk import companion_note as cnote

HEADING = cnote.HIGHLIGHTS
_META = re.compile(r"\s*%%readera:(\{.*\})%%\s*$")
_BLOCK = re.compile(r"\s+\^([hb]-[0-9a-f]{12})\s*$")
_NOTE = "  - Note: "


@dataclass
class BookAnnotation:
    id: str
    kind: str
    quote: str
    note: str
    locator: dict
    source_sha256: str
    needs_relocation: bool = False

    def to_dict(self) -> dict:
        return {
            "id": self.id, "kind": self.kind, "quote": self.quote,
            "note": self.note, "locator": self.locator,
            "source_sha256": self.source_sha256,
            "needs_relocation": self.needs_relocation,
        }


def _one_line(value: str) -> str:
    return str(value).replace("\\", "\\\\").replace("\r", "\\r").replace("\n", "\\n")


def _from_one_line(value: str) -> str:
    return re.sub(r"\\([\\rn])", lambda m: {"\\": "\\", "r": "\r", "n": "\n"}[m.group(1)], value)


def format_annotation(a: BookAnnotation) -> list[str]:
    visible = f"=={_one_line(a.quote)}==" if a.kind == "highlight" else "Bookmark"
    machine = json.dumps({"kind": a.kind, "locator": a.locator,
                          "source_sha256": a.source_sha256}, ensure_ascii=False, separators=(",", ":"))
    return [f"- {visible} ^{a.id} %%readera:{machine}%%", _NOTE + _one_line(a.note)]


def _parse_line(line: str, child: str = "") -> BookAnnotation | None:
    if not line.startswith("- ") or "%%readera:" not in line:
        return None
    marker = line.index("%%readera:")
    m = _META.search(line.rstrip("\r"))
    try:
        meta = json.loads(m.group(1)) if m else {}
    except ValueError:
        meta = {}
    if not isinstance(meta, dict):
        meta = {}
    head = line[:marker]
    block = _BLOCK.search(head)
    if not block:
        return None
    head = head[:block.start()]
    kind = "highlight" if block.group(1).startswith("h-") else "bookmark"
    quote = ""
    if kind == "highlight":
        stripped = head[2:].strip()
        if not (stripped.startswith("==") and stripped.endswith("==")):
            return None
        quote = _from_one_line(stripped[2:-2])
    note = _from_one_line(child[len(_NOTE):].rstrip("\r")) if child.startswith(_NOTE) else ""
    locator = meta.get("locator") if isinstance(meta.get("locator"), dict) else {}
    broken = meta.get("kind") != kind or not locator
    return BookAnnotation(block.group(1), kind, quote, note,
                          locator, str(meta.get("source_sha256") or ""), broken)


def read_annotations(text: str, current_sha256: str = "") -> list[BookAnnotation]:
    lines = cnote.lines_of(text)
    span = cnote.find_section(lines, HEADING)
    if not span:
        return []
    found = []
    for i in range(span[0] + 1, span[1]):
        child = lines[i + 1] if i + 1 < span[1] else ""
        a = _parse_line(lines[i], child)
        if a:
            a.needs_relocation = a.needs_relocation or bool(current_sha256 and a.source_sha256 != current_sha256)
            found.append(a)
    return found


# The section walk, line endings and placement are the shared companion-note
# core; this module keeps the bullet format. An entry here is its bullet plus
# the one "  - Note:" line under it; any other indented line is the user's
# and stays.


def _id_of(line: str) -> str | None:
    a = _parse_line(line)
    return a.id if a else None


def _entry_end(lines: list[str], i: int, end: int) -> int:
    return i + 2 if i + 1 < end and lines[i + 1].startswith(_NOTE) else i + 1


def upsert_annotation(text: str, a: BookAnnotation) -> str:
    # Entries are two lines each, so a blank line keeps them apart.
    return cnote.upsert_entry(text, a.id, format_annotation(a), _id_of, _entry_end,
                              heading=HEADING, blank_between=True)


def remove_annotation(text: str, ann_id: str) -> tuple[str, bool]:
    out, removed = cnote.remove_entry(text, ann_id, _id_of, _entry_end, heading=HEADING)
    return out, removed > 0
