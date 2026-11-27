"""search — meaning-based vault search.

Extracted from app.py to keep the core spine atomic (P4 Atomic, CLAUDE.md
rule 4). Owns: the two searches that go beyond literal matching: embedding
similarity over an index of note heads, and query expansion by the model
followed by ordinary text search. Also the embedding tuning values, the folders
the index skips or ranks last, and the expansion prompt.

Cross-module callers reach methods here via ``self.X`` after re-binding.
Reaches into other modules: self._search (app.py) for the text pass; the index
manifest helpers in indexer.py.
Do not import from ``.app`` (it imports us, which would cycle).
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from .shared import embed_text

if TYPE_CHECKING:
    from .app import SearchApp  # noqa: F401 — for type hints only


# ─── Bind to SearchApp class as ────────────────────────────────
#   _MAX_EMBED_NOTES   = _semantic._MAX_EMBED_NOTES
#   _EMBED_TEXT_LIMIT  = _semantic._EMBED_TEXT_LIMIT
#   _EMBED_MIN_SCORE   = _semantic._EMBED_MIN_SCORE
#   _semantic_enabled  = _semantic._semantic_enabled
#   _embed_search      = _semantic._embed_search
#   _semantic_search   = _semantic._semantic_search
# Adding a new method here? Add a matching binding line in app.py.
# ─────────────────────────────────────────────────────────────────────


QUERY_EXPAND_SYSTEM = """You are a search query expander. Given a user's search query, generate alternative search terms to improve recall.

## Rules
- The FIRST terms MUST be the query's own keywords, VERBATIM — including any
  non-English characters exactly as written, and each keyword split out on its
  own line (e.g. "交房租 账号" → "交房租", "房租", "账号"). A note written in the
  query's language is found by its original words, not a translation.
