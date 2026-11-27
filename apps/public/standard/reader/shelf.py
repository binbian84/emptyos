"""Reader — the reading shelf: books, originals, PDFs and papers in one list.

Extracted from app.py to keep the spine atomic (app.py is past the 1200-line
threshold; .claude/rules/multi-module-apps.md). Owns: ``GET /api/shelf`` and
the pure ``build_shelf`` that merges the four sources into rows. Plan
``_plans/reading-shelf.md`` T5; the page that draws these rows is T6.

Four sources, each read where it lives:
- Reader books (``_list_books``) with their saved paragraph (``state.json``);
- EPUB/TXT originals (``_original_rows``) with their saved locator;
- PDFs with a saved page, from the PDF Reader (``reading_positions``) — only
  PDFs someone has opened, so 900 vault PDFs do not flood the shelf;
- Library papers (``list_papers``); a paper whose PDF is also a PDF row
  becomes one row carrying that PDF's position.

The PDF Reader and Library are optional apps: when one is absent or fails,
the shelf still answers and says which source is missing and why.

Reaches into other modules via ``self`` only; does not import from ``.app``.
"""

from __future__ import annotations

import asyncio
import os
from datetime import datetime, timezone
from urllib.parse import quote

from emptyos.sdk import web_route


def _iso(value) -> str | None:
    """An ISO timestamp from an ISO string or epoch seconds; None if neither."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:  # a hand-edited stamp in ms, or negative, must not 500 the shelf
            return datetime.fromtimestamp(value, timezone.utc).isoformat()
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str) and value:
        try:
            datetime.fromisoformat(value)
        except ValueError:
            return None
        return value
    return None


def _when(row: dict) -> datetime | None:
    if not row["last_opened"]:
        return None
    t = datetime.fromisoformat(row["last_opened"])
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _fraction(done, total) -> float | None:
    if isinstance(done, bool) or isinstance(total, bool):
        return None
    if not isinstance(done, (int, float)) or not isinstance(total, (int, float)) or total <= 0:
        return None
    return max(0.0, min(1.0, done / total))


def _pdf_key(path: str) -> str:
    # The PDF Reader's own rule (pdf-reader/app.py::pdf_key): the OS decides
    # case, so on Linux Papers/X.pdf and papers/x.pdf stay two files.
    return os.path.normcase((path or "").replace("\\", "/").lstrip("/"))


def book_row(book: dict, prog: dict | None) -> dict:
    prog = prog or {}
    para = prog.get("paragraph")
    started = isinstance(para, int) and not isinstance(para, bool)
    total = prog.get("total")
    if started:
        where = f"¶ {para + 1}" + (f" of {total}" if isinstance(total, int) else "")
        if book.get("kind") == "dir" and prog.get("chapter"):
            where = f"{prog['chapter']} · {where}"
    else:
        where = f"{len(book.get('chapters') or [])} chapters" if book.get("kind") == "dir" else ""
    # A chapter book's count is the open chapter's, so a fraction would claim
    # "nearly done" at the end of chapter 1 of 30: show the position only.
    whole_book = book.get("kind") != "dir"
    return {
        "kind": "book", "id": book["slug"], "title": book.get("title") or book["slug"],
        "href": f"/reader/#{book['slug']}",
        "last_opened": _iso(prog.get("updated")) if started else None,
        "progress": _fraction(para + 1, total) if started and whole_book else None,
        "detail": where,
    }


def original_row(doc: dict, prog: dict | None, book: dict | None = None,
                 book_prog: dict | None = None) -> dict:
    """An EPUB/TXT original. On the web it opens as the Reader book made from
    it (``book``), or, before that exists, through ``?original=`` which
    converts it once.

    The phone and the web keep separate positions in different units (EPUB
    progression vs paragraphs), and a click opens the web copy, so the bar
    and the "¶" are the web copy's only; the phone's place is named in words.
    Last opened is the later of the two, so a book read on either surface
    leads Continue reading. ``detail`` starts with the format, which the page
    shows as the card's kind."""
    prog = prog or {}
    locator = prog.get("locator") if isinstance(prog.get("locator"), dict) else {}
    locations = locator.get("locations") if isinstance(locator.get("locations"), dict) else {}
    phone = _fraction(locations.get("totalProgression"), 1)
    web = book_row(book, book_prog) if book else None
    parts = [str(doc.get("format") or "").upper()]
    if web and web["last_opened"] and web["detail"]:
        parts.append(web["detail"])
    if phone is not None:
        parts.append(f"{round(phone * 100)}% on the phone")
    row = {
        "kind": "original", "id": doc["id"], "title": doc.get("title") or doc["id"],
        "href": web["href"] if web else "/reader/?original=" + quote(doc["id"], safe=""),
        "last_opened": _iso(prog.get("updated")),
        "progress": web["progress"] if web else None,
        "detail": " · ".join(p for p in parts if p),
    }
    if web and web["last_opened"] and (not _when(row) or _when(web) > _when(row)):
        row["last_opened"] = web["last_opened"]
    return row


