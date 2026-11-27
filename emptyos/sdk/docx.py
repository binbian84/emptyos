"""Markdown → Word (.docx) rendering for EmptyOS.

The Word sibling of ``emptyos/sdk/pdf.py``: markdown stays the source, the
``.docx`` is only an export. Fidelity is deliberately lower than the PDF path —
headings, paragraphs, bold / italic / inline code, bullet and numbered lists,
fenced code, and pipe tables written with outer pipes. A link keeps its label
and its address is dropped; a nested list is flattened; anything else
(blockquotes, callouts, horizontal rules) stays as the text it was written as.

Two entry points:

- ``render_markdown_into_doc(doc, md)`` appends markdown to an open python-docx
  ``Document`` (the reports app composes title page + sections around it).
- ``render_markdown_docx(md, out_path, title=)`` writes a whole document.

Extracted from ``apps/public/standard/reports/render_docx.py`` when the work
app became the second consumer (CLAUDE.md rule 9). python-docx is imported
lazily; a missing install raises ``DocxUnavailable`` only when a document is
actually written.
"""

from __future__ import annotations

import re
from pathlib import Path

from emptyos.sdk.utils import strip_frontmatter

INSTALL_HINT = "DOCX export needs python-docx. Install with:\n    pip install python-docx"


class DocxUnavailable(RuntimeError):
    """python-docx is not installed. The message carries the install command."""


def style_exists(doc, name: str) -> bool:
    try:
        return any(s.name == name for s in doc.styles)
    except Exception:
        return False


_SEPARATOR_CELL = re.compile(r"^:?-+:?$")


def _table_cells(line: str) -> list[str] | None:
    """The cells of a ``| a | b |`` row, or None when the line is not one.

    Only rows written with both outer pipes count: prose that merely contains a
    ``|`` must stay prose. A pipe that is escaped (``\\|``) or inside inline
    code belongs to its cell.
    """
    s = line.strip()
    if len(s) < 2 or not s.startswith("|") or not s.endswith("|") or s.endswith("\\|"):
        return None
    cells: list[str] = []
    buf: list[str] = []
    in_code = False
    k = 1
    while k < len(s):
        ch = s[k]
        if ch == "\\" and k + 1 < len(s) and s[k + 1] == "|":
            buf.append("|")
            k += 2
            continue
        if ch == "`":
            in_code = not in_code
        if ch == "|" and not in_code:
            cells.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
        k += 1
    if in_code or buf:  # an unclosed code span swallowed the closing pipe
        return None
    return cells


def _table_at(lines: list[str], i: int) -> tuple[list[str], list[list[str]], int] | None:
    """A pipe table starting at ``lines[i]`` → (headers, rows, next index).

    A table is a header row, then a ``|---|---|`` row with the same number of
    cells, then rows. A horizontal rule under a line of prose is not one.
    """
    if i + 1 >= len(lines):
        return None
    headers = _table_cells(lines[i])
    marks = _table_cells(lines[i + 1])
    if not headers or not marks or len(marks) != len(headers) or not any(headers):
        return None
    if not all(_SEPARATOR_CELL.match(m) for m in marks):
        return None
    rows: list[list[str]] = []
    j = i + 2
    while j < len(lines):
        cells = _table_cells(lines[j])
        if cells is None:
            break
        # A row wider than the header keeps its extra cells in the last column
        # rather than losing them.
        if len(cells) > len(headers):
            cells = cells[: len(headers) - 1] + [" | ".join(cells[len(headers) - 1 :])]
        rows.append(cells + [""] * (len(headers) - len(cells)))
        j += 1
    return headers, rows, j


def _add_table(doc, headers: list[str], rows: list[list[str]]) -> None:
    table = doc.add_table(rows=1, cols=len(headers))
    table.style = "Light Grid Accent 1" if style_exists(doc, "Light Grid Accent 1") else "Table Grid"
    for cell, text in zip(table.rows[0].cells, headers):
        apply_inline_runs(cell.paragraphs[0], text)
        for run in cell.paragraphs[0].runs:
            run.bold = True
    for row in rows:
        cells = table.add_row().cells
        for cell, text in zip(cells, row):
            apply_inline_runs(cell.paragraphs[0], text)
    doc.add_paragraph()


