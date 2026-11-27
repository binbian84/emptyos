"""Search — file-name search over the OS file index, and opening a hit.

A helper module beside app.py, to keep the core spine atomic (P4 Atomic,
CLAUDE.md rule 4). Owns: the `/api/files*` routes behind the page's "Files"
scope — a file-name lookup in the `files` search domain (scoped to the
configured file roots), with size and modified date on each hit and an
optional order. The landing view of that scope is "recently modified": an
empty query in a stated order.

Cross-module callers reach methods here via ``self.X`` after re-binding.
Reaches into other modules: no cross-module reach (BaseApp helpers only).
Do not import from ``.app`` (it imports us, which would cycle).

A found file can be acted on two ways, and the page offers both: shown inside
EmptyOS (`/api/files/view` serves it, read-only, as a PDF, an image or plain
text) or handed to the system's own program (`/api/files/open`).

Every route here is operator-only: they name, read and open files on the host,
outside the vault.
"""

from __future__ import annotations

import os
import re
from typing import TYPE_CHECKING

from emptyos.sdk import web_route

if TYPE_CHECKING:
    from .app import SearchApp  # noqa: F401 — for type hints only


# ─── Bind to SearchApp class as ──────────────────────────────────────
#   api_files_status   = _files.api_files_status
#   api_files          = _files.api_files
#   api_files_view     = _files.api_files_view
#   api_files_open     = _files.api_files_open
#   _text_rows         = _files._text_rows
#   _snippet_hits      = _files._snippet_hits
# Adding a new method here? Add a matching binding line in app.py.
# ────────────────────────────────────────────────────────────────────

FILE_SORTS = ("modified", "size", "name")       # "" = best match
# Page-size choices, not derived from anything: one screenful by default, and a
# ceiling that keeps a response small. The two length caps below only bound
# what is parsed (no real extension is longer than 12; 4 digits covers the max).
MAX_FILE_RESULTS = 200
DEFAULT_FILE_RESULTS = 50

# The Type filter: a named group of extensions. The lists are a judgment about
# what a person means by each word, not a standard.
KIND_EXTS = {
    "notes": ("md",),
    "pdf": ("pdf",),
    "documents": ("doc", "docx", "odt", "rtf", "txt"),
    "sheets": ("xls", "xlsx", "ods", "csv", "tsv"),
    "slides": ("ppt", "pptx", "odp"),
    "images": ("png", "jpg", "jpeg", "gif", "webp", "bmp", "tif", "tiff"),
}
# The When filter, in days back from now. "today" is since local midnight;
# "week" and "month" are rolling windows of 7 and 30 days.
WHEN_DAYS = {"today": 0, "week": 7, "month": 30}
# The Where filter: "" = every file root, "vault" = the vault, "outside" = the
# file roots that are not the vault, anything else = one top-level vault folder.
WHERE_VAULT, WHERE_OUTSIDE = "vault", "outside"


def where_error(where: str) -> str | None:
    """Why `where` cannot name a top-level vault folder, or None."""
    if where in ("", WHERE_VAULT, WHERE_OUTSIDE):
        return None
    if (len(where) > 120 or where in (".", "..") or where.startswith((".", "-"))
            or any(c in where for c in '/\\:*?"<>|') or any(ord(c) < 32 for c in where)):
        return "where is one folder name, not a path"
    return None


def parse_filters(params) -> dict:
    """The filters both search lanes share → ``{"where", "kind", "when"}`` or
    ``{"error": ...}``. Validated here once, so the name lane and the text lane
    cannot disagree about what a filter value means."""
    where = (params.get("where") or "").strip()
    kind = (params.get("kind") or "").strip().lower()
    when = (params.get("when") or "").strip().lower()
    err = where_error(where)
    if err:
        return {"error": err}
    # One kind, or several joined by commas ("notes,pdf"): any of them matches.
    kinds = list(dict.fromkeys(k.strip() for k in kind.split(",") if k.strip()))
    unknown = [k for k in kinds if k not in KIND_EXTS]
    if unknown:
        return {"error": f"unknown kind '{unknown[0]}' — use one of: {', '.join(KIND_EXTS)}"}
    kind = ",".join(kinds)
    if when and when not in WHEN_DAYS:
        return {"error": f"unknown when '{when}' — use one of: {', '.join(WHEN_DAYS)}"}
    return {"where": where, "kind": kind, "when": when}