def pdf_row(pos: dict) -> dict:
    path = pos["path"]
    name = path.rsplit("/", 1)[-1]
    return {
        "kind": "pdf", "id": path, "title": pos.get("title") or name.rsplit(".", 1)[0],
        "href": "/pdf-reader/?path=" + quote(path, safe="/"),
        "last_opened": _iso(pos.get("updated")),
        "progress": _fraction(pos.get("page"), pos.get("pages")),
        "detail": f"Page {pos.get('page')} of {pos.get('pages')}",
    }


def paper_row(paper: dict, pos: dict | None) -> dict:
    """A Library paper. It opens in the PDF Reader once its PDF has been read
    there (``pos`` came from a file the PDF Reader found on disk); otherwise
    in Library, which shows the paper and offers its PDF itself — a
    ``local_pdf`` typed as a host path or missing would be a dead link."""
    citekey = str(paper.get("citekey") or "")
    row = {
        "kind": "paper", "id": citekey, "title": paper.get("title") or citekey,
        "href": "/library/#" + quote(citekey, safe=""),
        "last_opened": None, "progress": None,
        "detail": " · ".join(x for x in (", ".join(paper.get("authors") or []), str(paper.get("year") or "")) if x),
    }
    if pos:
        row.update(href="/pdf-reader/?path=" + quote(pos["path"], safe="/"),
                   last_opened=_iso(pos.get("updated")),
                   progress=_fraction(pos.get("page"), pos.get("pages")))
        row["detail"] = " · ".join(x for x in (row["detail"], f"Page {pos.get('page')} of {pos.get('pages')}") if x)
    return row


def build_shelf(books, book_progress, originals, original_progress, pdf_positions, papers,
                original_books=None) -> list[dict]:
    """Every row, most recently opened first, then the rest by title.
    ``original_books`` maps an original's id to the slug of the Reader book
    made from it; that book shows as the original's row, not on its own."""
    positions = {_pdf_key(p["path"]): p for p in pdf_positions or []}
    book_progress = book_progress or {}
    by_slug = {b["slug"]: b for b in books or []}
    listed = {d["id"] for d in originals or []}
    # Only an original still on the shelf takes its web copy's place; a copy
    # whose original is gone (moved, deleted on the phone) stays under Books.
    # A cached slug whose book is gone simply finds no book below, and the
    # original falls back to its converting link.
    made = {doc_id: slug for doc_id, slug in (original_books or {}).items() if doc_id in listed}
    copies = set(made.values())
    rows = [book_row(b, book_progress.get(b["slug"])) for b in books or [] if b["slug"] not in copies]
    for d in originals or []:
        slug = made.get(d["id"])
        rows.append(original_row(d, (original_progress or {}).get(d["id"]),
                                 by_slug.get(slug) if slug else None, book_progress.get(slug or "")))
    papered = set()
    for paper in papers or []:
        key = _pdf_key(str(paper.get("local_pdf") or ""))
        rows.append(paper_row(paper, positions.get(key) if key else None))
        if key:
            papered.add(key)
    rows += [pdf_row(p) for k, p in positions.items() if k not in papered]
    opened = sorted((r for r in rows if _when(r)), key=_when, reverse=True)
    rest = sorted((r for r in rows if not _when(r)), key=lambda r: r["title"].casefold())
    return opened + rest


class ShelfMixin:
    @web_route("GET", "/api/shelf")
    async def api_shelf(self, request):
        books = await asyncio.to_thread(self._list_books)
        # The index query stays on the loop; the file checks (and the fallback
        # that reads every note in notes_dir) go to a thread.
        index_rows = self._original_index_rows()
        originals = await asyncio.to_thread(self._original_rows_from, index_rows)
        unavailable = {}
        pdfs, why = await self.try_call_app("pdf-reader", "reading_positions")
        if why:
            unavailable["pdf-reader"] = "not available"
            self.log_error(f"shelf: pdf-reader reading_positions failed: {why}")
        papers, why = await self.try_call_app("library", "list_papers")
        if why:
            unavailable["library"] = "not available"
            self.log_error(f"shelf: library list_papers failed: {why}")
        rows = build_shelf(
            books, self.state_data.get("progress", {}),
            originals, self.state_data.get("original_progress", {}),
            pdfs or [], papers or [], self.state_data.get("original_books", {}))
        return {"rows": rows, "unavailable": unavailable, "books_dir": self._books_dir_rel()}
