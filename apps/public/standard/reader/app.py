"""Reader — read books with AI scene visualization, concept map, and dictionary lookup.

Books live in the vault as markdown (single file per book, or a directory of
chapters). Reading position lives in ``data/apps/reader/state.json``; highlights
live in vault notes. Scene visuals + concept maps are generated
on demand via the ``draw`` and ``think`` capabilities and cached per book.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from emptyos.sdk import (
    BaseApp,
    cli_command,
    parse_frontmatter,
    strip_frontmatter,
    web_route,
)

from ._helpers import (
    DEFAULT_BOOKS_DIR,
    DEFAULT_NOTES_DIR,
    _slugify,
    _split_paragraphs,
    _paragraph_ranges,
    _legacy_highlight_sections,
)
from .branching import BranchingMixin
from .importing import ImportingMixin
from .narration import NarrationMixin
from .originals import OriginalsMixin
from .presence import PresenceMixin
from .production import ProductionMixin
from .scenes import ScenesMixin
from .shelf import ShelfMixin, book_row

log = logging.getLogger("emptyos.reader")


READER_PASSAGE_QA_SYSTEM = (
    "You are a reading companion. Given a single passage from a book and "
    "a question (or no question, in which case unpack the passage), respond "
    "in 3-6 plain-prose sentences that name the passage's main idea and any "
    "important subtext.\n\n"
    "Do NOT:\n"
    "- Use bullet points, headings, or markdown.\n"
    "- Quote the passage back at length — paraphrase a key phrase only when "
    "  needed to anchor the answer.\n"
    "- Speculate beyond what the passage supports — say 'unclear' instead.\n"
    "- Add a 'In summary' or 'In conclusion' tail."
)


class ReaderApp(
    OriginalsMixin, ImportingMixin, BranchingMixin, ScenesMixin, ProductionMixin, ShelfMixin,
    NarrationMixin, PresenceMixin, BaseApp,
):
    async def setup(self):
        await super().setup()
        self.state_data = self.load_state(
            {
                "current": None,
                "progress": {},
                "original_progress": {},
                "scene_cache": {},
                "concept_cache": {},
                "world_cards": {},
                "presence_maps": {},
                "voice_maps": {},  # {slug: {character_name: voice_id}}
                "playthroughs": {},  # {story_slug: {run_state, started, updated}}
            }
        )
        self.state_data.setdefault("world_cards", {})
        self.state_data.setdefault("presence_maps", {})
        self.state_data.setdefault("voice_maps", {})
        self.state_data.setdefault("playthroughs", {})
        # Drop legacy scene_cache entries that hold raw ComfyUI filenames — they
        # were never web-accessible. New entries hold "/reader/scene/<file>" URLs.
        sc = self.state_data.get("scene_cache", {})
        stale = [k for k, v in sc.items() if not (isinstance(v, str) and v.startswith("/reader/scene/"))]
        if stale:
            for k in stale:
                sc.pop(k, None)
            self.save_state(self.state_data)

    # ── Helpers ──────────────────────────────────────────────────

    def _books_dir_rel(self) -> str:
        return self.vault_config("books_dir", DEFAULT_BOOKS_DIR)

    def _books_dir(self) -> Path | None:
        return self.vault_config_path("books_dir", DEFAULT_BOOKS_DIR)

    def _list_books(self) -> list[dict]:
        d = self._books_dir()
        if not d or not d.exists():
            return []
        out = []
        for entry in sorted(d.iterdir()):
            if entry.name.startswith(("_", ".")):
                continue
            if entry.is_file() and entry.suffix.lower() == ".md":
                out.append({"slug": _slugify(entry.stem), "title": entry.stem, "path": entry.name, "kind": "file"})
            elif entry.is_dir():
                # directory of chapter files
                chapters = sorted(c.name for c in entry.glob("*.md") if not c.name.startswith("_"))
                if chapters:
                    out.append({"slug": _slugify(entry.name), "title": entry.name, "path": entry.name, "kind": "dir", "chapters": chapters})
        return out

    def _resolve_slug(self, slug: str) -> dict | None:
        for b in self._list_books():
            if b["slug"] == slug:
                return b
        return None

    def _read_book_body(self, book: dict, chapter: str | None = None) -> tuple[dict, str]:
        rel = f"{self._books_dir_rel()}/{book['path']}"
        if book["kind"] == "dir":
            ch = chapter or (book.get("chapters") or [""])[0]
            if not ch:
                return {}, ""
            rel = f"{rel}/{ch}"
        full = self.vault_root / rel
        if not full.exists():
            return {}, ""
        raw = full.read_text(encoding="utf-8", errors="replace")
        return parse_frontmatter(raw), strip_frontmatter(raw)

    # ── Public methods (callable via self.call_app) ──────────────

    async def list_books(self) -> list[dict]:
        return self._list_books()

    async def open_book(self, slug: str, chapter: str | None = None) -> dict:
        book = self._resolve_slug(slug)
        if not book:
            return {"error": f"book '{slug}' not found"}
        meta, body = self._read_book_body(book, chapter)
        paras = _split_paragraphs(body)
        source_path = f"{self._books_dir_rel()}/{book['path']}"
        selected_chapter = chapter or ""
        if book["kind"] == "dir":
            selected_chapter = chapter or (book.get("chapters") or [""])[0]
            source_path = f"{source_path}/{selected_chapter}" if selected_chapter else ""
        paragraph_ranges = _paragraph_ranges(body, paras)
        progress = self.state_data["progress"].get(slug, {})
        self.state_data["current"] = {"slug": slug, "chapter": chapter}
        self.save_state(self.state_data)
        await self.emit(
            "reader:opened",
            {"slug": slug, "title": book["title"], "chapter": chapter},
        )
        return {
            "slug": slug,
            "title": book["title"],
            "kind": book["kind"],
            "chapters": book.get("chapters", []),
            "chapter": chapter,
            "resolved_chapter": selected_chapter,
            "frontmatter": meta,
            "paragraphs": paras,
            "body_markdown": body,
            "source_path": source_path,
            "paragraph_ranges": paragraph_ranges,
            "progress": progress,
        }

    async def set_progress(self, slug: str, paragraph: int, chapter: str | None = None,
                           total: int | None = None) -> dict:
        # Refuse what would leave a row no reader can open: an entry under an
        # empty or unknown slug shows on the home "Currently reading" panel
        # as a blank line linking to /reader/#.
        if not isinstance(slug, str) or not slug or self._resolve_slug(slug) is None:
            return {"error": f"no book '{slug}'"}
        if isinstance(paragraph, bool) or not isinstance(paragraph, int) or paragraph < 0:
            return {"error": "paragraph must be a whole number, 0 or more"}
        if chapter is not None and not isinstance(chapter, str):
            return {"error": "chapter must be text"}
        # The paragraph count of what is open, so the shelf can show how far
        # in a reader is; optional (a client that does not send it shows ¶ N).
        if total is not None and (isinstance(total, bool) or not isinstance(total, int)
                                  or total < 1 or paragraph >= total):
            return {"error": "total must be a whole number above paragraph"}
        prog = self.state_data["progress"].setdefault(slug, {})
        prog["paragraph"] = int(paragraph)
        if chapter is not None:
            prog["chapter"] = chapter
        if total is not None:
            prog["total"] = total
        else:
            prog.pop("total", None)  # a count saved with another position no longer applies
        prog["updated"] = datetime.now(timezone.utc).isoformat()
        self.save_state(self.state_data)
        await self.emit("reader:progress", {"slug": slug, "paragraph": int(paragraph), "chapter": chapter})
        return {"ok": True, "progress": prog}


    async def highlight(self, slug: str, paragraph_index: int, text: str, note: str = "", chapter: str = "") -> dict:
        text = (text or "").strip()
        note = (note or "").strip()
        chapter = chapter or ""
        if not text:
            return {"error": "highlight text is required"}
        if not self.vault_config_path("notes_dir", DEFAULT_NOTES_DIR):
            return {"error": "no vault configured for highlights"}
        book = self._resolve_slug(slug)
        title = book["title"] if book else slug
        safe_slug = re.sub(r"[^\w-]", "-", slug)[:50] or "book"
        base = self.vault_config("notes_dir", DEFAULT_NOTES_DIR)
        rel = f"{base}/{safe_slug}-p{paragraph_index}-{uuid4().hex[:12]}.md"
        quoted = "\n".join(f"> {line}" for line in text.splitlines())
        self.vault_create_note(
            rel,
            frontmatter={
                "title": f"{title} — highlight",
                "tags": ["reader", "reading-highlight"],
                "book": title,
                "slug": slug,
                "paragraph": paragraph_index,
                "chapter": chapter,
                "created": datetime.now(timezone.utc).isoformat(),
            },
            body=f"## Quote\n\n{quoted}\n\n## My note\n\n{note}\n",
        )
        await self.emit(
            "reader:highlighted",
            {
                "slug": slug,
                "title": title,
                "paragraph": paragraph_index,
                "text": text[:500],
                "note": note,
            },
        )
        # Optional fan-out to media app for unified highlights
        try:
            await self.call_app(
                "media",
                "add_highlight",
                text=text,
                note=note,
                source={"title": title, "type": "book", "slug": slug},
            )
            forwarded = True
        except Exception:
            forwarded = False
        out = {"ok": True, "saved_to_vault": True, "note_path": rel, "forwarded_to_media": forwarded}
        # The web copy of a phone original: put the highlight where the phone
        # reads it too. Never fails the highlight itself.
        try:
            original = await self._mirror_highlight_to_original(slug, paragraph_index, text, note)
        except Exception as e:  # noqa: BLE001 — the web highlight is already saved
            self.log_error(f"reader: highlight not copied to the original of {slug}: {e}")
            original = {"saved": False, "reason": "it could not be copied for the phone"}
        if original is not None:
            out["original"] = original
        return out

    async def list_legacy_highlights(self, slug: str, chapter: str | None = None) -> dict:
        """Expose old Markdown highlight notes without relocating their anchors."""
        book = self._resolve_slug(slug)
        if not book:
            return {"error": "book not found"}
        items = []
        paragraphs_by_chapter = {}
        first_chapter = (book.get("chapters") or [""])[0] if book["kind"] == "dir" else ""
        for row in self.vault_query(tags=["reading-highlight"]):
            props = row.get("properties") or {}
            if str(props.get("slug") or "") != slug:
                continue
            saved_chapter = str(props.get("chapter") or "")
            resolved_chapter = saved_chapter or first_chapter
            if chapter is not None and resolved_chapter != chapter:
                continue
            path = str(row.get("path") or "")
            if not path:
                continue
            try:
                body = strip_frontmatter(await self.read(path))
                quote, note = _legacy_highlight_sections(body)
            except (OSError, UnicodeError):
                continue
            try:
                paragraph = int(props.get("paragraph"))
            except (TypeError, ValueError):
                paragraph = None
            if resolved_chapter not in paragraphs_by_chapter:
                try:
                    _meta, source = self._read_book_body(book, resolved_chapter or None)
                    paragraphs_by_chapter[resolved_chapter] = _split_paragraphs(source)
                except (OSError, ValueError):
                    paragraphs_by_chapter[resolved_chapter] = []
            paragraphs = paragraphs_by_chapter[resolved_chapter]
            anchored = (paragraph is not None and 0 <= paragraph < len(paragraphs)
                        and bool(quote) and quote in paragraphs[paragraph])
            items.append({"path": path, "paragraph": paragraph, "chapter": saved_chapter,
                          "quote": quote, "note": note, "needs_relocation": not anchored})
        items.sort(key=lambda item: (item["chapter"], item["paragraph"] if item["paragraph"] is not None else -1, item["path"]))
        return {"highlights": items}


    # ── Cross-app routing ───────────────────────────────────────
    # Each method takes the paragraph context and forwards it to another app's
    # public surface. Failures are returned as {error: ...} — the rail UI
    # surfaces the toast; nothing in reader breaks if the destination app is
    # missing or down.

    def _paragraph_text(self, slug: str, paragraph_index: int) -> tuple[str | None, str | None]:
        book = self._resolve_slug(slug)
        if not book:
            return None, None
        _meta, body = self._read_book_body(book)
        paras = _split_paragraphs(body)
        if 0 <= paragraph_index < len(paras):
            return paras[paragraph_index].lstrip("# ").strip(), book["title"]
        return None, book["title"]

    async def quote_line_for(self, slug: str, paragraph_index: int) -> dict:
        """Return a formatted quote line. UI POSTs it to /quotes/api/add itself."""
        text, title = self._paragraph_text(slug, paragraph_index)
        if not text:
            return {"error": "paragraph not found"}
        line = f"“{text[:400]}{'…' if len(text) > 400 else ''}” — {title}"
        return {"ok": True, "line": line}

    async def send_to_kb_note(self, slug: str, paragraph_index: int, note: str = "") -> dict:
        text, title = self._paragraph_text(slug, paragraph_index)
        if not text:
            return {"error": "paragraph not found"}
        from datetime import date
        slug_safe = re.sub(r"[^\w-]", "-", slug)[:40]
        fname = f"{slug_safe}-p{paragraph_index}-{date.today().isoformat()}.md"
        base = self.vault_config("notes_dir", DEFAULT_NOTES_DIR)
        rel = f"{base}/{fname}"
        body = (
            f"## Quote\n\n> {text}\n\n"
            f"## My note\n\n{note or '_(write your thought here)_'}\n\n"
            f"## Source\n\n- Book: {title}\n- Paragraph: {paragraph_index}\n"
        )
        self.vault_create_note(
            rel,
            frontmatter={
                "title": f"{title} — paragraph {paragraph_index}",
                "tags": ["reading-note", "reader"],
                "book": title,
                "slug": slug,
                "paragraph": paragraph_index,
            },
            body=body,
        )
        await self.emit(
            "reader:note_created",
            {
                "slug": slug,
                "title": title,
                "paragraph": paragraph_index,
                "path": rel,
            },
        )
        return {"ok": True, "path": rel}

    async def ask_assistant_about(self, slug: str, paragraph_index: int, question: str = "") -> dict:
        text, title = self._paragraph_text(slug, paragraph_index)
        if not text:
            return {"error": "paragraph not found"}
        q = question.strip() or "Unpack this passage."
        user_msg = (
            f"Book: {title}\n"
            f"Paragraph {paragraph_index}:\n"
            f"> {text}\n\n"
            f"Question: {q}"
        )
        try:
            answer = await self.think(
                user_msg,
                system=READER_PASSAGE_QA_SYSTEM,
                domain="text",
                temperature=0.4,
            )
            return {
                "ok": True,
                "answer": answer,
                "context": {"book": title, "paragraph": paragraph_index},
                # Auto-provenance chip on #send-result (data-ai-output).
                "provenance": self.last_provenance(),
            }
        except Exception as e:
            return {"error": str(e)}

    async def search_passage_in_vault(self, slug: str, paragraph_index: int) -> dict:
        text, _title = self._paragraph_text(slug, paragraph_index)
        if not text:
            return {"error": "paragraph not found"}
        # Pick the single most distinctive proper-noun-ish token, fall back to first word > 5 chars
        tokens = re.findall(r"\b[A-Z][a-z]{3,}\b", text)
        query = tokens[0] if tokens else next((w for w in re.findall(r"\b[a-z]{6,}\b", text.lower())), "")
        if not query:
            return {"error": "no good search term in this paragraph"}
        try:
            results = await self.search(query)
            return {"ok": True, "query": query, "count": len(results) if results else 0, "results": (results or [])[:8]}
        except Exception as e:
            return {"error": str(e)}

    # ── Multi-voice TTS ──────────────────────────────────────────
    # Splits a paragraph into (speaker, text) segments based on quote marks +
    # nearby attribution ("said X", "X replied"). Each segment is synthesized
    # with that speaker's voice (looked up in voice_maps[slug]). Returned as a
    # list the frontend plays sequentially. Audio is cached by sha1(voice+text)
    # so revisits are free.


    async def lookup_word(self, word: str) -> dict:
        """Look up a word via the dictionary app, preferring its vault cache.

        Tries the cached/saved copy first (free, instant), falls back to a fresh
        LLM lookup. Mirrors what dictionary's own ``/api/lookup`` route does so
        users get the same hit-rate from the reader as from the dictionary UI.
        """
        try:
            # dictionary is optional, so nothing loads it before reader: load
            # it here (as call_app would) or the first lookup after a boot
            # skips the user's saved entry and pays for a fresh one.
            apps = self.kernel.apps
            dict_app = apps.instances.get("dictionary") or await apps.load("dictionary")
            if dict_app and hasattr(dict_app, "_read_vault_word") and hasattr(dict_app, "_vault_as_lookup"):
                existing = await dict_app._read_vault_word(word)
                if existing:
                    cached = dict_app._vault_as_lookup(existing)
                    if cached:
                        cached["provenance"] = {"mode": "local", "provider": "vault"}
                        cached["cached"] = True
                        return cached
            result = await self.call_app("dictionary", "lookup", word=word)
            result.setdefault("cached", False)
            return result
        except Exception as e:
            return {"error": f"dictionary not available: {e}", "word": word}

    # ── CLI ──────────────────────────────────────────────────────

    @cli_command("list", help="List books in the vault")
    async def cli_list(self):
        for b in self._list_books():
            self.print_rich(f"[bold]{b['title']}[/bold]  ({b['slug']})")

    @cli_command("open", help="Open a book by slug")
    async def cli_open(self, slug: str):
        result = await self.open_book(slug)
        if "error" in result:
            self.print_rich(f"[red]{result['error']}[/red]")
            return
        self.print_rich(f"[bold]{result['title']}[/bold] — {len(result['paragraphs'])} paragraphs")

    # ── Web API ──────────────────────────────────────────────────

    @web_route("GET", "/api/books")
    async def api_books(self, request):
        return {"books": self._list_books(), "books_dir": self._books_dir_rel()}

    @web_route("GET", "/api/book/{slug}")
    async def api_book(self, request):
        slug = request.path_params["slug"]
        chapter = request.query_params.get("chapter")
        return await self.open_book(slug, chapter=chapter)

    @web_route("GET", "/api/book/{slug}/highlights")
    async def api_book_highlights(self, request):
        return await self.list_legacy_highlights(
            request.path_params["slug"], request.query_params.get("chapter")
        )

    @web_route("POST", "/api/progress")
    async def api_progress(self, request):
        data = await self.safe_json(request)
        return await self.set_progress(
            data.get("slug", ""),
            data.get("paragraph"),  # missing is refused, never read as 0
            chapter=data.get("chapter"),
            total=data.get("total"),
        )

    @web_route("POST", "/api/scene")
    async def api_scene(self, request):
        data = await request.json()
        return await self.generate_scene(
            data.get("slug", ""),
            int(data.get("paragraph_index", 0)),
            data.get("text", ""),
            force=bool(data.get("force", False)),
        )

    @web_route("GET", "/api/production/{slug}")
    async def api_production_get(self, request):
        slug = request.path_params["slug"]
        doc = await self._ensure_production_doc(slug)
        return doc

    @web_route("POST", "/api/production/{slug}/section")
    async def api_production_update(self, request):
        slug = request.path_params["slug"]
        data = await request.json()
        section = data.get("section", "")
        content = data.get("content", "")
        if section not in self.PRODUCTION_SECTIONS:
            return {"error": f"unknown section: {section}"}
        return await self.update_production_section(slug, section, content)

    @web_route("POST", "/api/production/{slug}/regenerate")
    async def api_production_regen(self, request):
        slug = request.path_params["slug"]
        data = await request.json()
        section = data.get("section", "")
        if section not in self.PRODUCTION_SECTIONS:
            return {"error": f"unknown section: {section}"}
        return await self.regenerate_production_section(slug, section)


    @web_route("GET", "/api/canon/{slug}")
    async def api_canon_list(self, request):
        slug = request.path_params["slug"]
        d = self._canon_dir(slug)
        safe = re.sub(r"[^\w-]", "_", slug)[:60]
        return {
            "slug": slug,
            "portraits": [
                {"name": p.stem, "url": f"/reader/canon/{safe}/{p.name}"}
                for p in sorted(d.glob("*.png"))
            ],
        }

    @web_route("POST", "/api/canon/{slug}/regen")
    async def api_canon_regen(self, request):
        """Force-regenerate every canonical portrait for the book."""
        slug = request.path_params["slug"]
        # Wipe existing portraits
        d = self._canon_dir(slug)
        for p in d.glob("*.png"):
            try:
                p.unlink()
            except Exception:
                pass
        card = await self._ensure_world_card(slug)
        results = []
        for c in (card.get("characters") or [])[:6]:
            portrait = await self._ensure_character_portrait(slug, c)
            results.append({"name": c.get("name"), "ok": bool(portrait)})
        return {"slug": slug, "regenerated": results}

    @web_route("GET", "/canon/{book}/{filename}")
    async def serve_canon(self, request):
        from starlette.responses import FileResponse, JSONResponse
        book = request.path_params["book"]
        fname = request.path_params["filename"]
        for piece in (book, fname):
            if "/" in piece or "\\" in piece or ".." in piece:
                return JSONResponse({"error": "invalid path"}, status_code=400)
        path = Path(self.kernel.config.data_dir) / "apps" / "reader" / "canon" / book / fname
        if not path.exists():
            return JSONResponse({"error": "not found"}, status_code=404)
        return FileResponse(str(path), media_type="image/png")

    @web_route("GET", "/api/scene-prompt/{slug}/{idx}")
    async def api_scene_prompt(self, request):
        from starlette.responses import JSONResponse, PlainTextResponse
        slug = request.path_params["slug"]
        try:
            idx = int(request.path_params["idx"])
        except ValueError:
            return JSONResponse({"error": "bad index"}, status_code=400)
        safe_slug = re.sub(r"[^\w-]", "_", slug)[:60]
        path = self._scenes_dir() / f"{safe_slug}-p{idx}.prompt.txt"
        if not path.exists():
            return JSONResponse({"error": "no prompt log for this scene"}, status_code=404)
        return PlainTextResponse(path.read_text(encoding="utf-8"))

    @web_route("GET", "/api/world-card/{slug}")
    async def api_world_card(self, request):
        slug = request.path_params["slug"]
        if request.query_params.get("regen") == "1":
            self.state_data.get("world_cards", {}).pop(slug, None)
            self.save_state(self.state_data)
        card = await self._ensure_world_card(slug)
        return {"slug": slug, "card": card}

    @web_route("GET", "/api/scene-cached")
    async def api_scene_cached(self, request):
        slug = request.query_params.get("slug", "")
        try:
            i = int(request.query_params.get("i", 0))
        except ValueError:
            i = 0
        url = self.get_cached_scene(slug, i)
        return {"url": url} if url else {"url": None}


    @web_route("GET", "/scene/{filename}")
    async def serve_scene(self, request):
        from starlette.responses import FileResponse, JSONResponse
        fname = request.path_params["filename"]
        if "/" in fname or "\\" in fname or ".." in fname:
            return JSONResponse({"error": "invalid path"}, status_code=400)
        path = self._scenes_dir() / fname
        if not path.exists():
            return JSONResponse({"error": "not found"}, status_code=404)
        return FileResponse(str(path), media_type="image/png")


    @web_route("POST", "/api/send/quote")
    async def api_quote_line(self, request):
        data = await request.json()
        return await self.quote_line_for(
            data.get("slug", ""), int(data.get("paragraph_index", 0))
        )

    @web_route("POST", "/api/send/kb")
    async def api_send_kb(self, request):
        data = await request.json()
        return await self.send_to_kb_note(
            data.get("slug", ""),
            int(data.get("paragraph_index", 0)),
            note=data.get("note", ""),
        )

    @web_route("POST", "/api/send/ask")
    async def api_send_ask(self, request):
        data = await request.json()
        return await self.ask_assistant_about(
            data.get("slug", ""),
            int(data.get("paragraph_index", 0)),
            question=data.get("question", ""),
        )

    @web_route("POST", "/api/send/search")
    async def api_send_search(self, request):
        data = await request.json()
        return await self.search_passage_in_vault(
            data.get("slug", ""), int(data.get("paragraph_index", 0))
        )

    @web_route("POST", "/api/highlight")
    async def api_highlight(self, request):
        data = await request.json()
        return await self.highlight(
            data.get("slug", ""),
            int(data.get("paragraph_index", 0)),
            data.get("text", ""),
            note=data.get("note", ""),
            chapter=data.get("chapter", ""),
        )


    @web_route("POST", "/api/lookup")
    async def api_lookup(self, request):
        data = await request.json()
        word = (data.get("word") or "").strip()
        if not word:
            return {"error": "no word"}
        return await self.lookup_word(word)

    # ── Hub panel ────────────────────────────────────────────────

    async def panel_currently_reading(self):
        progress = self.state_data.get("progress", {})
        if not progress:
            return None
        # First book per slug, as _resolve_slug picks it, so the title shown is
        # the book the link opens (an all-CJK title slugs to "book").
        books = {}
        for b in self._list_books():
            books.setdefault(b["slug"], b)
        items = []
        for slug, p in sorted(
            progress.items(), key=lambda kv: kv[1].get("updated", ""), reverse=True
        ):
            # A row whose book is gone (deleted, renamed, or never existed)
            # cannot be opened, so it is not offered.
            book = books.get(slug)
            if book is None:
                continue
            # The plain-list row shape (title/subtitle/href), and the shelf's own
            # place wording, so the hub and the shelf say the same "¶ N of M".
            row = book_row(book, p)
            items.append({"title": row["title"], "subtitle": row["detail"], "href": row["href"]})
            if len(items) == 3:
                break
        return items or None

    # ── Voice intents ────────────────────────────────────────────

    async def voice_open(self, query: str) -> dict:
        q = (query or "").strip().lower()
        if not q:
            return {"say": "Which book?"}
        for b in self._list_books():
            if q in b["title"].lower() or q == b["slug"]:
                await self.open_book(b["slug"])
                return {"say": f"Opening {b['title']}."}
        return {"say": f"I couldn't find a book matching '{query}'."}

    async def voice_read_aloud(self) -> dict:
        cur = self.state_data.get("current")
        if not cur:
            return {"say": "No book is open."}
        return {"say": "Use the Read paragraph button on the page."}