def parse_file_query(params) -> dict:
    """Validate the `/api/files` query string.

    Returns ``{"query", "sort", "type", "limit", "where", "kind", "when"}`` or
    ``{"error": ...}`` — a bad value is answered in-band, never passed on for
    the provider to raise on (a raise there falls through to a content grep,
    which would answer a different question).
    """
    query = (params.get("q") or "").strip()
    sort = (params.get("sort") or "").strip().lower()
    ext = (params.get("type") or "").strip().lstrip(".")
    raw_limit = (params.get("limit") or "").strip()

    if sort and sort not in FILE_SORTS:
        return {"error": f"unknown sort '{sort}' — use one of: {', '.join(FILE_SORTS)}"}
    # The index tool reads a leading '-' or '/' as one of its own switches.
    if query.startswith(("-", "/")):
        return {"error": "a file search can't start with '-' or '/'"}
    if ext and not (ext.isascii() and ext.isalnum() and len(ext) <= 12):
        return {"error": "type is a file extension, e.g. pdf"}
    filters = parse_filters(params)
    if "error" in filters:
        return filters
    # With no words to match, there must be something else to list by.
    if not query and not (sort or ext or any(filters.values())):
        return {"error": "type a name to search, or pick an order to list recent files"}
    limit = DEFAULT_FILE_RESULTS
    if raw_limit:
        if not (raw_limit.isascii() and raw_limit.isdigit() and len(raw_limit) <= 4):
            return {"error": "limit must be a whole number"}
        limit = max(1, min(int(raw_limit), MAX_FILE_RESULTS))
    return {"query": query, "sort": sort, "type": ext, "limit": limit, **filters}


def when_cutoff(when: str, now: float | None = None) -> float | None:
    """The earliest modified time `when` admits (epoch seconds), or None."""
    import time
    from datetime import datetime

    if when not in WHEN_DAYS:
        return None
    now = time.time() if now is None else now
    if when == "today":
        return datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    return now - WHEN_DAYS[when] * 86400


def where_paths(where: str, roots: list, vault) -> list[str] | None:
    """The folders the name lane searches for `where`.

    None = every file root (no narrowing). An empty list = nowhere: the filter
    names a place that is not searchable here (the vault is not a file root, a
    folder that does not exist), and the answer is no rows, not every row.
    """
    from pathlib import Path

    if not where:
        return None
    vault = Path(vault).resolve() if vault else None
    in_vault = [r for r in roots if vault and (r == vault or vault in r.parents)]
    if where == WHERE_OUTSIDE:
        return [str(r) for r in roots if r not in in_vault]
    if vault is None or not any(r == vault or r in vault.parents for r in roots):
        return [str(r) for r in in_vault] if where == WHERE_VAULT else []
    if where == WHERE_VAULT:
        return [str(vault)]
    folder = vault / where
    return [str(folder)] if folder.is_dir() else []


def name_rank(name: str, query: str) -> int:
    """How well a file NAME answers the words typed: 0 it is the name (with or
    without its extension), 1 the name starts with them, 2 it holds them as
    typed, 3 it matched some other way (the index matches words in any order)."""
    q, n = query.strip().casefold(), name.casefold()
    if not q:
        return 3
    if n == q or os.path.splitext(n)[0] == q:
        return 0
    if n.startswith(q):
        return 1
    return 2 if q in n else 3


def order_rows(rows: list[dict], sort: str, query: str = "") -> list[dict]:
    """Rows in the order the page asked for. "" is best match: how well the
    name answers the query, newest first within a tie. An unknown date or size
    always sorts last, never as 0."""
    def newest(r):
        return (r.get("mtime") is None, -(r.get("mtime") or 0))

    if sort == "name":
        return sorted(rows, key=lambda r: r["name"].casefold())
    if sort == "size":
        return sorted(rows, key=lambda r: (r.get("size") is None, -(r.get("size") or 0)))
    if sort == "modified":
        return sorted(rows, key=newest)
    return sorted(rows, key=lambda r: (name_rank(r["name"], query), *newest(r)))


