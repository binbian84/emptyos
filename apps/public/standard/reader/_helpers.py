"""Shared module-level helpers for reader app and its mixins."""

from __future__ import annotations

import re
import unicodedata


DEFAULT_BOOKS_DIR = "30_Resources/Books"
DEFAULT_PRODUCTIONS_DIR = "30_Resources/EmptyOS/reader/productions"
DEFAULT_NOTES_DIR = "30_Resources/EmptyOS/reader/notes"


def _slugify(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[^\w\s-]", "", text).strip().lower()
    return re.sub(r"[-\s]+", "-", text) or "book"


def _split_paragraphs(body: str) -> list[str]:
    paras = [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()]
    return [p for p in paras if not re.match(r"^#{1,6}\s", p) or len(p) > 80]


def _paragraph_ranges(body: str, paragraphs: list[str]) -> list[dict | None]:
    """Map old paragraph indexes to exact source spans without changing them."""
    separators = list(re.finditer(r"\n\s*\n", body))
    starts = [0] + [match.end() for match in separators]
    ends = [match.start() for match in separators] + [len(body)]
    blocks = []
    for start, end in zip(starts, ends):
        raw = body[start:end]
        trimmed = raw.strip()
        if trimmed and (not re.match(r"^#{1,6}\s", trimmed) or len(trimmed) > 80):
            actual = start + raw.find(trimmed)
            blocks.append((trimmed, {"start": actual, "end": actual + len(trimmed)}))
    return [blocks[i][1] if i < len(blocks) and blocks[i][0] == paragraph else None
            for i, paragraph in enumerate(paragraphs)]


def _legacy_highlight_sections(body: str) -> tuple[str, str]:
    """Read the human-visible quote and comment from an old highlight note."""
    quote = re.search(r"(?ms)^## Quote\s*\n(.*?)(?=^## |\Z)", body)
    note = re.search(r"(?ms)^## My note\s*\n(.*?)(?=^## |\Z)", body)
    quoted = "\n".join(line.removeprefix("> ") for line in (quote.group(1) if quote else "").strip().splitlines())
    return quoted.strip(), (note.group(1) if note else "").strip()