def render_markdown_into_doc(doc, md_text: str, *, min_heading: int = 2) -> None:
    """Append a small markdown subset to ``doc``.

    ``min_heading`` is the shallowest ``#`` depth read as a heading: 2 inside a
    report section (whose own title is the level-1 heading), 1 for a whole
    document. A ``#`` run shallower than that stays paragraph text.
    """
    if not md_text or not md_text.strip():
        return

    lines = md_text.split("\n")
    heading_re = re.compile(r"^(#{%d,4})\s+(.*)$" % min_heading)
    in_code = False
    code_buf: list[str] = []
    para_buf: list[str] = []

    def flush_para():
        if not para_buf:
            return
        text = " ".join(l.strip() for l in para_buf if l.strip())
        if text:
            p = doc.add_paragraph()
            apply_inline_runs(p, text)
        para_buf.clear()

    def add_code(text: str):
        p = doc.add_paragraph()
        r = p.add_run(text)
        r.font.name = "Consolas"

    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        if line.strip().startswith("```"):
            if in_code:
                add_code("\n".join(code_buf))
                code_buf.clear()
                in_code = False
            else:
                flush_para()
                in_code = True
            continue

        if in_code:
            code_buf.append(line)
            continue

        stripped = line.strip()

        if not stripped:
            flush_para()
            continue

        table = _table_at(lines, i - 1)
        if table:
            flush_para()
            headers, rows, i = table
            _add_table(doc, headers, rows)
            continue

        hm = heading_re.match(stripped)
        if hm:
            flush_para()
            doc.add_heading(hm.group(2), level=min(len(hm.group(1)), 4))
            continue

        # Bullet list
        if re.match(r"^[-*+]\s+", stripped):
            flush_para()
            text = re.sub(r"^[-*+]\s+", "", stripped)
            p = (
                doc.add_paragraph(style="List Bullet")
                if style_exists(doc, "List Bullet")
                else doc.add_paragraph()
            )
            apply_inline_runs(p, text)
            continue

        # Numbered list
        if re.match(r"^\d+\.\s+", stripped):
            flush_para()
            text = re.sub(r"^\d+\.\s+", "", stripped)
            p = (
                doc.add_paragraph(style="List Number")
                if style_exists(doc, "List Number")
                else doc.add_paragraph()
            )
            apply_inline_runs(p, text)
            continue

        para_buf.append(line)

    if in_code and code_buf:
        add_code("\n".join(code_buf))
    flush_para()


_INLINE_SPLIT_RE = re.compile(r"(\*\*[^*]+\*\*|\*[^*]+\*|`[^`]+`|\[[^\]]+\]\([^)]+\))")


def apply_inline_runs(p, text: str) -> None:
    """Apply a minimal subset of inline markdown formatting to a paragraph."""
    parts = _INLINE_SPLIT_RE.split(text)
    for part in parts:
        if not part:
            continue
        if part.startswith("**") and part.endswith("**"):
            r = p.add_run(part[2:-2])
            r.bold = True
        elif part.startswith("*") and part.endswith("*") and len(part) > 1:
            r = p.add_run(part[1:-1])
            r.italic = True
        elif part.startswith("`") and part.endswith("`"):
            r = p.add_run(part[1:-1])
            r.font.name = "Consolas"
        elif part.startswith("[") and "](" in part:
            label = part[1 : part.index("](")]
            # python-docx lacks a first-class hyperlink API on paragraph level;
            # keep it simple and just add the label as italic (URL dropped in v1).
            r = p.add_run(label)
            r.italic = True
        else:
            p.add_run(part)


def render_markdown_docx(md_text: str, out_path: str | Path, *, title: str = "") -> Path:
    """Write ``md_text`` as a Word document at ``out_path`` and return the path.

    Frontmatter is not rendered. ``title`` becomes the document's title line
    unless the markdown already opens with that same ``# `` heading.
    Blocking (file I/O) — call it through ``asyncio.to_thread`` from a route.
    """
    try:
        from docx import Document
        from docx.shared import Pt
    except ImportError as e:
        raise DocxUnavailable(INSTALL_HINT) from e

    body = strip_frontmatter(md_text or "").strip()
    doc = Document()
    try:
        normal = doc.styles["Normal"]
        normal.font.name = "Calibri"
        normal.font.size = Pt(11)
    except KeyError:
        pass

    title = (title or "").strip()
    first = body.split("\n", 1)[0].strip() if body else ""
    if title:
        if first.startswith("# ") and first[2:].strip() == title:
            body = body.split("\n", 1)[1] if "\n" in body else ""
        doc.add_heading(title, level=0)
    render_markdown_into_doc(doc, body, min_heading=1)

    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(out))
    return out