# What the page can show inside EmptyOS, by extension → (kind, media type the
# view route answers with). A closed list of DOCUMENT types. Two things are
# absent on purpose:
# - HTML and SVG: served from this origin they would be script running as the
#   app. (A PDF may carry script too, but the browser's viewer runs it walled
#   off from the page's origin.)
# - Config, data and log types (.toml, .json, .yaml, .log): the repo is a file
#   root, and that is where emptyos.toml (the auth token, API keys) and data/
#   live. A read route must not be a way to print them.
VIEW_KINDS = {
    ".pdf": ("pdf", "application/pdf"),
    ".png": ("image", "image/png"), ".jpg": ("image", "image/jpeg"),
    ".jpeg": ("image", "image/jpeg"), ".gif": ("image", "image/gif"),
    ".webp": ("image", "image/webp"), ".bmp": ("image", "image/bmp"),
    **{ext: ("text", "text/plain; charset=utf-8") for ext in (
        ".txt", ".md", ".csv", ".tsv",
    )},
}
# A text preview is a look, not an editor: enough to recognise the file. The
# figure is a choice (a long note is tens of KB), not derived from anything.
TEXT_PREVIEW_BYTES = 512 * 1024
# The page's own fetch sends this header; a navigation, an <img>, an <iframe>
# or a cross-site script cannot (a custom header needs a CORS preflight this
# server never grants). It is what keeps the view route from being opened as a
# bare URL by another site — the one case the Host / Sec-Fetch-Site checks miss,
# since a browser on a plain-http LAN address sends no Sec-Fetch-Site at all.
VIEW_HEADER = "x-eos-file-view"


def is_network_path(raw: str) -> bool:
    r"""True for a UNC or device path (``\\server\share``, ``//server/share``,
    ``\\?\C:\…``). Judged on the text, BEFORE anything touches the filesystem:
    resolving such a path makes this machine contact the named server."""
    return raw.replace("/", "\\").startswith("\\\\")


def vault_relative(path: str, vault_root: str) -> str:
    """`path` as a vault-relative posix path, or "" when it is not in the vault."""
    if not vault_root:
        return ""
    full = os.path.normpath(path)
    # A root may already end in a separator (a drive root, "D:\"): strip it so
    # the prefix below is exactly "<root><sep>" either way.
    root = os.path.normpath(vault_root).rstrip(os.sep)
    prefix = os.path.normcase(root + os.sep)
    if not os.path.normcase(full).startswith(prefix):
        return ""
    return full[len(root) + 1:].replace(os.sep, "/")


def file_rows(hits, *, vault_root: str = "", openable=frozenset(), match: str = "name") -> list[dict]:
    """Shape hits for the page (pathless hits are dropped). ONE row shape for
    both search lanes, so the page has one card to draw.

    Each row says what the page may offer for it: ``view`` (how it can be shown
    inside EmptyOS — "note" for a vault note, else a ``VIEW_KINDS`` kind, or
    None), ``vault_path`` (set when the file is in the vault), and ``openable``
    (the system open route would accept its type). Only a readable file gets
    either action. ``match`` says which lane found it ("name" or "text") and
    ``snippet`` carries the matching line for a text hit.
    """
    rows: list[dict] = []
    for h in hits or []:
        path = str(h.get("path") or "")
        if not path:
            continue
        norm = path.replace("\\", "/")
        name = os.path.basename(norm)
        ext = os.path.splitext(name)[1].lower()
        is_file = h.get("is_dir") is False
        vault_path = vault_relative(path, vault_root)
        view = VIEW_KINDS.get(ext, (None,))[0] if is_file else None
        if view == "text" and ext == ".md" and vault_path:
            view = "note"
        rows.append({
            "path": path,
            "name": name,
            "folder": os.path.dirname(norm),
            "size": h.get("size"),
            "mtime": h.get("mtime"),
            "is_dir": h.get("is_dir"),
            "view": view,
            "vault_path": vault_path,
            "openable": is_file and ext in openable,
            "match": match,
            "snippet": str(h.get("snippet") or ""),
        })
    return rows


# ─── The TEXT lane's half of the shared row ──────────────────────────────
# The text lane (note contents, `/api/search?rows=1`) answers in the same row
# shape as the name lane, so the page draws one card. These build its rows.

SNIPPET_CHARS = 160     # one line of a result card; matches `_search_hits`
SNIPPET_LEAD = 40       # how much of the line is kept in front of the match (a judgment)


def text_lane_root(filters: dict, vault_root: str) -> str | None:
    """The folder the text lane searches under these filters, or None when they
    leave it nothing to search: note text exists only in the vault, and only in
    notes, so "outside the vault" or "PDFs" is the name lane's question alone."""
    if not vault_root or (filters["kind"] and "notes" not in filters["kind"].split(",")):
        return None
    where = filters["where"]
    if where == WHERE_OUTSIDE:
        return None
    if where in ("", WHERE_VAULT):
        return str(vault_root)
    folder = os.path.join(str(vault_root), where)
    return folder if os.path.isdir(folder) else None


