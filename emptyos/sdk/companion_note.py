"""Companion note — the line surgery behind one ``## Highlights`` section.

A companion note is a vault note that holds a document's annotations as
bullets under one heading (``## Highlights``): the PDF Reader writes one per
PDF, the Reader one per EPUB/TXT original. The user edits these notes by
hand, so every write here changes only the entry it targets and returns every
other byte as it went in: frontmatter, other sections, the user's own lines,
and the note's line endings (a CRLF note stays CRLF, including one whose last
line has no line ending). One exception: adding a missing section first drops
blank lines at the end of the note, so the section sits one blank line below
the last text.

This module owns only the structure: splitting into lines, the note's line
ending, where the section starts and ends, which indented lines sit under an
entry, where a new entry goes, and how a missing section is added. What an
entry *looks like* (its readable text, its ``%%<prefix>:{json}%%`` payload,
its ``^id``) stays with the app that writes it, because the two formats
differ and each app's notes already exist in its own format.

Extracted 2026-11-15 from ``apps/public/standard/pdf-reader/notes.py`` and
``apps/public/standard/reader/original_notes.py``, which carried two copies of
the same section walk (plan ``_plans/reading-shelf.md`` T2).

Pure functions only: no I/O, no kernel, stdlib only.
"""

from __future__ import annotations

import re
from typing import Callable

HIGHLIGHTS = "## Highlights"

# An h1 or h2 ends the section; an h3 or deeper stays inside it, so a user may
# group highlights under their own sub-headings.
_SECTION_END = re.compile(r"^#{1,2}\s")


def lines_of(text: str | None) -> list[str]:
    """Split on ``"\\n"`` only, so each line keeps its own ``"\\r"`` and a
    U+2028 or form feed inside a line is not a break. ``join(lines_of(t)) == t``
    for any string; ``None`` reads as the empty note."""
    return (text or "").split("\n")


def join(lines: list[str]) -> str:
    return "\n".join(lines)


def eol_of(lines: list[str]) -> str:
    """``"\\r"`` when the note uses CRLF anywhere, else ``""``: appended to a
    new line so it matches the note's own line ending."""
    return "\r" if any(line.endswith("\r") for line in lines) else ""


def find_section(lines: list[str], heading: str = HIGHLIGHTS) -> tuple[int, int] | None:
    """``(heading index, end index)`` of the first line equal to ``heading``
    (surrounding whitespace ignored); the end is the next h1/h2 or the end of
    the note. ``None`` when the note has no such section."""
    for h, line in enumerate(lines):
        if line.strip() == heading:
            end = h + 1
            while end < len(lines) and not _SECTION_END.match(lines[end].lstrip()):
                end += 1
            return h, end
    return None


def children_end(lines: list[str], i: int, end: int) -> int:
    """Index after the indented, non-blank lines directly under line ``i``
    (stopping at ``end``): a bullet's sub-lines."""
    j = i + 1
    while j < end and lines[j].strip() and lines[j][:1] in (" ", "\t"):
        j += 1
    return j


def find_entry(lines: list[str], span: tuple[int, int],
               id_of: Callable[[str], str | None], entry_id: str) -> int | None:
    """Index of the first line in the section whose ``id_of(line)`` is
    ``entry_id``, or ``None``. ``id_of`` is the app's own parser. An empty id
    finds nothing: ``id_of`` answers ``None`` for every line that is not an
    entry, so it would otherwise match a blank line."""
    if not entry_id:
        return None
    h, end = span
    for i in range(h + 1, end):
        if id_of(lines[i]) == entry_id:
            return i
    return None


def insert_entry(lines: list[str], span: tuple[int, int], new_lines: list[str],
                 *, blank_between: bool = False) -> None:
    """Add ``new_lines`` (each already carrying the note's line ending) at the
    end of the section, in place: after its last non-blank line, so blank
    lines before the next heading stay where they are. An empty section keeps
    one blank line under its heading. ``blank_between`` puts a blank line
    between this entry and the one before it."""
    h, end = span
    eol = eol_of(lines)
    last = end - 1
    while last > h and not lines[last].strip():
        last -= 1
    if last == h:
        pos, block = h + 1, [eol] + new_lines
    else:
        pos, block = last + 1, ([eol] if blank_between else []) + new_lines
    if pos == len(lines) and eol:
        # Past the unterminated last line of a CRLF note: end that line, and
        # end ours too, so no bare "\n" or lone "\r" appears.
        _end_last_line(lines, eol)
        block = block + [""]
    lines[pos:pos] = block


def _end_last_line(lines: list[str], eol: str) -> None:
    if eol and lines and lines[-1] and not lines[-1].endswith("\r"):
        lines[-1] += eol


def add_section(lines: list[str], new_lines: list[str], heading: str = HIGHLIGHTS) -> None:
    """Append a new section holding ``new_lines`` at the end of the note, in
    place, set off by one blank line, ending with a newline. Blank lines at
    the end of the note go first."""
    eol = eol_of(lines)
    while lines and not lines[-1].strip():
        lines.pop()
    _end_last_line(lines, eol)
    lines += ([eol] if lines else []) + [heading + eol, eol] + new_lines + [""]


def upsert_entry(text: str | None, entry_id: str, new_lines: list[str],
                 id_of: Callable[[str], str | None],
                 entry_end: Callable[[list[str], int, int], int],
                 *, heading: str = HIGHLIGHTS, blank_between: bool = False) -> str:
    """Replace the entry ``entry_id`` with ``new_lines``, or add it at the end
    of the section (creating the section if the note has none).

    ``new_lines`` are bare lines without a line ending; the note's own ending
    is added. ``entry_end(lines, i, section_end)`` says where the old entry
    starting at ``i`` stops, so each app decides which lines under a bullet
    are part of it (``lambda lines, i, end: i + 1`` replaces only the bullet).
    """
    lines = lines_of(text)
    eol = eol_of(lines)
    fresh = [line + eol for line in new_lines]
    span = find_section(lines, heading)
    if span is None:
        add_section(lines, fresh, heading)
        return join(lines)
    i = find_entry(lines, span, id_of, entry_id)
    if i is None:
        insert_entry(lines, span, fresh, blank_between=blank_between)
        return join(lines)
    stop = entry_end(lines, i, span[1])
    if stop == len(lines) and _unterminated(lines, eol) and fresh:
        # The entry was the note's unterminated last line: so is its replacement.
        fresh[-1] = fresh[-1][:-1]
    lines[i:stop] = fresh
    return join(lines)


def _unterminated(lines: list[str], eol: str) -> bool:
    """A CRLF note whose last line has no line ending."""
    return bool(eol) and bool(lines) and bool(lines[-1]) and not lines[-1].endswith("\r")


def remove_entry(text: str | None, entry_id: str,
                 id_of: Callable[[str], str | None],
                 entry_end: Callable[[list[str], int, int], int],
                 *, heading: str = HIGHLIGHTS) -> tuple[str, int]:
    """Drop the entry ``entry_id`` (the lines ``entry_end`` assigns to it).
    Returns ``(text, lines removed)``; 0 means not found and the text is
    returned unchanged."""
    lines = lines_of(text)
    span = find_section(lines, heading)
    i = None if span is None else find_entry(lines, span, id_of, entry_id)
    if i is None:
        return text or "", 0
    stop = entry_end(lines, i, span[1])
    ends_unterminated = stop == len(lines) and _unterminated(lines, eol_of(lines))
    del lines[i:stop]
    if ends_unterminated and lines and lines[-1].endswith("\r"):
        # The note ended without a line ending; the new last line does too.
        lines[-1] = lines[-1][:-1]
    return join(lines), stop - i
