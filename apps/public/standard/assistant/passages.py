"""Assistant — passage-level citation anchors (`path#Section`) + the passage reader.

Extracted as its own module (never lived in app.py) to keep the core spine
atomic (P4 Atomic, CLAUDE.md rule 4). Owns: turning a retrieved *note* into a
retrieved *passage* — pick the ``## section`` of that note whose body actually
matches the retrieval query, emit a ``path#Section`` anchor for it, and serve
that one section back so a citation chip can click through to the exact text
that produced the claim instead of dumping the reader at the top of a 400-line
note.

Two layers, deliberately separated so the scoring is testable without a daemon:

- **Pure** (``split_sections`` / ``best_section`` / ``excerpt_for`` /
  ``passage_anchor`` / ``parse_passage_anchor`` / ``passage_href``) — no
  ``self``, no I/O. Defined in ``emptyos/sdk/passages.py`` and re-exported
  here; unit-tested in ``tests/test_unit_gap_assistant.py``.
- **Bound** (``_passage_citations_enabled`` / ``_passage_for`` /
  ``api_passage``) — reach the vault through ``self.vault_read_body`` and
  ``self.vault_read_section``.

``split_sections`` mirrors ``BaseApp.vault_read_section``'s heading grammar
exactly (a section starts at a line whose strip() is ``## <name>`` and ends at
the next line starting with ``## ``; ``### `` subsections stay inside). That
equality is load-bearing: the anchor this module emits is read back through
``vault_read_section``, so a divergent splitter would emit anchors that resolve
to nothing.

Cross-module callers reach methods here via ``self.X`` after re-binding.
Reaches into other modules: no cross-module reach.
Do not import from ``.app`` (it imports us, which would cycle).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from emptyos.sdk import web_route

if TYPE_CHECKING:
    from .app import AssistantApp  # noqa: F401 — for type hints only


# ─── Bind to AssistantApp class as ──────────────────────────────────
#   _passage_citations_enabled = _passages._passage_citations_enabled
#   _passage_for               = _passages._passage_for
#   api_passage                = _passages.api_passage        # @web_route
# Adding a new method here? Add a matching binding line in app.py.
# ────────────────────────────────────────────────────────────────────


# The pure layer lives in the SDK since 2026-10-12 (second consumer:
# emptyos/sdk/source_set.py). Re-exported here so this module's callers and
# tests/test_unit_gap_assistant.py keep their names.
from emptyos.sdk.passages import (  # noqa: E402,F401 — re-export
    EXCERPT_CHARS,
    best_section,
    excerpt_for,
    parse_passage_anchor,
    passage_anchor,
    passage_href,
    query_terms,
    score_section,
    split_sections,
)

# The whole section /api/passage serves back, capped.
PASSAGE_CHARS = 4000


# ── Bound methods ───────────────────────────────────────────────────


def _passage_citations_enabled(self) -> bool:
    """Dark flag — off means every citation stays note-level, byte-for-byte.

    Read through ``setting_or_config`` because the key is declared in the
    manifest's ``[provides.settings]`` schema: /settings writes it to the
    settings service, and a bare ``app_config`` would read only emptyos.toml
    and leave the toggle inert (`.claude/rules/app-ui-patterns.md`).
    """
    return bool(
        self.setting_or_config(
            "assistant.feature.passage-citations.enabled",
            False,
            config_key="feature.passage-citations.enabled",
        )
    )


def _passage_for(self, path: str, query: str) -> dict:
    """One retrieved note + the query → the passage inside it that matched.

    Returns ``{}`` when there is no confident passage (unreadable note, no
    query terms, no section scored). ``{}`` is the honest answer — the caller
    keeps citing the note, which is exactly today's behaviour.
    """
    rel = (path or "").replace("\\", "/").strip()
    if not rel or not (query or "").strip():
        return {}
    try:
        body = self.vault_read_body(rel) or ""
    except Exception:
        return {}
    if not body:
        return {}
    terms = query_terms(query)
    if not terms:
        return {}
    section, score = best_section(body, query)
    if not section or score <= 0:
        return {}
    try:
        text = self.vault_read_section(rel, section) or ""
    except Exception:
        text = ""
    if not text:
        return {}
    return {
        "section": section,
        "anchor": passage_anchor(rel, section),
        "excerpt": excerpt_for(text, terms),
        "href": passage_href(rel, section),
    }


@web_route("GET", "/api/passage")
async def api_passage(self, request):
    """Serve the one section a citation anchor points at.

    ``GET /assistant/api/passage?anchor=<path>%23<Section>``. Reads the whole
    vault (not just the KB corpus), so a citation of a journal entry or a
    project note clicks through the same way a KB clause does. Read-only.
    """
    anchor = (request.query_params.get("anchor") or "").strip()
    path, section = parse_passage_anchor(anchor)
    if not path:
        return {"ok": False, "error": "anchor required"}
    if not path.endswith(".md"):
        return {"ok": False, "error": "not a note"}
    try:
        body = (
            self.vault_read_section(path, section) if section else self.vault_read_body(path)
        ) or ""
    except Exception:
        body = ""
    if not body:
        return {"ok": False, "error": "passage not found", "path": path, "section": section}
    return {
        "ok": True,
        "path": path,
        "section": section,
        "body": body[:PASSAGE_CHARS],
        "truncated": len(body) > PASSAGE_CHARS,
        "href": passage_href(path, section),
    }
