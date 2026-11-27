"""PDF Reader — read any vault PDF and keep every annotation in one companion note.

The companion note is the source of truth (see ``notes.py``): this app reads
annotations out of its `## Highlights` section and writes them back there. A
Library paper's own note doubles as its companion, so Library and the reader
never hold two copies of one highlight.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import time
from datetime import date
from pathlib import Path

from emptyos.sdk import BaseApp, atomic_write_text, cli_command, web_route
from emptyos.sdk.utils import contained_path

from .notes import (
    COLOR_MARKERS,
    COLOR_NAMES,
    COMPANION_TAG,
    TYPES,
    Annotation,
    companion_frontmatter,
    companion_path,
    new_id,
    read_annotations,
    remove_from_note,
    sub_note_counts,
    title_from_pdf,
    upsert_in_note,
)

log = logging.getLogger("emptyos.pdf-reader")

DEFAULT_NOTES_DIR = "30_Resources/Reading"
PAGE_THEMES = ("light", "sepia", "dark")
LIBRARY_PAPER_TAG = "paper"

# Caps on one annotation, so one bullet stays a line a person can scroll past.
# Worst case ≈ 2×4 000 text + 20×60 tags + 200 rects×~30 + 2 000 points×~16
# ≈ 50 K characters (up to ~66 KB of UTF-8 when the text is CJK). A long
# quote is a paragraph or two; a pen note is a few strokes.
# Raise them when a real annotation hits one.
MAX_TEXT = 4000
MAX_TAGS = 20
MAX_TAG_LEN = 60
MAX_RECTS = 200          # one rect per selected line: a full dense page is ~60
MAX_INK_POINTS = 2000    # total over all strokes, after the client's thinning
# A selection can graze the page edge by a rounding hair; beyond that it is
# not on the page.
EDGE_SLACK = 0.01


class PdfReaderApp(BaseApp):

    # ── config ────────────────────────────────────────────────────────────

    def notes_dir(self) -> str:
        """Vault folder for companion notes of PDFs that have no note yet."""
        return str(self.vault_config("notes_dir", DEFAULT_NOTES_DIR) or DEFAULT_NOTES_DIR).replace("\\", "/").strip("/")

    def _link_base(self) -> str:
        # Machine fact: an absolute origin (e.g. http://host:9000) that makes
        # the note's page links clickable from an external markdown editor.
        # Empty = relative links, which work inside EmptyOS.
        return str(self.app_config("link_base", "") or "")

    def _default_color(self) -> str:
        name = str(self.setting_or_config("pdf-reader.default_color", "yellow") or "")
        return COLOR_NAMES.get(name, name if name in COLOR_MARKERS else "y")

    # ── PDF paths ─────────────────────────────────────────────────────────

    def resolve_pdf(self, raw) -> tuple[str, str | None]:
        """Caller-supplied path → (vault-relative posix path, error)."""
        if not isinstance(raw, str):
            return "", "path must be text"
        rel = raw.strip().replace("\\", "/")
        if not rel:
            return "", "path required"
        if not rel.lower().endswith(".pdf"):
            return "", "not a PDF"
        # An absolute path (/home/…, \\server\…, D:/…) is refused the same way
        # on every OS (rule 20). Stripping its leading slash read a Linux path
        # as vault-relative ("no such PDF") where Windows refused it.
        if rel.startswith("/") or (len(rel) > 1 and rel[0].isalpha() and rel[1] == ":"):
            return "", "path outside the vault"
        root = Path(self.vault_root)
        target = contained_path(root, root / rel)
        if target is None:
            return "", "path outside the vault"
        if not target.is_file():
            return "", "no such PDF"
        # canonical form, so `a/../b.pdf` and `b.pdf` name one companion note
        return target.resolve().relative_to(root.resolve()).as_posix(), None

    def _scan_pdfs(self) -> list[dict]:
        # Rule 1 exception: no capability lists binary files in the vault
        # (search's `files` domain is an operator-only, opt-in index).
        root = Path(self.vault_root)
        out = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            for name in filenames:
                if not name.lower().endswith(".pdf"):
                    continue
                full = Path(dirpath) / name
                try:
                    st = full.stat()
                except OSError:
                    continue
                out.append({
                    "path": full.relative_to(root).as_posix(),
                    "name": name, "size": st.st_size, "mtime": int(st.st_mtime),
                })
        out.sort(key=lambda r: r["mtime"], reverse=True)
        return out

    async def list_pdfs(self, query: str = "") -> list[dict]:
        """Every PDF in the vault (newest first), with its companion note and
        reading progress. Scanned on each call (~0.4 s over a 134k-file vault,
        measured 2026-11-09): a cached list hid a PDF added a moment ago."""
        pdfs = await asyncio.to_thread(self._scan_pdfs)
        companions = self._companion_map()
        progress = self._load_progress() or {}
        q = (query or "").strip().lower()
        out = []
        for r in pdfs:
            if q and q not in r["path"].lower():
                continue
            c = companions.get(pdf_key(r["path"])) or {}
            out.append({**r, "companion": c.get("path", ""), "title": c.get("title", ""),
                        "progress": progress.get(pdf_key(r["path"]))})
        return out

    async def reading_positions(self) -> list[dict]:
        """PDFs that have a saved reading position and still exist, with their
        companion title: {path, title, page, pages, updated (epoch s)}. No vault
        file scan: it reads progress.json, asks the index for companion titles,
        and checks each saved PDF exists (off the event loop), so another app
        (the Reader's shelf, via ``call_app``) can ask on every page load."""
        companions = self._companion_map()  # index reads stay on the loop
        return await asyncio.to_thread(self._positions_on_disk, companions)

    def _positions_on_disk(self, companions: dict) -> list[dict]:
        progress = self._load_progress() or {}
        root = Path(self.vault_root)
        out = []
        for key, entry in progress.items():
            path = entry["path"]
            full = contained_path(root, root / path)  # the file is hand-editable
            if full is None or not full.is_file():
                continue
            out.append({"path": path, "title": (companions.get(key) or {}).get("title", ""),
                        "page": entry["page"], "pages": entry["pages"], "updated": entry["updated"]})
        return out

    # ── reading progress (machine bookkeeping → data/, not the vault) ─────

    def _progress_path(self) -> Path:
        return self.data_dir / "progress.json"

    def _load_progress(self) -> dict | None:
        """Saved positions keyed by ``pdf_key``, {} when there are none yet, or
        None when the file exists but cannot be read — a caller must not save
        over it then, or one bad read would wipe every other PDF's place.
        Entries of the wrong shape (a hand edit) are dropped, not passed on."""
        path = self._progress_path()
        if not path.exists():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            log.warning("pdf-reader: %s is unreadable; reading positions are not saved until it is fixed", path)
            return None
        if not isinstance(data, dict):
            return None
        return {k: v for k, v in data.items() if _valid_entry(v)}

    def _save_progress(self, data: dict) -> None:
        # Entries whose PDF is gone (deleted, renamed) are pruned on every save,
        # so the file does not grow forever.
        root = Path(self.vault_root)
        kept = {k: v for k, v in data.items() if (root / v["path"]).is_file()}
        atomic_write_text(self._progress_path(), json.dumps(kept, ensure_ascii=False))

    # ── companion note ────────────────────────────────────────────────────

    def _note_exists(self, note: str) -> bool:
        return bool(note) and (Path(self.vault_root) / note).is_file()

    def _companion_map(self) -> dict[str, dict]:
        """``pdf_key`` → {path, title} of its companion note. A Library paper
        wins over a reading note; a note missing on disk (stale index) is
        skipped. Keyed by the OS's own case rule, because Library stores
        `local_pdf` as typed: on Windows `Papers/X.pdf` and `papers/x.pdf` are
        one file, on Linux they are two."""
        out: dict[str, dict] = {}
        for tag, key in ((COMPANION_TAG, "source_pdf"), (LIBRARY_PAPER_TAG, "local_pdf")):
            for row in self.vault_query(tags=[tag]):
                pdf = str((row.get("properties") or {}).get(key) or "").replace("\\", "/").lstrip("/")
                if pdf and self._note_exists(row["path"]):
                    title = (row.get("properties") or {}).get("title") or ""
                    out[pdf_key(pdf)] = {"path": row["path"], "title": str(title)}
        return out

    def find_companion(self, pdf_rel: str) -> str:
        """The note that holds this PDF's annotations, or "" if none yet."""
        return (self._companion_map().get(pdf_key(pdf_rel)) or {}).get("path", "")

    async def ensure_companion(self, pdf_rel: str) -> tuple[str, bool]:
        """(companion path, created?) — creates the note on first annotation,
        never over an existing file."""
        async with self.write_lock(f"companion:{pdf_key(pdf_rel)}"):
            existing = self.find_companion(pdf_rel)
            if existing:
                return existing, False
            folder = self.notes_dir()
            taken = {row["path"] for row in self.vault_query(folder=folder)}
            # The index can lag a file written moments ago, so the folder's own
            # listing counts too. companion_path compares without case on every
            # OS: on Linux `exists()` would miss `x.md` beside `X.md`, and the
            # pair would then collide when the vault is opened on Windows.
            prefix = (folder or "").replace("\\", "/").strip("/")
            here = Path(self.vault_root) / prefix
            if here.is_dir():
                taken |= {f"{prefix}/{p.name}" if prefix else p.name for p in here.iterdir()}
            # filename = the PDF's own name, so the note is easy to find beside
            # it (and a test fixture's prefix survives for the leak guard);
            # the readable title lives in frontmatter
            rel = companion_path(folder, Path(pdf_rel).stem, taken)
            self.vault_create_note(rel, companion_frontmatter(pdf_rel, title_from_pdf(pdf_rel)), "## Highlights\n")
        await self.emit("pdf-reader:companion_created", {"pdf": pdf_rel, "note": rel})
        return rel, True

    def _read_note(self, note: str) -> str | None:
        """The note's exact text, or None if it is gone. Read raw rather than
        via `self.read`: that capability normalises line endings, and an edit
        must hand back every byte it did not change."""
        try:
            return (Path(self.vault_root) / note).read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError):
            return None

    async def _write_note(self, note: str, text: str) -> None:
        await self.write(str(Path(self.vault_root) / note), text, atomic=True)
        self.vault_force_index(note)

    # ── annotation input ──────────────────────────────────────────────────

    def _annotation_from(self, body: dict, ann_id: str, base: Annotation | None = None) -> tuple[Annotation | None, str | None]:
        """Validate a request body into an Annotation (merged over ``base``)."""
        a = Annotation(**base.to_dict()) if base else Annotation(
            id=ann_id, color=self._default_color(), date=date.today().isoformat())
        a.id, a.legacy = ann_id, False
        if "type" in body:
            if body["type"] not in TYPES:
                return None, f"type must be one of {', '.join(TYPES)}"
            a.type = body["type"]
        if "page" in body:
            page = body["page"]
            if isinstance(page, bool) or not isinstance(page, (int, float)) or not math.isfinite(page) or page != int(page):
                return None, "page must be a whole number"
            if page < 1:
                return None, "page must be 1 or more"
            a.page = int(page)
        if "color" in body:
            if not isinstance(body["color"], str) or body["color"] not in COLOR_MARKERS:
                return None, f"color must be one of {', '.join(COLOR_MARKERS)}"
            a.color = body["color"]
        for key in ("quote", "comment"):
            if key in body:
                if not isinstance(body[key], str):
                    return None, f"{key} must be text"
                if len(body[key]) > MAX_TEXT:
                    return None, f"{key} is longer than {MAX_TEXT} characters"
                setattr(a, key, body[key])
        if "tags" in body:
            tags = body["tags"]
            if isinstance(tags, str):
                tags = tags.split(",")
            if not isinstance(tags, list) or not all(isinstance(t, str) for t in tags):
                return None, "tags must be a list of text"
            tags = [t for t in tags if t.strip()]
            if len(tags) > MAX_TAGS or any(len(t) > MAX_TAG_LEN for t in tags):
                return None, f"at most {MAX_TAGS} tags of {MAX_TAG_LEN} characters"
            a.tags = tags
        try:
            if "rects" in body:
                a.rects = _unit_boxes(body["rects"], 4, MAX_RECTS)
            if "offsets" in body:
                offs = body["offsets"] or []
                if not isinstance(offs, list) or len(offs) > 2 or not all(
                        isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in offs):
                    raise ValueError("offsets must be two whole numbers")
                a.offsets = offs
            if "point" in body:
                a.point = _unit_boxes([body["point"]], 2, 1)[0] if body["point"] else []
            if "strokes" in body:
                strokes = body["strokes"] or []
                if not isinstance(strokes, list):
                    raise ValueError("strokes must be a list")
                # every stroke needs a point, so the point cap also caps the
                # stroke count (checked first: a huge list is refused unread)
                if len(strokes) > MAX_INK_POINTS or not all(isinstance(s, list) and s for s in strokes):
                    raise ValueError(f"each stroke needs a point, at most {MAX_INK_POINTS} points in a drawing")
                a.strokes = [_unit_boxes(s, 2, MAX_INK_POINTS) for s in strokes]
                if sum(len(s) for s in a.strokes) > MAX_INK_POINTS:
                    raise ValueError(f"at most {MAX_INK_POINTS} points in a drawing")
        except (TypeError, ValueError, OverflowError) as e:
            return None, f"bad geometry: {e}"
        # A new highlight must say what it marks. An edit may keep a bullet
        # that has neither (an old Library line with no quote, or one whose
        # quote was deleted by hand) — unless the edit itself clears them.
        if a.type in ("hl", "ul") and not (a.quote.strip() or a.rects) and (
                base is None or "quote" in body or "rects" in body or "type" in body):
            return None, "a highlight needs a quote or a selection"
        if a.type == "ink" and not a.strokes:
            return None, "a drawing needs at least one stroke"
        return a, None

    # ── Web API ───────────────────────────────────────────────────────────

    @web_route("GET", "/api/pdfs")
    async def api_pdfs(self, request):
        return {"pdfs": await self.list_pdfs(request.query_params.get("q", ""))}

    @web_route("GET", "/api/prefs")
    async def api_prefs(self, request):
        theme = str(self.setting_or_config("pdf-reader.page_theme", "light") or "light")
        return {"page_theme": theme if theme in PAGE_THEMES else "light",
                "default_color": self._default_color()}

    @web_route("GET", "/api/progress")
    async def api_progress(self, request):
        pdf, err = self.resolve_pdf(request.query_params.get("path", ""))
        if err:
            return {"error": err}
        data = self._load_progress()
        out = {"path": pdf, "progress": (data or {}).get(pdf_key(pdf))}
        if data is None:
            out["warning"] = "The reading-position file is unreadable, so this PDF opens at page 1."
        return out

    @web_route("POST", "/api/progress")
    async def api_save_progress(self, request):
        body = await self.safe_json(request)
        pdf, err = self.resolve_pdf(body.get("path", ""))
        if err:
            return {"error": err}
        page, pages = body.get("page"), body.get("pages")
        if not all(isinstance(v, int) and not isinstance(v, bool) for v in (page, pages)) or not 1 <= page <= pages:
            return {"error": "page and pages must be whole numbers, 1 ≤ page ≤ pages"}
        entry = {"path": pdf, "page": page, "pages": pages, "updated": int(time.time())}
        async with self.write_lock("progress"):
            data = self._load_progress()
            if data is None:
                return {"error": "the reading-position file is unreadable; not overwriting it"}
            data[pdf_key(pdf)] = entry
            # fsync off the event loop; the lock keeps saves in order meanwhile
            await asyncio.to_thread(self._save_progress, data)
        return {"ok": True, "progress": entry}

    @web_route("GET", "/api/doc")
    async def api_doc(self, request):
        pdf, err = self.resolve_pdf(request.query_params.get("path", ""))
        if err:
            return {"error": err}
        note = self.find_companion(pdf)
        text = self._read_note(note) if note else ""
        title = (self.vault_get_properties(note).get("title") if note else "") or title_from_pdf(pdf)
        subs = sub_note_counts(text or "")
        return {
            "path": pdf,
            "title": str(title),
            "companion": note,
            # sub_notes: indented lines under the bullet, which a delete takes with it
            "annotations": [{**a.to_dict(), "sub_notes": subs.get(a.id, 0)} for a in read_annotations(text or "")],
        }

    @web_route("POST", "/api/annotations")
    async def api_add(self, request):
        body = await self.safe_json(request)
        pdf, err = self.resolve_pdf(body.get("path", ""))
        if err:
            return {"error": err}
        # Validate before touching the vault: a refused annotation must not
        # leave an empty companion note behind.
        ann, err = self._annotation_from(body, "")
        if err:
            return {"error": err}
        note, _created = await self.ensure_companion(pdf)
        async with self.note_lock(note):
            text = self._read_note(note)
            if text is None:
                return {"error": "the companion note could not be read"}
            ann.id = new_id(ann.type, {a.id for a in read_annotations(text)})
            await self._write_note(note, upsert_in_note(text, ann, pdf, link_base=self._link_base()))
        await self.emit("pdf-reader:annotation_added", {"pdf": pdf, "note": note, "id": ann.id, "type": ann.type})
        return {"ok": True, "companion": note, "annotation": ann.to_dict()}

    @web_route("PATCH", "/api/annotations/{ann_id}")
    async def api_update(self, request):
        ann_id = request.path_params.get("ann_id", "")
        body = await self.safe_json(request)
        pdf, err = self.resolve_pdf(body.get("path", ""))
        if err:
            return {"error": err}
        note = self.find_companion(pdf)
        if not note:
            return {"error": "no such annotation"}
        async with self.note_lock(note):
            text = self._read_note(note)
            if text is None:
                return {"error": "the companion note could not be read"}
            current = next((a for a in read_annotations(text) if a.id == ann_id), None)
            if current is None:
                return {"error": "no such annotation"}
            ann, err = self._annotation_from(body, ann_id, base=current)
            if err:
                return {"error": err}
            await self._write_note(note, upsert_in_note(text, ann, pdf, link_base=self._link_base()))
        return {"ok": True, "annotation": ann.to_dict()}

    @web_route("DELETE", "/api/annotations/{ann_id}")
    async def api_delete(self, request):
        ann_id = request.path_params.get("ann_id", "")
        pdf, err = self.resolve_pdf(request.query_params.get("path", ""))
        if err:
            return {"error": err}
        note = self.find_companion(pdf)
        if not note:
            return {"error": "no such annotation"}
        async with self.note_lock(note):
            text = self._read_note(note)
            if text is None:
                return {"error": "the companion note could not be read"}
            new_text, removed = remove_from_note(text, ann_id)
            if not removed:
                return {"error": "no such annotation"}
            await self._write_note(note, new_text)
        await self.emit("pdf-reader:annotation_removed", {"pdf": pdf, "note": note, "id": ann_id})
        # lines_removed > 1 means the user's indented sub-notes went with it
        return {"ok": True, "lines_removed": removed}

    # ── CLI ───────────────────────────────────────────────────────────────

    @cli_command("list")
    async def cli_list(self, query: str = ""):
        for r in await self.list_pdfs(query):
            mark = "📝" if r["companion"] else "  "
            print(f"{mark} {r['path']}")