- THEN add: English translations (if the query isn't English), synonyms, related concepts.
- Fix typos in the original query.
- Add date-related terms if the query implies time ("last meeting" → also search "2026-04", meeting notes).
- Return 4-8 terms, one per line. Short terms (1-3 words each).

## DO NOT:
- Do NOT return translations ONLY. If the query has non-English words, those
  words MUST appear verbatim in your output, before any translation.
- Add explanations or numbering. Return ONLY the search terms.
- Generate overly broad terms ("information", "notes") that would match everything.
- Repeat the exact same term twice."""


# Directories that never hold answerable notes.
#
# ``temp-backup`` is the retention dir declared in the vault-structure contract
# (``_vault-structure.toml`` [retention]) — pre-edit "-before-" snapshots of live
# notes. Excluded rather than merely ranked cold: a snapshot embeds almost
# identically to the note it copies, so once indexed it competes head-to-head
# with the original and can outrank it. Widening the candidate cap put two such
# copies in the top four for a career query.
_EMBED_SKIP_DIRS = {".obsidian", ".trash", "node_modules", "_attachments", "temp-backup"}


# Folders whose notes are real but are rarely the answer to a live question.
# Ranked last so a capped candidate set spends its budget on active work.
#
# ``conversations/originals/`` holds the raw provider dumps that the ingest
# skill digests into canonical notes beside them. Indexing both spends the cap
# twice on one conversation and lets the verbose original outrank its own digest.
#
# Per-machine additions go in ``[apps.search] embed_cold_prefixes`` — bulk
# app-generated output under ``30_Resources/EmptyOS/<app>/`` is vault-specific,
# so it is config rather than code (CLAUDE.md rule 15).
_EMBED_COLD_PREFIXES = (
    "40_archive/",
    "99_attachments/",
    "70_media/",
    "30_resources/conversations/originals/",
)


def _embed_candidate_order(
    rels: list[tuple[str, float]],
    cold_prefixes: tuple[str, ...] = _EMBED_COLD_PREFIXES,
) -> list[tuple[str, float]]:
    """Rank vault notes for a capped embedding candidate set.

    ``rels`` is ``(vault-relative posix path, mtime)``. Active notes first,
    cold archive/media folders last; newest first within each band.

    Exists because the candidate set is capped: on a 12.6k-note vault an
    unranked ``rglob`` walk spent the whole budget before reaching
    ``10_Projects/``. Ranking decides *which* notes the cap keeps.

    mtime is a selection heuristic only, never an authority signal — git and
    sync rewrite it (see ``.claude/rules/scoped-retrieval.md``).
    """
    def _key(item: tuple[str, float]) -> tuple[int, float]:
        rel, mtime = item
        low = rel.lower()
        cold = any(low.startswith(p) for p in cold_prefixes)
        return (1 if cold else 0, -mtime)

    return sorted(rels, key=_key)


_MAX_EMBED_NOTES = 5000          # cap candidate set; vault index already filters


_EMBED_TEXT_LIMIT = 1500         # chars of body (frontmatter removed) fed to embedding;
                                 # see shared.embed_text + EMBED_TEXT_VERSION


_EMBED_MIN_SCORE = 0.30          # filter visibly-unrelated hits


def _semantic_enabled(self) -> bool:
    """The `search.semantic` setting, for the search route: off means Enter
    does not call a model to widen the words. (AI Ask is a different
    question and widens its own retrieval regardless.) A stored value may
    be a real boolean or the text a settings page wrote ("false"), so both
    are read."""
    value = self.setting_or_config("search.semantic", True)
    if isinstance(value, str):
        return value.strip().lower() not in ("false", "0", "no", "off")
    return bool(value)


# Embedding-based vault search ──────────────────────────────────
# Uses BaseApp.embedding_index() which is backed by emptyos.sdk.embeddings.
# Note bodies are embedded once (~$0.03 for a 3000-note vault), cached
# by content hash, queryable in a few ms thereafter.
# Tuning constants are at the top of this module.
async def _embed_search(
    self, query: str, top: int = 15
) -> tuple[list, list[float], str, dict]:
    """Embedding-cosine vault search. Returns (paths, scores, method, meta)
    where method ∈ {"embed", "grep"} and meta carries the candidate-set
    accounting: {"total", "indexed", "truncated"}.

    Falls back to grep when embeddings aren't available (no API key).
    Caller should surface `method` so observability reflects the actual
    path taken, not the requested one — and surface `truncated` so a
    partially-indexed vault never masquerades as a complete one.

    The candidate set is capped (`_MAX_EMBED_NOTES`, raise via
    `[apps.search] embed_max_notes`). Selection is *ranked* before it is
    capped — see `_embed_candidate_order`. Walking-and-breaking instead
    made `10_Projects/` unreachable on a 12.6k-note vault.
    """
    empty_meta = {"total": 0, "indexed": 0, "truncated": False}
    if not self.embeddings_available:
        paths = await self._search(query, top)
        return paths, [0.0] * len(paths), "grep", empty_meta

    vault = Path(self._vault_path())
    if not vault.exists():
        return [], [], "embed", empty_meta

    cap = int(self.app_config("embed_max_notes", self._MAX_EMBED_NOTES) or self._MAX_EMBED_NOTES)
    cap = max(1, cap)  # a 0/negative override must not silently index nothing
    extra = self.app_config("embed_cold_prefixes", []) or []
    cold = _EMBED_COLD_PREFIXES + tuple(
        str(x).strip().lower().rstrip("/") + "/" for x in extra if str(x).strip()
    )

    # Fast path: answer from the background-maintained manifest, touching no
    # files at all. ~86% of a warm search was re-reading notes to hash them
    # for a cache lookup the manifest already recorded. Returns None when the
    # manifest cannot serve the request, so this degrades to the walk below
    # rather than to no results.
    if self._background_index_on():
        served = self._candidates_from_manifest(cap, cold)
        if served:
            items, embs, meta = served
            from emptyos.sdk.embeddings import EmbeddingIndex

            index = EmbeddingIndex(items, embs, self._embedder())
            hits = await index.search(query, top_k=top, min_score=self._EMBED_MIN_SCORE)
            return ([h[0]["path"] for h in hits], [h[1] for h in hits], "embed", meta)

    # Discover cheaply (stat only), rank, then read just the notes we keep.
    discovered: list[tuple[str, float]] = []
    for p in vault.rglob("*.md"):
        rel = p.relative_to(vault)
        if any(part in _EMBED_SKIP_DIRS or part.startswith(".") for part in rel.parts):
            continue
        # Skip Playwright test fixtures (vault-resident but throwaway)
        if rel.name.startswith("PLAYWRIGHT-TEST-"):
            continue
        try:
            mtime = p.stat().st_mtime
        except OSError:
            continue
        discovered.append((rel.as_posix(), mtime))

    cap = int(self.app_config("embed_max_notes", self._MAX_EMBED_NOTES) or self._MAX_EMBED_NOTES)
    cap = max(1, cap)  # a 0/negative override must not silently index nothing
    ordered = _embed_candidate_order(discovered, cold)

    candidates: list[dict] = []
    scanned = 0
    for rel, _mtime in ordered:
        if len(candidates) >= cap:
            break
        scanned += 1
        p = vault / rel
        try:
            text = p.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        if not text.strip():
            continue
        candidates.append({
            "path": str(p).replace("\\", "/"),
            "text": embed_text(text, self._EMBED_TEXT_LIMIT),
        })

    meta = {
        "total": len(ordered),
        "indexed": len(candidates),
        "truncated": len(candidates) >= cap and scanned < len(ordered),
    }
    if not candidates:
        return [], [], "embed", meta

    index = await self.embedding_index(candidates, text_fn=lambda it: it["text"])
    hits = await index.search(query, top_k=top, min_score=self._EMBED_MIN_SCORE)
    paths = [it["path"] for it, _ in hits]
    scores = [s for _, s in hits]
    return paths, scores, "embed", meta


async def _semantic_search(
    self, query: str, top: int = 15, *, within: str | None = None
) -> tuple[list, list]:
    """Semantic search: LLM expands query → multi-term grep → dedup + rank.

    ``within`` narrows every term's search to one folder of the vault."""
    import asyncio

    query = self._normalize_query(query)
    # Step 1: LLM generates search terms (10s timeout — fast query expansion)
    try:
        raw = await asyncio.wait_for(
            self.think(
                f"Query: {query}",
                system=QUERY_EXPAND_SYSTEM,
                domain="text",
                temperature=0.2,
            ),
            timeout=10,
        )
        terms = [t.strip().strip("-•*").strip() for t in raw.strip().split("\n") if t.strip()]
        terms = [t for t in terms if t and len(t) < 60][:8]
    except Exception:
        terms = []

    # Deterministic recall floor: ALWAYS search the raw query + its
    # whitespace tokens, ahead of the LLM-expanded terms. Expansion often
    # drops the original-language keywords (esp. non-English — it returns
    # translations only), yet the original words are exactly what match a
    # note written in that language. Without this, a CJK query whose
    # expansion came back all-English finds nothing.
    base = [query] + [t for t in query.split() if len(t) > 1]
    seen_terms = set()
    terms = [
        t for t in base + terms
        if t and not (t in seen_terms or seen_terms.add(t))
    ]
    if not terms:
        terms = [query]

    # Step 2: Search for each term in parallel
    async def search_term(term):
        try:
            return await self._search(term, top, tokenize=False, within=within)
        except Exception:
            return []

    all_results = await asyncio.gather(*[search_term(t) for t in terms])

    # Step 3: Deduplicate and rank by frequency (more terms match = higher rank)
    path_count: dict[str, int] = {}
    for results in all_results:
        for path in results:
            path_count[path] = path_count.get(path, 0) + 1

    ranked = sorted(path_count.keys(), key=lambda p: -path_count[p])
    return ranked[:top], terms