def snippet_window(line: str, terms: list[str]) -> str:
    """`line` cut to one card line that SHOWS a match: the cut starts a little
    before the first of `terms` found in it (a long line's match is otherwise
    past the end of the cut), with "…" where text was left out in front."""
    line = line.strip()
    if len(line) <= SNIPPET_CHARS:
        return line
    # Found in the line itself, ignoring case: a position in a casefolded copy
    # is not a position in the line (casefold can change a string's length).
    hits = [m.start() for m in (re.search(re.escape(t), line, re.IGNORECASE) for t in terms if t) if m]
    first = min(hits) if hits else 0
    start = max(0, first - SNIPPET_LEAD)
    if start == 0:
        return line[:SNIPPET_CHARS]
    return "…" + line[start:start + SNIPPET_CHARS - 1]


def first_matching_line(text: str, terms: list[str]) -> str:
    """The line of `text` that holds the most of `terms` (the first such line),
    trimmed to one card line — or "" when no line holds any."""
    folded = [t.casefold() for t in terms if t]
    best, best_count = "", 0
    for line in text.splitlines():
        low = line.casefold()
        count = sum(t in low for t in folded)
        if count > best_count:
            best, best_count = line, count
    return snippet_window(best, terms)


async def _snippet_hits(self, paths: list[str], terms: list[str]) -> list[dict]:
    """`[{path, snippet}]` for paths that came back with no snippet (the
    term-expansion search returns bare paths). One thread, one read per file."""
    import asyncio
    from pathlib import Path

    def _read() -> list[dict]:
        out = []
        for p in paths:
            try:
                text = Path(p).read_text(encoding="utf-8", errors="ignore")
            except OSError:
                text = ""
            out.append({"path": str(p).replace("\\", "/"),
                        "snippet": first_matching_line(text, terms)})
        return out

    return await asyncio.to_thread(_read)


async def _text_rows(self, hits: list[dict], filters: dict, limit: int) -> list[dict]:
    """Text-lane hits (`[{path, snippet, ...}]`, already ranked) as shared rows:
    size and date added, the When filter applied, then cut to `limit`."""
    import asyncio

    def _stat() -> list[dict]:
        out = []
        for h in hits:
            try:
                st = os.stat(h["path"])
                meta = {"size": st.st_size, "mtime": st.st_mtime, "is_dir": False}
            except OSError:         # gone since the search read it: unknown, not zero
                meta = {"size": None, "mtime": None, "is_dir": None}
            out.append({**h, **meta})
        return out

    rows = file_rows(await asyncio.to_thread(_stat), vault_root=str(self.vault_root or ""),
                     openable=self._OPENS_AS_DOCUMENT, match="text")
    cutoff = when_cutoff(filters["when"])
    if cutoff is not None:
        rows = [r for r in rows if r["mtime"] is not None and r["mtime"] >= cutoff]
    return rows[:limit]


def _index_provider_name(self) -> str:
    """Name of the file-index provider at the head of the `files` chain."""
    try:
        chain = self.kernel.capability("search")._domains.get("files") or []
        return str(chain[0].name) if chain else ""
    except Exception:  # noqa: BLE001
        return ""


@web_route("GET", "/api/files/status", operator=True)
async def api_files_status(self, request):
    """Whether the file index is registered — the page shows its Files scope on this."""
    return {"active": self.files_domain_active()}


@web_route("GET", "/api/files", operator=True)
async def api_files(self, request):
    """The NAME lane: find files by name in the file index.

    `where` / `kind` / `when` narrow it, `sort` orders it ("" = best match),
    and an empty `q` lists whatever the filters leave, newest first.
    """
    args = parse_file_query(request.query_params)
    if "error" in args:
        return {"error": args["error"], "results": []}
    if not self.files_domain_active():
        return {"error": "the file index is not enabled on this machine", "results": []}
    paths = where_paths(args["where"], self.files_search_roots(), self.vault_root)
    if paths is not None and not paths:
        return {"results": [], **args}          # the filter names nowhere searchable
    cutoff = when_cutoff(args["when"])
    # A plain order with no date filter is the engine's job: it returns the true
    # first N. Best match and a date filter are judged here, over the newest
    # MAX_FILE_RESULTS name matches. That window is a limit: with more matches
    # than that, an older file (an exact name, the largest of the month) is not
    # in it, and the order chosen is the order of the window, not of everything.
    engine_orders = bool(args["sort"]) and cutoff is None
    exts = ";".join(dict.fromkeys(
        e for k in args["kind"].split(",") for e in KIND_EXTS[k])) if args["kind"] else args["type"]
    try:
        hits = await self.kernel.capability("search").execute(
            query=args["query"], domain="files", type=exts, paths=paths,
            sort=args["sort"] if engine_orders else "modified",
            limit=args["limit"] if engine_orders else MAX_FILE_RESULTS,
        )
    except Exception as e:  # noqa: BLE001 — surface any backend error to the page
        return {"error": str(e), "results": []}
    if hits.provider != _index_provider_name(self):
        # The index refused or was unreachable and the chain's content search
        # answered instead. A content match is not a name match, and an
        # unordered listing is not "recent" — say so and show nothing, even
        # when that fallback found no rows (which would read as "no such file").
        return {"error": "the file index did not answer — is it running?", "results": []}
    rows = file_rows(
        hits.value, vault_root=str(self.vault_root or ""), openable=self._OPENS_AS_DOCUMENT
    )
    if args["where"] == WHERE_OUTSIDE:
        # A root that contains the vault was searched whole; its vault files
        # are not "outside the vault".
        rows = [r for r in rows if not r["vault_path"]]
    if cutoff is not None:
        rows = [r for r in rows if r["mtime"] is not None and r["mtime"] >= cutoff]
    if not engine_orders:
        rows = order_rows(rows, args["sort"], args["query"])[: args["limit"]]
    return {"results": rows, **args}