def pdf_key(path: str) -> str:
    """The key one PDF is known by in progress.json and the companion map:
    the OS's own case rule (Windows: case-insensitive; Linux: exact)."""
    return os.path.normcase(path.replace("\\", "/").lstrip("/"))


def _valid_entry(v) -> bool:
    return (isinstance(v, dict) and isinstance(v.get("path"), str)
            and all(isinstance(v.get(k), int) and not isinstance(v.get(k), bool) for k in ("page", "pages", "updated"))
            and 1 <= v["page"] <= v["pages"])


def _unit_boxes(items, width: int, cap: int) -> list[list[float]]:
    """A list of ``width``-number lists, each value a fraction of the page (0..1)."""
    if not isinstance(items, list):
        raise ValueError("expected a list")
    if len(items) > cap:
        raise ValueError(f"at most {cap} items")
    out = []
    for item in items:
        if not isinstance(item, (list, tuple)) or len(item) != width:
            raise ValueError(f"each item needs {width} numbers")
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in item):
            raise ValueError("coordinates must be numbers")
        vals = [float(v) for v in item]
        if any(not math.isfinite(v) or v < -EDGE_SLACK or v > 1 + EDGE_SLACK for v in vals):
            raise ValueError("coordinates must be fractions of the page (0..1)")
        out.append([min(1.0, max(0.0, v)) for v in vals])
    return out
