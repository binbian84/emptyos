"""Locate tool — find files anywhere on this computer by name.

Read-only, auto-permission. Calls the `files` search domain (voidtools
Everything / mdfind / fd) — the instant filename/path index — so the agent can
find a file on disk *outside* the vault and repo (a PDF in Downloads, a
spreadsheet in OneDrive), then Read or open it. The local mirror of WebSearch:
WebSearch finds things on the internet, Locate finds things on this machine.

Filename/path only — for searching file *contents* the agent uses Grep. Scoped
to the user's configured allowed_roots; degrades to grep when the files domain
isn't enabled (no consumer breakage, just narrower reach).
"""

from __future__ import annotations

from datetime import datetime

from emptyos.sdk.agent_tools.base import Tool, ToolResult

MAX_RESULTS = 100
SORTS = ("modified", "size", "name")


class LocateTool(Tool):
    name = "Locate"
    description = (
        "Find files anywhere on this computer by name or partial name — a fast "
        "filename index, NOT a content search. Use this to locate a document, PDF, "
        "spreadsheet, or any file by what it is called, including files outside the "
        "vault and repo. Returns one file per line: absolute path, then (tab-separated) "
        "its modified date and size when known. Pass sort='modified' for the newest "
        "first — e.g. the latest revision of a document. To search file *contents*, "
        "use Grep instead. Results are scoped to the user's allowed file roots."
    )
    permission = "auto"
    readonly = True  # plan-mode safe — pure read
    input_schema = {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "Filename or partial name to find, e.g. 'IEC 60853' or 'budget 2026'. Must not start with '-'.",
            },
            "type": {
                "type": "string",
                "description": "Optional file-extension filter, no dot, e.g. 'pdf', 'xlsx', 'docx'.",
            },
            "sort": {
                "type": "string",
                "enum": list(SORTS),
                "description": "Optional order: 'modified' (newest first), 'size' (largest first), 'name' (A-Z).",
            },
            "limit": {"type": "integer", "description": "Max results (default 50, max 100)."},
        },
        "required": ["query"],
    }

    async def run(self, app, **kwargs) -> ToolResult:
        query = (kwargs.get("query") or "").strip()
        if not query:
            return ToolResult(ok=False, content="error: query is required")
        # Refuse here what the index would refuse: a refusal there falls through
        # to a content search, whose hits would be reported as file names.
        if query.startswith(("-", "/")):
            return ToolResult(ok=False, content="error: query must not start with '-' or '/'")
        sort = str(kwargs.get("sort") or "").strip().lower()
        if sort and sort not in SORTS:
            return ToolResult(
                ok=False, content=f"error: sort must be one of {', '.join(SORTS)}"
            )
        try:
            limit = min(int(kwargs.get("limit") or 50), MAX_RESULTS)
        except (TypeError, ValueError):
            limit = 50
        try:
            result = await app.kernel.capability("search").execute(
                query=query,
                domain="files",
                type=(kwargs.get("type") or ""),
                limit=limit,
                sort=sort,
            )
        except Exception as e:  # noqa: BLE001
            return ToolResult(ok=False, content=f"error: {e}")
        records = result.value if hasattr(result, "value") else result
        lines = [_line(r) for r in (records or []) if r.get("path")]
        if not lines:
            return ToolResult(ok=True, content="(no files found)", display={"matches": 0})
        return ToolResult(ok=True, content="\n".join(lines), display={"matches": len(lines)})


def _line(rec: dict) -> str:
    """`path<TAB>YYYY-MM-DD<TAB>size` — a column is left out when unknown
    (the grep fallback and a vanished file carry neither)."""
    cols = [str(rec["path"]).replace("\\", "/")]
    mtime, size = rec.get("mtime"), rec.get("size")
    if mtime is not None:
        try:
            cols.append(datetime.fromtimestamp(mtime).strftime("%Y-%m-%d"))
        except (OverflowError, OSError, ValueError):
            pass  # a corrupt or pre-1970 stamp: leave the date out, keep the row
    if size is not None:
        cols.append(_size(size))
    return "\t".join(cols)


def _size(n: int) -> str:
    for unit in ("B", "KB", "MB"):
        if n < 1024:
            return f"{n} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"
