"""Notebook — a note-first workspace over the vault: tree, note page, links."""

from __future__ import annotations

import asyncio
import hashlib
import html
import logging
import posixpath
import re
import time
from pathlib import Path
from urllib.parse import quote, unquote

import nh3
from markdown.extensions.toc import slugify_unicode
from starlette.responses import JSONResponse

from emptyos.runtime import note_text
from emptyos.sdk import BaseApp, cli_command, strip_frontmatter, web_route
from emptyos.sdk.markdown_render import render_markdown, sub_outside_code
from emptyos.sdk.utils import contained_path

from . import listing

log = logging.getLogger("emptyos.notebook")

# Backlinks come from the `link` app's index, which it builds on first use and
# after every vault change — measured at 100-345 s on a large vault (see
# link/app.py `on_vault_changed`). A request waits this long, then answers
# `pending` while the lookup keeps running; the page polls. Short enough that a
# request never approaches the HTTP layer's ~30 s limit.
BACKLINKS_WAIT_S = 6.0
# A finished lookup is served from here for this long, so a poll that arrives
# after the result landed gets it instead of starting another full rebuild.
BACKLINKS_KEEP_S = 120.0

INDEX_UNAVAILABLE = "vault index unavailable — is a vault mounted?"
# Notes a record-notes search reads back at most; past it the answer says
# `truncated`. A record's address is specific, so a vault holding more notes
# that name one record than this is not expected; the cap bounds the re-read.
RECORD_NOTES_LIMIT = 200
_IMAGE = re.compile(r"!\[\[([^\]|]+?)(?:\|[^\]]+)?\]\]|!\[([^\]]*)\]\(([^)\s]+)\)", re.I)
_WIKI = re.compile(r"\[\[([^\]|]+?)(?:\|([^\]]+))?\]\]")
_MD_LINK = re.compile(r"(?<!!)\[([^\]]+)\]\(([^)\s]+)\)")
_IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg"}
_MOBILE_ASSET_ORIGIN = "https://appassets.androidplatform.net/note-assets/"
# A note larger than this is read on the phone but not edited there.
MAX_EDIT_CHARS = 1_000_000


def _fingerprint(source: str) -> str:
    """What the phone and the PC compare to know they mean the same text.

    The web note editor (/api/vault/write) uses the same definition, so a note
    opened on one surface and saved on the other is compared like for like."""
    return note_text.fingerprint(source)


def _mobile_clean(fragment: str) -> str:
    """Only inert Markdown HTML is allowed into the Android note WebView."""
    return nh3.clean(
        fragment,
        tags={"p", "br", "h1", "h2", "h3", "h4", "h5", "h6", "strong", "em",
              "del", "blockquote", "ul", "ol", "li", "pre", "code", "hr", "a", "img",
              "table", "thead", "tbody", "tr", "th", "td", "sup", "sub", "div", "span",
              "input"},
        attributes={"*": {"id", "class"}, "a": {"href", "title"},
                    "img": {"src", "alt", "title"}, "input": {"type", "checked", "disabled"}},
        clean_content_tags={"script", "style", "iframe", "object", "embed", "form"},
        url_schemes={"http", "https", "mailto", "emptyos"},
        url_relative="pass_through",
    )


