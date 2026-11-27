"""Presence mixin — who and what appears where in a book.

Split out of app.py (P4 Atomic). Owns: the concept graph of one passage, the
presence map (which character is in which paragraph), the book map built from
it, their two prompts and their routes.

Reaches the rest of the app through ``self``: the book readers on the spine
and the world card in scenes.py. Does not import from ``.app`` (it imports
this module).
"""

from __future__ import annotations

import logging

from emptyos.sdk import parse_llm_json, web_route

from ._helpers import _split_paragraphs

log = logging.getLogger("emptyos.reader.presence")


PRESENCE_SYSTEM = """You read short numbered paragraph fragments and decide
which named characters from the provided cast are physically present (or are
the subject of pronouns like he/she/they) in each paragraph.

Return JSON only: {"<idx>": ["<character_name>", ...], ...}

Rules:
- Use ONLY names from the provided cast list — do not invent characters.
- Resolve pronouns from preceding context: if paragraph 12 says "she touched
  the switch" and paragraph 11 was about Vashti, then 12 → ["Vashti"].
- A character mentioned-but-not-present (e.g. "she remembered her father") is
  NOT included.
- If unclear, return [] for that index — never guess.
- Output ONE JSON object covering EVERY paragraph index in the input.
- No prose, no markdown fences, no explanations.
"""

CONCEPT_SYSTEM = """You extract entities and relations from a passage of prose
for a concept-map graph. Return JSON with shape:
{"nodes": [{"id": "snake_case", "label": "Display Name", "kind": "person|place|object|idea"}, ...],
 "edges": [{"from": "id", "to": "id", "label": "verb phrase"}, ...]}

Do NOT:
- invent entities the passage doesn't mention
- return more than 8 nodes for one passage
- output anything outside the JSON object
- wrap the JSON in markdown fences
"""