def _view_error(message: str, status: int):
    from starlette.responses import JSONResponse

    return JSONResponse({"error": message}, status_code=status)


@web_route("GET", "/api/files/view", operator=True)
async def api_files_view(self, request):
    """Serve one found file to the page so it can be shown inside EmptyOS.

    Read-only, and narrower than the system open route: the same file roots,
    and only the ``VIEW_KINDS`` types, each answered with a fixed media type
    and ``nosniff`` so the browser renders it as that and nothing else. Served
    only to the page's own fetch (``VIEW_HEADER``), never to a bare URL. Every
    refusal this route decides is a JSON error with a 4xx status, since its
    caller is a fetch that checks the status.
    """
    import asyncio
    from pathlib import Path

    from starlette.responses import FileResponse, PlainTextResponse

    refusal = self.cross_site_refusal(request, json_body=False)
    if refusal:
        return _view_error(refusal, 403)
    if (request.headers.get(VIEW_HEADER) or "") != "1":
        return _view_error("refused: files are shown only inside the search page", 403)
    if self.kernel.config.get("network.mode", "local") == "public":
        return _view_error("viewing host files is disabled on a public/remote daemon", 403)
    raw = (request.query_params.get("path") or "").strip()
    if not raw:
        return _view_error("no path given", 400)
    if is_network_path(raw):
        return _view_error("network paths can't be shown here", 400)
    try:
        resolved = Path(raw).resolve()
    except (OSError, ValueError):
        return _view_error("invalid path", 400)
    if not self.path_in_files_roots(resolved):
        return _view_error("path is outside the allowed file roots", 403)
    kind = VIEW_KINDS.get(resolved.suffix.lower())
    if kind is None:
        return _view_error("this file type can't be shown here", 415)
    if not resolved.is_file():
        return _view_error("file not found", 404)

    headers = {"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"}
    if kind[0] != "text":
        return FileResponse(
            str(resolved), media_type=kind[1], headers=headers,
            # "inline" + a name: shown in the page, and saved under its own
            # name if the user chooses to download it from the viewer.
            filename=resolved.name, content_disposition_type="inline",
        )

    # A direct read, not self.read(): the `read` capability returns a whole
    # file as text, and this needs a bounded head of a file that may be large.
    # (The FileResponse above streams the same way, for the same reason.)
    def _head() -> tuple[bytes, bool]:
        with open(resolved, "rb") as fh:
            data = fh.read(TEXT_PREVIEW_BYTES + 1)
        return data[:TEXT_PREVIEW_BYTES], len(data) > TEXT_PREVIEW_BYTES

    try:
        data, truncated = await asyncio.to_thread(_head)
    except OSError as e:
        return _view_error(f"could not read the file ({e.strerror or e})", 404)
    if truncated:
        headers["X-EOS-Truncated"] = "1"
    return PlainTextResponse(
        data.decode("utf-8", errors="replace"), media_type=kind[1], headers=headers
    )


@web_route("POST", "/api/files/open", operator=True)
async def api_files_open(self, request):
    """Open a found file in its default app (guards live in BaseApp.open_local_file)."""
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 — a malformed body is the caller's mistake, not a 500
        body = None
    if not isinstance(body, dict):
        return {"ok": False, "error": "expected a JSON object with a path"}
    return await self.open_local_file(str(body.get("path") or ""), request=request)