class NotebookApp(BaseApp):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # path -> ([finished_at] once done, future). Held so a running lookup is not
        # collected mid-flight (a bare ensure_future is only weak-ref'd), and
        # kept after it finishes so a later poll can collect the result.
        self._backlinks: dict[str, tuple[list[float], asyncio.Future]] = {}

    async def teardown(self):
        for _, fut in self._backlinks.values():
            fut.cancel()
        self._backlinks.clear()
        await super().teardown()

    # ── vault view ─────────────────────────────────────────────
    def _note_paths(self) -> list[str] | None:
        """Every indexed note path, or None when there is no index to ask.

        None is distinct from [] on purpose: an absent index must not read as
        an empty vault.
        """
        vi = self.kernel.services.get_optional("vault_index")
        if not vi:
            return None
        return [e["path"] for e in vi.find() if e.get("path")]

    @staticmethod
    def _match(raw: str, paths: list[str]) -> str:
        want = str(raw or "").strip().replace("\\", "/").strip("/")
        if not want:
            return ""
        if not want.lower().endswith(".md"):
            want += ".md"
        return want if want in set(paths) else ""

    async def tree(self, dir: str = "") -> dict:
        folder, err = listing.normalize_dir(dir)
        if err:
            return {"error": err}
        paths = self._note_paths()
        if paths is None:
            return {"error": INDEX_UNAVAILABLE}
        return listing.list_dir(paths, folder)

    async def resolve_title(self, title: str) -> dict:
        paths = self._note_paths()
        if paths is None:
            return {"error": INDEX_UNAVAILABLE, "candidates": []}
        found = listing.resolve(title, *listing.build_lookup(paths))
        if not found:
            return {"error": f"no note named {title!r}", "candidates": []}
        if len(found) > 1:
            return {"error": f"{title!r} names {len(found)} notes", "candidates": found}
        return {"path": found[0]}

    async def outgoing(self, path: str) -> dict:
        paths = self._note_paths()
        if paths is None:
            return {"error": INDEX_UNAVAILABLE}
        rel = self._match(path, paths)
        if not rel:
            return {"error": f"no such note: {path}"}
        try:
            text = await self.read(rel)
        except Exception as e:  # deleted or unreadable since the index saw it
            return {"error": f"could not read {rel}: {e}"}
        links = listing.outgoing_links(text, *listing.build_lookup(paths), source=rel)
        return {"path": rel, "links": links, "records": listing.app_record_links(text, self._record_prefixes())}

    def _record_prefixes(self) -> dict[str, str]:
        """Each enabled app's one-segment web prefix ("nutrition") → its app id.
        Notebook's own is left out: its hash names a note, not a record."""
        out: dict[str, str] = {}
        for app_id, manifest in self.kernel.apps.enabled_manifests().items():
            if app_id == "notebook":
                continue
            prefix = str(((manifest.provides or {}).get("web") or {}).get("prefix") or "").strip("/")
            if prefix and "/" not in prefix:
                out[prefix] = app_id
        return out

    async def record_notes(self, href: str = "") -> dict:
        """Verb `notebook.record_notes`: the notes that link to one app record
        ("/nutrition/#f5d57d18"), found when asked: a fixed-string search for
        the address, then each hit re-read with the same rule the outgoing
        list uses, so the two directions agree. The search reads files the
        vault's .gitignore leaves out, as the vault index does.
        {href, target, notes, truncated} or {error, unavailable}."""
        prefixes = self._record_prefixes()
        record = listing.parse_record_href(href if isinstance(href, str) else "", prefixes)
        if record is None:
            return {"error": "Give one app record address, such as /nutrition/#<id>."}
        paths = self._note_paths()
        if paths is None:
            return {"error": INDEX_UNAVAILABLE, "unavailable": True}
        root = Path(self.vault_root)
        try:
            hits = await self.search(record["href"], path=str(root), glob="*.md", mode="tally",
                                     patterns=[record["href"]], case_insensitive=False, no_ignore=True,
                                     limit=RECORD_NOTES_LIMIT)
        except Exception as exc:  # no search provider, or it failed
            log.info("record notes search failed for %s: %s", record["href"], exc)
            return {"error": "the vault search is unavailable", "unavailable": True}
        if not hits or not isinstance(hits[0], dict) or hits[0].get("tally") is not True:
            reason = (hits[0].get("reason") if hits and isinstance(hits[0], dict) else "") or "no answer"
            return {"error": f"the vault search could not run ({reason})", "unavailable": True}
        known = set(paths)
        prefix = str(root).replace("\\", "/").rstrip("/") + "/"
        candidates = []
        for hit in hits[1:]:
            rel = str(hit.get("path") or "").replace("\\", "/")
            rel = rel[len(prefix):] if rel.casefold().startswith(prefix.casefold()) else rel
            if rel in known:
                candidates.append(rel)

        def confirm() -> list[str]:
            kept = []
            for rel in candidates:
                try:
                    text = (root / rel).read_text(encoding="utf-8")
                except (OSError, UnicodeError):
                    continue
                if any(r["href"] == record["href"] for r in listing.app_record_links(text, prefixes)):
                    kept.append(rel)
            return sorted(kept)

        return {"href": record["href"], "target": record["target"], "notes": await asyncio.to_thread(confirm),
                "truncated": len(hits) - 1 >= RECORD_NOTES_LIMIT}

    def _mobile_asset(self, note_path: str, raw: str) -> dict | None:
        """Resolve an image to one Vault file, never outside the mounted Vault."""
        value = unquote(raw).replace("\\", "/").split("#", 1)[0]
        if not value or ":" in value or value.startswith(("/", "\\")):
            return None
        suffix = Path(value).suffix.lower()
        if suffix not in _IMAGE_EXT:
            return None
        root = Path(self.vault_root)
        note_dir = posixpath.dirname(note_path)
        candidates = [posixpath.join(note_dir, value), value]
        if "/" not in value:
            candidates.append(posixpath.join("99_Attachments", value))
        for candidate in candidates:
            full = contained_path(root, root / candidate)
            if full is None or not full.is_file() or full.stat().st_size > 20 * 1024 * 1024:
                continue
            rel = full.resolve().relative_to(root.resolve()).as_posix()
            digest = hashlib.sha256(full.read_bytes()).hexdigest()
            name = digest[:24] + suffix
            return {"path": rel, "name": name, "sha256": digest}
        return None

    def _render_mobile_note(self, path: str, source: str, paths: list[str]) -> dict:
        """Render one read-only Vault note for a WebView with no network access."""
        by_path, by_stem = listing.build_lookup(paths)
        indexed = set(paths)
        assets: dict[str, dict] = {}
        resolved_links: dict[str, list[str]] = {}
        body = strip_frontmatter(source)

        def image_ref(match: re.Match) -> str:
            raw = match.group(1) or match.group(3) or ""
            label = match.group(2) or Path(raw).name
            asset = self._mobile_asset(path, raw)
            if not asset:
                return f'<span class="missing-asset">[Image unavailable: {html.escape(label)}]</span>'
            assets[asset["name"]] = asset
            return (f'<img src="{_MOBILE_ASSET_ORIGIN}{asset["name"]}" '
                    f'alt="{html.escape(label, quote=True)}">')

        body = sub_outside_code(_IMAGE, image_ref, body)

        def link_href(target: str, relative_only: bool = False) -> str:
            target = target.strip()
            if not target:
                return ""
            if target.startswith("#"):
                return "#" + slugify_unicode(unquote(target[1:]), "-")
            base, _, anchor = target.partition("#")
            base = unquote(base)
            anchor = slugify_unicode(unquote(anchor), "-") if anchor else ""
            found = []
            if base.lower().endswith(".md"):
                resolved = posixpath.normpath(posixpath.join(posixpath.dirname(path), base))
                if resolved in indexed:
                    found = [resolved]
            if not found and not relative_only:
                found = listing.resolve(base, by_path, by_stem)
            resolved_links[base] = [candidate for candidate in found if candidate != path]
            if len(found) == 1:
                return "emptyos://note?path=" + quote(found[0], safe="") + ("&anchor=" + quote(anchor, safe="") if anchor else "")
            if found:
                return "emptyos://choose?target=" + quote(base, safe="") + ("&anchor=" + quote(anchor, safe="") if anchor else "")
            return "emptyos://missing?target=" + quote(base, safe="")

        def wiki_ref(match: re.Match) -> str:
            target = match.group(1)
            label = match.group(2) or target
            href = link_href(target)
            return f'<a href="{html.escape(href, quote=True)}">{html.escape(label)}</a>'

        body = sub_outside_code(_WIKI, wiki_ref, body)

        def markdown_ref(match: re.Match) -> str:
            label, target = match.group(1), match.group(2)
            if not (target.startswith("#") or target.lower().endswith(".md") or ".md#" in target.lower()):
                return match.group(0)
            href = link_href(target, relative_only=True)
            return f'<a href="{html.escape(href, quote=True)}">{html.escape(label)}</a>'

        body = sub_outside_code(_MD_LINK, markdown_ref, body)
        rendered, toc = render_markdown(body, assets_prefix="", toc_slugify=slugify_unicode)
        return {
            "path": path, "sha256": _fingerprint(source),
            "html": _mobile_clean(rendered), "toc": _mobile_clean(toc),
            "links": [{"target": target, "paths": candidates} for target, candidates in resolved_links.items()],
            "assets": list(assets.values()),
        }

    async def backlinks(self, path: str) -> dict:
        paths = self._note_paths()
        if paths is None:
            return {"error": INDEX_UNAVAILABLE}
        rel = self._match(path, paths)
        if not rel:
            return {"error": f"no such note: {path}"}
        now = time.monotonic()
        for k, (fin, f) in list(self._backlinks.items()):
            # Timed from when the lookup FINISHED: a rebuild outlasts the keep
            # window, so timing from the start would discard every slow result.
            if f.done() and fin and now - fin[0] > BACKLINKS_KEEP_S:
                del self._backlinks[k]
        entry = self._backlinks.get(rel)
        if entry is None:
            fut = asyncio.ensure_future(self.try_call_app("link", "backlinks", title=rel))
            finished: list[float] = []
            fut.add_done_callback(lambda _f, fin=finished: fin.append(time.monotonic()))
            self._backlinks[rel] = (finished, fut)
        else:
            fut = entry[1]
        done, _ = await asyncio.wait({fut}, timeout=BACKLINKS_WAIT_S)
        if not done:
            return {"path": rel, "pending": True, "backlinks": []}
        if fut.cancelled():
            self._backlinks.pop(rel, None)
            return {"path": rel, "backlinks": [], "unavailable": "backlink lookup was cancelled"}
        found, err = fut.result()  # try_call_app never raises
        if err:
            self._backlinks.pop(rel, None)  # let the next request retry
            log.info("backlinks unavailable for %s: %s", rel, err)
            return {"path": rel, "backlinks": [], "unavailable": "link index unavailable"}
        return {"path": rel, "backlinks": sorted(p for p in (found or []) if p != rel)}

    async def note_path(self, id: str = "") -> str:
        """Vault-relative path of an indexed note, or "" — the timeline entity source."""
        return self._match(id, self._note_paths() or [])

    # ── Web API ────────────────────────────────────────────────
    @web_route("GET", "/api/tree")
    async def api_tree(self, request):
        return await self.tree(request.query_params.get("dir", ""))

    @web_route("GET", "/api/resolve")
    async def api_resolve(self, request):
        title = request.query_params.get("title", "").strip()
        if not title:
            return {"error": "title is required"}
        return await self.resolve_title(title)

    @web_route("GET", "/api/outgoing")
    async def api_outgoing(self, request):
        path = request.query_params.get("path", "").strip()
        if not path:
            return {"error": "path is required"}
        return await self.outgoing(path)

    @web_route("GET", "/api/record-notes")
    async def api_record_notes(self, request):
        return await self.record_notes(request.query_params.get("href", ""))

    @web_route("GET", "/api/mobile-note")
    async def api_mobile_note(self, request):
        paths = self._note_paths()
        if paths is None:
            return {"error": INDEX_UNAVAILABLE}
        rel = self._match(request.query_params.get("path", ""), paths)
        if not rel:
            return {"error": "note not found"}
        try:
            source = await self.read(rel)
        except (OSError, UnicodeError) as exc:
            return {"error": f"could not read note: {exc}"}
        if len(source) > 2_000_000:
            return {"error": "note is too large for the W7 reader"}
        return self._render_mobile_note(rel, source, paths)

    @web_route("GET", "/api/mobile-search")
    async def api_mobile_search(self, request):
        paths = self._note_paths()
        if paths is None:
            return {"error": INDEX_UNAVAILABLE}
        query = request.query_params.get("q", "").strip().casefold()
        matches = [p for p in paths if query in p.casefold()] if query else []
        return {"paths": sorted(matches, key=str.casefold)[:100], "truncated": len(matches) > 100}

    @web_route("GET", "/api/backlinks")
    async def api_backlinks(self, request):
        path = request.query_params.get("path", "").strip()
        if not path:
            return {"error": "path is required"}
        return await self.backlinks(path)

    # ── Editing from the phone ──────────────────────────────────────────────
    # The phone edits the Markdown it was given and sends it back with the
    # fingerprint (SHA-256) of the text it started from. A note that changed
    # here in between is never overwritten: the answer carries what the note
    # says now, and the person decides. This is the one place the phone can
    # change what is already in the vault, so the rule is "refuse unless sure".

    async def _read_exact(self, rel: str) -> tuple[str, bool]:
        """The note as it is on disk, with its line endings as ``\\n``, and whether the
        file uses ``\\r\\n``. Read as bytes: a text read hides the file's own endings, and a
        save would then rewrite every line of a Windows-made note."""
        root = Path(self.vault_root)
        full = contained_path(root, root / rel)
        if full is None:
            raise OSError("outside the vault")
        return await asyncio.to_thread(note_text.read_exact, full)

    @web_route("GET", "/api/mobile-source")
    async def api_mobile_source(self, request):
        paths = self._note_paths()
        if paths is None:
            return {"error": INDEX_UNAVAILABLE}
        rel = self._match(request.query_params.get("path", ""), paths)
        if not rel:
            return {"error": "note not found"}
        try:
            source, crlf = await self._read_exact(rel)
        except (OSError, UnicodeError) as exc:
            return {"error": f"could not read note: {exc}"}
        if len(source) > MAX_EDIT_CHARS:
            return {"error": "note is too large to edit on the phone"}
        # `endings` also tells the phone this PC keeps a note's line endings when saving, which
        # an earlier build of this route did not; the phone edits only when it is present.
        return {"path": rel, "sha256": _fingerprint(source), "markdown": source, "endings": "crlf" if crlf else "lf"}

    @web_route("POST", "/api/save")
    async def api_save(self, request):
        data = await self.read_json(request)
        if not isinstance(data, dict):
            return {"error": "a JSON object is required"}
        markdown, base = data.get("markdown"), data.get("base_sha256")
        if not isinstance(markdown, str):
            return {"error": "markdown is required"}
        if not isinstance(base, str) or not re.fullmatch(r"[0-9a-f]{64}", base):
            return {"error": "base_sha256 is required: the fingerprint of the text the edit started from"}
        if len(markdown) > MAX_EDIT_CHARS:
            return {"error": "note is too large to edit on the phone"}
        markdown = markdown.replace("\r\n", "\n")
        paths = self._note_paths()
        if paths is None:
            return {"error": INDEX_UNAVAILABLE}
        rel = self._match(data.get("path", ""), paths)
        if not rel:
            # Only notes that exist are edited here; creating one is a different request.
            return {"error": "note not found"}
        async with self.note_lock(rel):
            try:
                current, crlf = await self._read_exact(rel)
            except (OSError, UnicodeError) as exc:
                return {"error": f"could not read note: {exc}"}
            now = _fingerprint(current)
            if now != base:
                return JSONResponse({
                    "error": "the note changed on the PC since this edit began",
                    "conflict": True, "path": rel, "sha256": now, "markdown": current,
                }, status_code=409)
            if markdown == current:
                return {"ok": True, "path": rel, "sha256": now, "unchanged": True}
            # Written in the file's own line endings, so only the lines that changed differ.
            await self.write(rel, markdown.replace("\n", "\r\n") if crlf else markdown, atomic=True)
        return {"ok": True, "path": rel, "sha256": _fingerprint(markdown)}

    # ── CLI ────────────────────────────────────────────────────
    @cli_command("notebook", help="List a vault folder: eos notebook [dir]")
    async def cmd_notebook(self, dir: str = ""):
        data = await self.tree(dir)
        if data.get("error"):
            self.print_rich(f"[red]{data['error']}[/red]")
            return
        for f in data["folders"]:
            print(f"  {f['name']}/  ({f['count']})")
        for f in data["files"]:
            print(f"  {f['name']}")
