"""Original-format EPUB/TXT shelf and companion-note API for Reader."""

from __future__ import annotations

import asyncio
import hashlib
import io
import re
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from starlette.responses import FileResponse, JSONResponse

from emptyos.sdk import atomic_write_bytes, parse_frontmatter, web_route
from emptyos.sdk.utils import contained_path

from ._helpers import DEFAULT_BOOKS_DIR, DEFAULT_NOTES_DIR, _split_paragraphs
from .importing import MAX_IMPORT_BYTES, MIN_USEFUL_CHARS, sanitize_title
from .original_notes import BookAnnotation, read_annotations, remove_annotation, upsert_annotation

ORIGINAL_TAG = "reader-original"
_ID = re.compile(r"^[0-9a-f]{32}$")
_ANN_ID = re.compile(r"^[hb]-[0-9a-f]{12}$")
_EXTS = {".epub", ".txt"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _utf16_len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def txt_range(source: str, quote: str, near: float) -> tuple[int, int, str] | None:
    """Where ``quote`` sits in an original TXT: (start, end, matched text),
    start and end in UTF-16 code units, the unit the phone's TXT locators use
    (Java string indices over the file decoded as UTF-8 without BOM).

    ``source`` is that decoded text. The quote is tried as given, then with
    its line breaks written as CRLF (a CRLF file reads back with LF in a
    converted copy). When it occurs more than once, the occurrence nearest
    ``near`` (0..1 through the text) wins: a refrain or a repeated heading
    should not attach to its first appearance. None when it is not there."""
    quote = (quote or "").strip()
    if not quote:
        return None
    crlf = quote.replace("\r\n", "\n").replace("\n", "\r\n")
    for candidate in dict.fromkeys((quote, crlf)):
        hits = []
        i = source.find(candidate)
        while i >= 0:
            hits.append(i)
            i = source.find(candidate, i + 1)
        if hits:
            target = max(0.0, min(1.0, near)) * len(source)
            best = min(hits, key=lambda h: abs(h - target))
            start = _utf16_len(source[:best])
            return start, start + _utf16_len(candidate), candidate
    return None


class OriginalsMixin:
    def _original_rows(self) -> list[dict]:
        return self._original_rows_from(self._original_index_rows())

    def _original_index_rows(self) -> list[dict]:
        return self.vault_query(tags=[ORIGINAL_TAG])

    def _original_rows_from(self, rows: list[dict]) -> list[dict]:
        """The originals among index ``rows``, checked on disk. File work only,
        so a caller may run it off the event loop; the index query stays on
        the loop (the index is not safe to read from another thread)."""
        root = Path(self.vault_root)
        out = []
        rows = list(rows or [])
        if not rows:
            note_dir = str(self.vault_config("notes_dir", DEFAULT_NOTES_DIR)).strip("/")
            folder = contained_path(root, root / note_dir)
            if folder and folder.is_dir():
                for note in folder.glob("*.md"):
                    try:
                        props = parse_frontmatter(note.read_text(encoding="utf-8"))
                    except (OSError, UnicodeError, ValueError):
                        continue
                    rows.append({"path": note.relative_to(root).as_posix(), "properties": props,
                                 "tags": props.get("tags", [])})
        for row in rows:
            props = row.get("properties") or {}
            tags = row.get("tags", props.get("tags", []))
            if isinstance(tags, str):
                tags = [tag.strip() for tag in tags.split(",")]
            if ORIGINAL_TAG not in tags:
                continue
            doc_id = str(props.get("document_id") or "")
            source = str(props.get("source_file") or "")
            if not _ID.fullmatch(doc_id) or not source:
                continue
            path = contained_path(root, root / source)
            note_rel = str(row.get("path") or "")
            note = contained_path(root, root / note_rel) if note_rel else None
            if (path is None or not path.is_file() or path.suffix.lower() not in _EXTS
                    or note is None or not note.is_file() or note.suffix.lower() != ".md"):
                continue
            out.append({
                "id": doc_id, "title": str(props.get("title") or path.stem),
                "format": path.suffix.lower()[1:], "source_file": source,
                "source_name": str(props.get("source_name") or path.name),
                "sha256": str(props.get("source_sha256") or ""),
                "note_path": note_rel,
            })
        return out

    def _original(self, doc_id: str) -> dict | None:
        if not _ID.fullmatch(doc_id):
            return None
        return next((r for r in self._original_rows() if r["id"] == doc_id), None)

    def _original_source(self, doc: dict) -> Path | None:
        root = Path(self.vault_root)
        path = contained_path(root, root / doc["source_file"])
        return path if path and path.is_file() else None

    @staticmethod
    def _source_sha(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def _original_detail(self, doc: dict) -> dict:
        path = self._original_source(doc)
        actual = self._source_sha(path) if path else ""
        changed = actual != doc["sha256"]
        note = Path(self.vault_root) / doc["note_path"]
        try:
            text = note.read_bytes().decode("utf-8")
        except (OSError, UnicodeError):
            text = ""
        annotations = [a.to_dict() for a in read_annotations(text, actual)]
        if changed:
            for ann in annotations:
                ann["needs_relocation"] = True
        return {**doc, "source_changed": changed, "annotations": annotations,
                "progress": self.state_data.get("original_progress", {}).get(doc["id"], {})}

    async def _write_original_note(self, path: str, text: str) -> None:
        target = contained_path(Path(self.vault_root), Path(self.vault_root) / path)
        if target is None:
            raise ValueError("note path outside vault")
        await asyncio.to_thread(atomic_write_bytes, target, text.encode("utf-8"))
        self.vault_force_index(path)

    @web_route("GET", "/api/originals")
    async def api_originals(self, request):
        query = request.query_params.get("q", "").strip().casefold()
        rows = self._original_rows()
        if query:
            rows = [r for r in rows if query in r["title"].casefold()]
        rows.sort(key=lambda r: r["title"].casefold())
        return {"books": [{**r, "progress": self.state_data.get("original_progress", {}).get(r["id"], {})} for r in rows]}

    @web_route("POST", "/api/originals")
    async def api_import_original(self, request):
        form = await request.form()
        upload = form.get("file")
        if upload is None or not hasattr(upload, "read"):
            return JSONResponse({"error": "file required"}, status_code=400)
        filename = str(getattr(upload, "filename", "") or "book.txt")
        suffix = Path(filename).suffix.lower()
        if suffix not in _EXTS:
            return JSONResponse({"error": "only EPUB and TXT are supported"}, status_code=400)
        data = await upload.read(MAX_IMPORT_BYTES + 1)
        if not data or len(data) > MAX_IMPORT_BYTES:
            return JSONResponse({"error": "empty or oversized file"}, status_code=400)
        if suffix == ".epub" and not zipfile.is_zipfile(io.BytesIO(data)):
            return JSONResponse({"error": "invalid EPUB archive"}, status_code=400)
        if suffix == ".txt":
            try:
                data.decode("utf-8-sig")
            except UnicodeDecodeError:
                return JSONResponse({"error": "TXT must be UTF-8"}, status_code=400)
        digest = hashlib.sha256(data).hexdigest()
        async with self.write_lock("original-import"):
            existing = next((r for r in self._original_rows() if r["sha256"] == digest), None)
            if existing:
                return {"ok": True, "existing": True, "book": self._original_detail(existing)}
            doc_id = uuid.uuid4().hex
            title = sanitize_title(str(form.get("title") or "").strip() or Path(filename).stem)
            source_rel = f"{self.vault_config('books_dir', DEFAULT_BOOKS_DIR).strip('/')}/_originals/{doc_id}{suffix}"
            source_path = contained_path(Path(self.vault_root), Path(self.vault_root) / source_rel)
            if source_path is None:
                return JSONResponse({"error": "invalid source path"}, status_code=400)
            note_dir = str(self.vault_config("notes_dir", DEFAULT_NOTES_DIR)).strip("/")
            note_rel = f"{note_dir}/{title}-{doc_id[:8]}.md"
            source_path.parent.mkdir(parents=True, exist_ok=True)
            await asyncio.to_thread(atomic_write_bytes, source_path, data)
            try:
                self.vault_create_note(note_rel, {
                    "title": title, "tags": [ORIGINAL_TAG], "document_id": doc_id,
                    "source_file": source_rel, "source_name": Path(filename).name,
                    "source_sha256": digest, "imported": _now(),
                }, "## Highlights\n")
            except Exception:
                source_path.unlink(missing_ok=True)
                raise
            self.vault_force_index(note_rel)
        await self.emit("reader:book_imported", {"id": doc_id, "title": title, "source_ext": suffix})
        doc = self._original(doc_id)
        return {"ok": True, "existing": False, "book": self._original_detail(doc)}

    @web_route("GET", "/api/originals/{doc_id}")
    async def api_original(self, request):
        doc = self._original(request.path_params["doc_id"])
        if not doc:
            return JSONResponse({"error": "book not found"}, status_code=404)
        return self._original_detail(doc)

    @web_route("GET", "/api/originals/{doc_id}/file")
    async def api_original_file(self, request):
        doc = self._original(request.path_params["doc_id"])
        path = self._original_source(doc) if doc else None
        if not path:
            return JSONResponse({"error": "book not found"}, status_code=404)
        if self._source_sha(path) != doc["sha256"]:
            return JSONResponse({"error": "source changed; reimport to create a new edition"}, status_code=409)
        mime = "application/epub+zip" if doc["format"] == "epub" else "text/plain; charset=utf-8"
        return FileResponse(path, media_type=mime, filename=doc["source_name"], headers={"ETag": '"' + doc["sha256"] + '"'})

    def _annotation_input(self, body: dict, doc: dict, ann_id: str) -> BookAnnotation | str:
        kind = body.get("kind", "highlight")
        quote = str(body.get("quote") or "")
        note = str(body.get("note") or "").strip()
        locator = body.get("locator")
        if kind not in ("highlight", "bookmark") or (kind == "highlight" and not quote.strip()):
            return "highlight needs selected text"
        if len(quote) > 4000 or len(note) > 4000 or not isinstance(locator, dict):
            return "invalid annotation"
        if doc["format"] == "epub" and not isinstance(locator.get("href"), str):
            return "EPUB locator needs href"
        if doc["format"] == "txt" and not (isinstance(locator.get("start"), int) and isinstance(locator.get("end"), int)
                                               and 0 <= locator["start"] <= locator["end"]):
            return "TXT locator needs start and end"
        if doc["format"] == "txt":
            source = self._original_source(doc)
            if source is None:
                return "source missing"
            text = source.read_bytes().decode("utf-8-sig").encode("utf-16-le")
            start, end = locator["start"] * 2, locator["end"] * 2
            if end > len(text):
                return "TXT range outside source"
            if kind == "highlight":
                try:
                    selected = text[start:end].decode("utf-16-le")
                except UnicodeDecodeError:
                    return "TXT range splits a character"
                if selected != quote:
                    return "TXT range does not match selected text"
        if len(str(locator)) > 12000:
            return "locator too large"
        return BookAnnotation(ann_id, kind, quote, note, locator, doc["sha256"])

    # idempotent: a phone that got no answer sends the same annotation again with the same key
    @web_route("POST", "/api/originals/{doc_id}/annotations", idempotent=True)
    async def api_original_annotation_add(self, request):
        doc = self._original(request.path_params["doc_id"])
        if not doc:
            return JSONResponse({"error": "book not found"}, status_code=404)
        if self._original_detail(doc)["source_changed"]:
            return JSONResponse({"error": "source changed"}, status_code=409)
        body = await self.safe_json(request)
        ann = await self._add_original_annotation(doc, body)
        if isinstance(ann, str):
            return JSONResponse({"error": ann}, status_code=400)
        return {"ok": True, "annotation": ann.to_dict()}

    async def _add_original_annotation(self, doc: dict, body: dict) -> BookAnnotation | str:
        """Validate one annotation and write it into the original's companion
        note; the error text otherwise. The phone's route and the web copy's
        highlights both go through here, so both meet the same checks."""
        kind = body.get("kind", "highlight")
        # Off the loop: a TXT check reads the whole source (up to MAX_IMPORT_BYTES).
        ann = await asyncio.to_thread(self._annotation_input, body, doc,
                                      ("h-" if kind == "highlight" else "b-") + uuid.uuid4().hex[:12])
        if isinstance(ann, str):
            return ann
        async with self.note_lock(doc["note_path"]):
            path = Path(self.vault_root) / doc["note_path"]
            text = path.read_bytes().decode("utf-8")
            await self._write_original_note(doc["note_path"], upsert_annotation(text, ann))
        return ann

    async def _mirror_highlight_to_original(self, slug: str, paragraph_index: int,
                                            text: str, note: str) -> dict | None:
        """When ``slug`` is the web copy of an original, write a highlight made
        on it into the original's companion note too, so the phone lists it.
        None for an ordinary book; else {"saved": True} or {"saved": False,
        "reason"}. TXT only: an EPUB locator needs the EPUB's own chapter file
        (``href``), which the conversion to markdown does not keep."""
        book = self._resolve_slug(slug)
        if not book:
            return None
        meta, body = self._read_book_body(book)
        doc_id = str((meta or {}).get("original_document_id") or "")
        if not doc_id:
            return None
        doc = self._original(doc_id)
        if not doc:
            return {"saved": False, "reason": "the original is no longer on the shelf"}
        if doc["format"] != "txt":
            return {"saved": False, "reason": "highlights on an EPUB stay on the web"}
        source = self._original_source(doc)
        if source is None:
            return {"saved": False, "reason": "the original file is missing"}
        data = await asyncio.to_thread(source.read_bytes)
        if hashlib.sha256(data).hexdigest() != doc["sha256"]:
            return {"saved": False, "reason": "the original changed since it was shared"}
        try:
            # The phone reads the file as UTF-8 and drops a BOM; so must we, or
            # every offset is one unit late.
            source_text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            return {"saved": False, "reason": "the original is not UTF-8 text"}
        # Where the paragraph sits, as a fraction of the original. Its character
        # offset, not its index among the copy's paragraphs: the web shows only
        # a chapter book's first chapter, so index/count would place the end of
        # chapter 1 at the end of the whole file.
        before = _split_paragraphs(body)[:max(0, paragraph_index)]
        near = sum(len(p) + 2 for p in before) / max(1, len(source_text))
        found = txt_range(source_text, text, near)
        if not found:
            return {"saved": False, "reason": "the passage is not in the original text"}
        start, end, quote = found
        if len(quote) > 4000:  # _annotation_input's limit
            return {"saved": False, "reason": "the passage is too long to keep for the phone"}
        locator = {"start": start, "end": end}
        note_text = await asyncio.to_thread((Path(self.vault_root) / doc["note_path"]).read_text, "utf-8")
        if any(a.kind == "highlight" and a.locator == locator for a in read_annotations(note_text)):
            return {"saved": True}  # the phone already lists it; a second click adds nothing
        ann = await self._add_original_annotation(doc, {
            "kind": "highlight", "quote": quote, "note": note, "locator": locator})
        if isinstance(ann, str):
            return {"saved": False, "reason": ann}
        return {"saved": True}

    @web_route("PUT", "/api/originals/{doc_id}/annotations/{ann_id}")
    async def api_original_annotation_edit(self, request):
        doc = self._original(request.path_params["doc_id"])
        ann_id = request.path_params["ann_id"]
        if not doc or not _ANN_ID.fullmatch(ann_id):
            return JSONResponse({"error": "annotation not found"}, status_code=404)
        body = await self.safe_json(request)
        async with self.note_lock(doc["note_path"]):
            path = Path(self.vault_root) / doc["note_path"]
            text = path.read_bytes().decode("utf-8")
            old = next((a for a in read_annotations(text) if a.id == ann_id), None)
            if not old:
                return JSONResponse({"error": "annotation not found"}, status_code=404)
            ann = self._annotation_input({"kind": old.kind, "quote": body.get("quote", old.quote),
                                          "note": body.get("note", old.note), "locator": old.locator}, doc, ann_id)
            if isinstance(ann, str):
                return JSONResponse({"error": ann}, status_code=400)
            ann.source_sha256 = old.source_sha256
            await self._write_original_note(doc["note_path"], upsert_annotation(text, ann))
        return {"ok": True, "annotation": ann.to_dict()}

    @web_route("DELETE", "/api/originals/{doc_id}/annotations/{ann_id}")
    async def api_original_annotation_delete(self, request):
        doc = self._original(request.path_params["doc_id"])
        if not doc or not _ANN_ID.fullmatch(request.path_params["ann_id"]):
            return JSONResponse({"error": "annotation not found"}, status_code=404)
        async with self.note_lock(doc["note_path"]):
            text = (Path(self.vault_root) / doc["note_path"]).read_bytes().decode("utf-8")
            updated, removed = remove_annotation(text, request.path_params["ann_id"])
            if not removed:
                return JSONResponse({"error": "annotation not found"}, status_code=404)
            await self._write_original_note(doc["note_path"], updated)
        return {"ok": True}

    # ── Reading an original on the web ──────────────────────────────────
    # The web reads by paragraph, so an EPUB/TXT original opens there the way
    # an uploaded EPUB always has: converted once into a markdown Reader book.
    # The book's frontmatter names its original (`original_document_id`), which
    # is the record; `state.original_books` only caches it for the shelf.

    def _converted_slug(self, doc_id: str) -> str | None:
        """Slug of the Reader book made from this original, or None."""
        books = self._list_books()
        slugs = {b["slug"] for b in books}
        cached = self.state_data.get("original_books", {}).get(doc_id)
        if cached in slugs:
            return cached
        by_path = {b["path"]: b["slug"] for b in books}
        root = self._books_dir_rel().strip("/") + "/"
        for row in self.vault_query(original_document_id=doc_id):
            rel = str(row.get("path") or "").replace("\\", "/")
            if rel.startswith(root):
                slug = by_path.get(rel[len(root):].split("/", 1)[0])
                if slug:
                    return slug
        return None

    async def open_original_on_web(self, doc_id: str) -> dict:
        """The Reader book for an original. Returns {ok, slug} once a copy
        exists; the first call starts the conversion in the background and
        returns {ok, pending}, and the page asks again until the slug comes
        back. An EPUB can take minutes, longer than an HTTP request should
        wait (.claude/rules/debugging.md, long handler in HTTP request)."""
        doc = self._original(doc_id)
        if not doc:
            return {"error": "book not found"}
        jobs = self.__dict__.setdefault("_original_jobs", {})
        job = jobs.get(doc["id"])
        if job is not None:
            if job.get("running"):
                return {"ok": True, "pending": True}
            jobs.pop(doc["id"])
            if job.get("error"):
                return {"error": job["error"]}
        slug = self._converted_slug(doc["id"])
        if slug:
            self.state_data.setdefault("original_books", {})[doc["id"]] = slug
            return {"ok": True, "slug": slug}
        jobs[doc["id"]] = {"running": True}
        self.spawn_background(self._convert_original(doc), label=f"convert original {doc['id'][:8]}")
        return {"ok": True, "pending": True}

    async def _convert_original(self, doc: dict) -> None:
        """Convert an original once into a Reader book; the outcome goes into
        ``_original_jobs`` (spawn_background keeps no return value)."""
        job = self._original_jobs[doc["id"]]
        try:
            # One conversion per original, however many requests arrive.
            async with self.write_lock(f"original-web:{doc['id']}"):
                if self._converted_slug(doc["id"]):
                    return
                source = self._original_source(doc)
                if source is None:
                    raise ValueError("the original file is missing")
                if await asyncio.to_thread(self._source_sha, source) != doc["sha256"]:
                    raise ValueError("the source changed; share the book again to read the new edition")
                md, _warnings = await self._convert_to_markdown(source, source.suffix.lower())
                if len(md.strip()) < MIN_USEFUL_CHARS:
                    raise ValueError("conversion produced no readable text")
                book = self._write_book(md, doc["title"], doc.get("source_name") or source.name,
                                        {"original_document_id": doc["id"]})
                self.state_data.setdefault("original_books", {})[doc["id"]] = book["slug"]
                self.save_state(self.state_data)
        except ValueError as e:
            job["error"] = str(e)
        except Exception as e:  # noqa: BLE001 — reported to the page, logged in full
            self.log_error(f"reader: converting original {doc['id'][:8]} failed: {e}")
            job["error"] = "the conversion failed"
        finally:
            job["running"] = False

    @web_route("POST", "/api/originals/{doc_id}/open")
    async def api_open_original(self, request):
        return await self.open_original_on_web(request.path_params["doc_id"])

    @web_route("POST", "/api/originals/{doc_id}/progress")
    async def api_original_progress(self, request):
        doc = self._original(request.path_params["doc_id"])
        if not doc:
            return JSONResponse({"error": "book not found"}, status_code=404)
        if self._original_detail(doc)["source_changed"]:
            return JSONResponse({"error": "source changed; reimport to create a new edition"}, status_code=409)
        body = await self.safe_json(request)
        locator = body.get("locator")
        if not isinstance(locator, dict) or len(str(locator)) > 12000:
            return JSONResponse({"error": "invalid locator"}, status_code=400)
        progress = {"locator": locator, "updated": _now()}
        self.state_data.setdefault("original_progress", {})[doc["id"]] = progress
        self.save_state(self.state_data)
        return {"ok": True, "progress": progress}