class PresenceMixin:

    async def generate_concepts(self, slug: str, paragraph_index: int, text: str) -> dict:
        cache_key = f"{slug}:{paragraph_index}"
        cache = self.state_data["concept_cache"]
        if cache_key in cache:
            return {"graph": cache[cache_key], "cached": True}
        try:
            raw = await self.think(
                text.strip()[:2000],
                system=CONCEPT_SYSTEM,
                domain="reason",
                temperature=0.2,
            )
            graph = parse_llm_json(raw) or {"nodes": [], "edges": []}
        except Exception as e:
            log.warning("concept extraction failed: %s", e)
            return {"error": str(e), "graph": {"nodes": [], "edges": []}}
        if not isinstance(graph, dict):
            graph = {"nodes": [], "edges": []}
        graph.setdefault("nodes", [])
        graph.setdefault("edges", [])
        cache[cache_key] = graph
        self.save_state(self.state_data)
        return {"graph": graph}

    async def build_presence_map(self, slug: str, batch_size: int = 12) -> dict:
        """Whole-book character-presence scan (Tier C consistency).

        Walks every paragraph in batches, asks an LLM which cast members are
        present or implied via pronouns. Stores result in
        ``state_data["presence_maps"][slug] = {paragraph_idx: [names]}``.
        Cached forever — re-run via ``regen=1`` query param.

        Returns a summary {built: N, characters_seen: {...}}.
        """
        book = self._resolve_slug(slug)
        if not book:
            return {"error": f"book '{slug}' not found"}
        card = await self._ensure_world_card(slug)
        cast = [
            (c.get("name") or "").strip()
            for c in (card.get("characters") or [])
            if c.get("name")
        ]
        if not cast:
            return {"error": "no characters in world card; cannot build presence map"}

        _meta, body = self._read_book_body(book)
        paragraphs = _split_paragraphs(body)

        pmap: dict[str, list[str]] = {}
        seen_counts: dict[str, int] = {n: 0 for n in cast}
        total = len(paragraphs)
        # Sliding window: include 1 prior paragraph in each batch as pronoun
        # context, but only emit decisions for the new ones.
        for start in range(0, total, batch_size):
            end = min(total, start + batch_size)
            ctx_start = max(0, start - 1)
            chunk_lines = []
            for i in range(ctx_start, end):
                p = paragraphs[i]
                if p.startswith("##"):
                    continue
                chunk_lines.append(f"[{i}] {p[:600]}")
            if not chunk_lines:
                continue
            user_msg = (
                f"Cast: {', '.join(cast)}\n\n"
                f"Decide which cast members are present in EACH numbered paragraph "
                f"(indices {start}–{end - 1}; earlier indices are context only).\n\n"
                + "\n\n".join(chunk_lines)
            )
            try:
                raw = await self.think(
                    user_msg, system=PRESENCE_SYSTEM, domain="reason", temperature=0.1
                )
                parsed = parse_llm_json(raw) or {}
            except Exception as e:
                log.warning("presence batch %d failed: %s", start, e)
                continue
            if not isinstance(parsed, dict):
                continue
            for idx_str, names in parsed.items():
                if not isinstance(names, list):
                    continue
                clean = [n for n in names if isinstance(n, str) and n in cast]
                if clean:
                    pmap[str(idx_str)] = clean
                    for n in clean:
                        seen_counts[n] = seen_counts.get(n, 0) + 1

        self.state_data.setdefault("presence_maps", {})[slug] = pmap
        self.save_state(self.state_data)
        return {
            "ok": True,
            "slug": slug,
            "paragraphs_scanned": total,
            "paragraphs_with_subjects": len(pmap),
            "character_appearances": seen_counts,
        }

    async def book_map(self, slug: str) -> dict:
        """Aggregate the relation graph across every paragraph the user has read.

        Reads from ``concept_cache`` only — does NOT call the LLM. The map grows
        as the user reads, and shows what's been extracted so far. Edges are
        deduplicated by (from, to, label) and gain a ``weight`` count.
        """
        book = self._resolve_slug(slug)
        if not book:
            return {"error": f"book '{slug}' not found"}
        cache = self.state_data.get("concept_cache", {})
        nodes_by_id: dict[str, dict] = {}
        edges_by_key: dict[tuple, dict] = {}
        paragraphs_seen = 0

        for key, graph in cache.items():
            if not key.startswith(f"{slug}:"):
                continue
            paragraphs_seen += 1
            for n in graph.get("nodes", []) or []:
                nid = str(n.get("id") or n.get("label") or "").strip()
                if not nid:
                    continue
                cur = nodes_by_id.setdefault(nid, {"id": nid, "label": n.get("label") or nid, "kind": n.get("kind") or "", "weight": 0})
                cur["weight"] += 1
            for e in graph.get("edges", []) or []:
                f, t, lbl = e.get("from"), e.get("to"), (e.get("label") or "").strip()
                if not f or not t:
                    continue
                k = (str(f), str(t), lbl.lower())
                cur = edges_by_key.setdefault(k, {"from": f, "to": t, "label": lbl, "weight": 0})
                cur["weight"] += 1

        nodes = sorted(nodes_by_id.values(), key=lambda n: -n["weight"])
        edges = sorted(edges_by_key.values(), key=lambda e: -e["weight"])
        return {
            "slug": slug,
            "title": book["title"],
            "paragraphs_seen": paragraphs_seen,
            "paragraphs_total": None,  # filled in by frontend if needed
            "nodes": nodes,
            "edges": edges,
        }

    @web_route("POST", "/api/presence-map/{slug}")
    async def api_build_presence(self, request):
        slug = request.path_params["slug"]
        # If regen requested, wipe before rebuilding
        if request.query_params.get("regen") == "1":
            self.state_data.get("presence_maps", {}).pop(slug, None)
            self.save_state(self.state_data)
        return await self.build_presence_map(slug)

    @web_route("GET", "/api/presence-map/{slug}")
    async def api_get_presence(self, request):
        slug = request.path_params["slug"]
        pmap = self.state_data.get("presence_maps", {}).get(slug)
        if not pmap:
            return {"slug": slug, "built": False}
        # Compact summary
        char_counts: dict[str, int] = {}
        for names in pmap.values():
            for n in names:
                char_counts[n] = char_counts.get(n, 0) + 1
        return {
            "slug": slug,
            "built": True,
            "paragraphs_with_subjects": len(pmap),
            "character_appearances": char_counts,
        }

    @web_route("POST", "/api/concepts")
    async def api_concepts(self, request):
        data = await request.json()
        return await self.generate_concepts(
            data.get("slug", ""),
            int(data.get("paragraph_index", 0)),
            data.get("text", ""),
        )

    @web_route("GET", "/api/book-map/{slug}")
    async def api_book_map(self, request):
        return await self.book_map(request.path_params["slug"])
