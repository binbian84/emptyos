"""Search — vault search with AI-powered answers.

Three modes:
1. search: grep/semantic search across vault files
2. read: read a specific file
3. ask: RAG — search + read top results + think to synthesize answer
"""

from __future__ import annotations

import re
from pathlib import Path

from emptyos.sdk import BaseApp, cli_command, web_route

from . import ask as _ask_mod
from . import files as _files
from . import indexer as _indexer
from . import semantic as _semantic

# Module-level names that moved out with their consumers. indexer.py imports
# the embedding ones from here at call time, and the tests reach all of them
# through this module, so they stay importable from it.
from .ask import _VaultSearchTool  # noqa: F401
from .semantic import _EMBED_COLD_PREFIXES, _EMBED_SKIP_DIRS, _embed_candidate_order  # noqa: F401


# How many ranked text hits the row lane looks at when a date filter will thin
# them afterwards (the same ceiling the file-name lane ranks over).
_ROWS_WINDOW = _files.MAX_FILE_RESULTS

# The most matching notes one search pass may report. A ceiling against a
# runaway answer, set above any vault's note count rather than derived from one.
_TALLY_LIMIT = 200_000
# What a provider's own pass lists at most (the grep provider's default): the
# cap the per-word search has always had, kept for the phrase pass when that
# search is what answers.
_PASS_CAP = 200
# A word goes into the one-pass tally only when it is plain text of at least
# this many characters: the tally searches fixed strings, so a regex-shaped
# word keeps the per-word (regex) search, and a single letter would match
# nearly every line of every note.
_TALLY_MIN_WORD = 2
_REGEX_SHAPED = re.compile(r"[\\^$.|?*+()\[\]{}]")


def _tallyable(words: list[str]) -> bool:
    return bool(words) and all(
        len(w) >= _TALLY_MIN_WORD and not _REGEX_SHAPED.search(w) for w in words)


def _term_counts(matches: dict, search_terms: list[str]) -> list[int]:
    """How often each search term was seen in one note, from the text of its
    matches (casefolded -> times). A match that IS a term counts for that
    term, and so does a longer match that holds it: the tally reports the
    longest word standing at a position, so "category" is how a note that
    says it is seen to hold "cat" as well."""
    folded = [term.casefold() for term in search_terms]
    counts = [0] * len(folded)
    for text, times in matches.items():
        for index, term in enumerate(folded):
            if term in text:
                counts[index] += times
    return counts


# How many candidates are read in full to rank them exactly and cut a snippet:
# a few times the page (the count-based order is close to the final one, not
# equal to it), never fewer than _SHORTLIST_MIN nor more than _SHORTLIST_MAX.
# Judgment values. Measured 2026-11-14 on a 24,805-note vault: reading 477
# candidates took 0.55 s, 100 about 0.1 s.
_SHORTLIST_FACTOR, _SHORTLIST_MIN, _SHORTLIST_MAX = 4, 100, 600


def _shortlist(found: dict[str, list], keyword_folded: list[str], phrase_is_distinct: bool,
               top: int, truncated: frozenset | set = frozenset()) -> list[str]:
    """The candidates worth reading, from per-term match counts.

    ``found`` maps a path to one entry per search term: a count, 0 for "this
    term was not seen in it", None for "in it, count unknown". The order is
    the final ranking's own first four keys (whole phrase, distinct words,
    words in the title, occurrences) computed from the counts alone, so every
    matching note competes — not whichever 200 a provider listed first.

    The counts are lower bounds: a note in ``truncated`` was read only up to a
    bounded number of matching lines, so a word it holds further down reads as
    0. Such notes get a second, separate quota, ordered as if they held every
    word. Separate, so that long notes (which are the truncated ones) cannot
    crowd out a short note that is known to hold them all.

    When no count is known at all (a provider that returns bare paths), every
    candidate is returned in the order found, as before.
    """
    if not any(isinstance(c, int) and c > 0 for counts in found.values() for c in counts):
        return list(found)

    def key(item, generous=False):
        path, counts = item
        phrase = phrase_is_distinct and (counts[0] is None or counts[0] > 0)
        words = counts[1:] if phrase_is_distinct else counts
        stem = Path(path).stem.replace("-", " ").replace("_", " ").casefold()
        return (
            -int(phrase),
            -(len(words) if generous else sum(1 for c in words if c is None or c > 0)),
            -sum(term in stem for term in keyword_folded),
            -sum(c or 0 for c in words),
            path.casefold(),
        )

    keep = min(max(top * _SHORTLIST_FACTOR, _SHORTLIST_MIN), _SHORTLIST_MAX)
    picked = [path for path, _counts in sorted(found.items(), key=key)[:keep]]
    if truncated:
        have = set(picked)
        maybe = sorted(((p, found[p]) for p in truncated if p in found and p not in have),
                       key=lambda item: key(item, generous=True))
        picked += [path for path, _counts in maybe[:keep]]
    return picked


# Question scaffolding adds no retrieval value and makes an OR keyword search
# noisy. Keep this deliberately small and English-only: non-English tokens pass
# through unchanged, while exact-phrase search remains the first term for every
# language.
_GREP_STOP_WORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "by", "can", "did", "do",
    "does", "for", "from", "had", "has", "have", "how", "i", "in", "into",
    "is", "it", "me", "my", "of", "on", "or", "our", "should", "that",
    "the", "their", "this", "to", "was", "were", "what", "when", "where",
    "which", "who", "why", "will", "with", "would", "you", "your",
})
_GREP_MAX_KEYWORDS = 8


def _grep_query_terms(query: str) -> list[str]:
    """Exact phrase first, then distinct meaningful Unicode word tokens.

    Punctuation splits compounds (``cross-bonding`` -> ``cross``, ``bonding``)
    so ordinary prose still recalls a hyphenated query. Single-character ASCII
    tokens are too noisy as fallbacks, but the original query is always kept;
    a deliberate search for ``M`` therefore still works exactly.
    """
    query = re.sub(r"\s+", " ", (query or "").strip())
    if not query:
        return []
    keywords: list[str] = []
    seen = {query.casefold()}
    for token in re.findall(r"[^\W_]+", query, flags=re.UNICODE):
        key = token.casefold()
        if key in seen or key in _GREP_STOP_WORDS:
            continue
        if len(key) == 1 and key.isascii():
            continue
        seen.add(key)
        keywords.append(token)
        if len(keywords) >= _GREP_MAX_KEYWORDS:
            break
    return [query, *keywords]


class SearchApp(BaseApp):

    # ── File-name search over the OS file index (files.py) ──
    api_files_status          = _files.api_files_status

    api_files                 = _files.api_files

    api_files_view            = _files.api_files_view

    api_files_open            = _files.api_files_open

    _text_rows                = _files._text_rows

    _snippet_hits             = _files._snippet_hits

    # Embedding-based vault search tuning. Used by _embed_search; lifted to
    # class-top so reviewers see them next to the docstring rather than
    # mid-class between methods.
    # ── Background embedding index (extracted to indexer.py) ──
    sweep_embed_index         = _indexer.sweep_embed_index

    api_embed_index_status    = _indexer.api_embed_index_status

    api_embed_index_build     = _indexer.api_embed_index_build

    _index_manifest_path      = _indexer._index_manifest_path

    _load_index_manifest      = _indexer._load_index_manifest

    _save_index_manifest      = _indexer._save_index_manifest

    _background_index_on      = _indexer._background_index_on

    _run_index_sweep          = _indexer._run_index_sweep

    _candidates_from_manifest = _indexer._candidates_from_manifest

    _scan_vault_files         = _indexer._scan_vault_files

    _read_changed             = _indexer._read_changed

    def _vault_path(self) -> str:
        return str(self.kernel.config.notes_path or ".")

    @cli_command("search", help="Search the vault")
    async def cmd_search(self, query: str = "", mode: str = "search", top: str = "10"):
        if not query:
            self.print_rich("[dim]Usage: eos search <query> [--mode search|ask] [--top N][/dim]")
            return

        n = int(top)
        if mode == "ask":
            answer = await self._ask(query, n)
            print(answer)
        else:
            hits = await self._search_hits(query, n)
            if not hits:
                self.print_rich("[dim]No results found.[/dim]")
                return
            for h in hits:
                count = h.get("matches", 0)
                suffix = f" [dim]· {count} match{'es' if count != 1 else ''}[/dim]" if count else ""
                self.print_rich(f"  {h['path']}{suffix}")
                snippet = h.get("snippet", "")
                if snippet:
                    # Escape [ so wikilinks in note text don't read as Rich markup.
                    self.print_rich(f"    [dim]{snippet.replace('[', chr(92) + '[')}[/dim]")

    @web_route("GET", "/api/search")
    async def api_search(self, request):
        query = request.query_params.get("q", "")
        top = int(request.query_params.get("top", "15"))
        semantic = request.query_params.get("semantic", "").lower() in ("1", "true", "yes")
        # The Settings toggle: with it off, Enter is the plain (fast) search —
        # no model call to widen the words first.
        semantic = semantic and self._semantic_enabled()
        mode = (request.query_params.get("mode", "") or "").lower()
        if not query:
            return {"results": [], "query": ""}

        # rows=1 — the page's TEXT lane: the same answer, plus `rows` in the
        # row shape the file-name lane uses (path, date, size, snippet), with
        # the Where / Type / When filters applied HERE rather than by the page
        # over whatever the first N happened to be. Without rows=1 nothing
        # below changes.
        want_rows = request.query_params.get("rows", "").lower() in ("1", "true", "yes")
        filters, within = None, None
        if want_rows:
            filters = _files.parse_filters(request.query_params)
            if "error" in filters:
                return {"results": [], "rows": [], "query": query, "error": filters["error"]}
            within = _files.text_lane_root(filters, self._vault_path())
            if within is None:      # these filters leave note text nothing to search
                return {"results": [], "rows": [], "query": query}
            if mode == "embed":
                mode = ""           # rows are served by the term search only

        # Embedding-based path: highest-quality semantic recall, no LLM round-trip.
        # Triggered explicitly via mode=embed (or implicitly when semantic=1 and
        # embeddings are available — see _semantic_search fallback chain).
        if mode == "embed":
            try:
                paths, scores, used_method, meta = await self._embed_search(query, top)
                # used_method == "grep" when embeddings are unavailable and we
                # fell through. Surface that honestly so analytics doesn't
                # think every mode=embed request actually hit embeddings.
                self.log_activity(
                    {"action": "search", "query": query, "results": len(paths), "mode": used_method}
                )
                await self.emit("search:query", {"query": query, "results": len(paths), "mode": used_method})
                return {
                    "results": [{"path": p, "score": round(s, 3)} for p, s in zip(paths, scores)],
                    "query": query,
                    "mode": used_method,
                    # Partial coverage must never be silent: the cap decides how
                    # much of the vault embeddings can see at all.
                    "truncated": meta["truncated"],
                    "indexed": meta["indexed"],
                    # Which path served this: "manifest" (background index, no
                    # file reads) or absent (live filesystem walk). Same reason
                    # `truncated` is surfaced — a silent fallback to the slow
                    # path would look identical to a working fast one.
                    "source": meta.get("source", "walk"),
                    "total": meta["total"],
                }
            except Exception:
                # Fall through to semantic/grep on any failure
                pass

        # Semantic search with fallback to basic grep on any failure
        if semantic:
            try:
                # A date filter thins the hits afterwards: rank a wider window.
                wide = _ROWS_WINDOW if (want_rows and filters["when"]) else top
                found, terms = await self._semantic_search(query, wide, within=within)
                results = found[:top]
                self.log_activity(
                    {
                        "action": "search",
                        "query": query,
                        "results": len(results),
                        "mode": "semantic",
                    }
                )
                await self.emit(
                    "search:query", {"query": query, "results": len(results), "mode": "semantic"}
                )
                resp = {"results": results, "query": query, "expanded_terms": terms}
                if want_rows:
                    # This search returns bare paths; find each one's line.
                    hits = await self._snippet_hits(found, _grep_query_terms(query))
                    resp["rows"] = await self._text_rows(hits, filters, top)
                return resp
            except Exception:
                # Semantic failed — fall through to basic search
                pass

        # Basic grep search (also serves as fallback when semantic fails)
        rows = None
        try:
            if want_rows:
                # A date filter is applied after ranking, so rank a wider window
                # first; otherwise `top` hits are all that is needed.
                window = _ROWS_WINDOW if filters["when"] else top
                hits = await self._search_hits(query, window, within=within)
                rows = await self._text_rows(hits, filters, top)
                results = [h["path"] for h in hits[:top]]
            else:
                results = await self._search(query, top)
        except Exception:
            results, rows = [], ([] if want_rows else None)
        try:
            self.log_activity(
                {"action": "search", "query": query, "results": len(results), "mode": "search"}
            )
        except Exception:
            pass
        try:
            await self.emit("search:query", {"query": query, "results": len(results)})
        except Exception:
            pass
        fallback = semantic  # True if we fell through from a failed semantic search
        resp = {"results": results, "query": query}
        if rows is not None:
            resp["rows"] = rows
        if fallback:
            resp["fallback"] = True
            resp["expanded_terms"] = [query]

        # Supplement with app data sources (bookmarks, quickref)
        app_results = await self._search_app_sources(query)
        if app_results:
            resp["app_results"] = app_results

        return resp

    async def _search_app_sources(self, query: str) -> list[dict]:
        """Search bookmarks and quickref cards for additional results."""
        sources = []
        q = query.lower()

        try:
            bookmarks = await self.call_app("bookmarks", "list_all")
            if isinstance(bookmarks, list):
                for b in bookmarks:
                    text = f"{b.get('title', '')} {b.get('url', '')} {' '.join(b.get('tags', []))} {b.get('summary', '')}".lower()
                    if q in text:
                        sources.append(
                            {
                                "type": "bookmark",
                                "title": b.get("title", ""),
                                "url": b.get("url", ""),
                                "id": b.get("id", ""),
                            }
                        )
        except Exception:
            pass

        try:
            cards = await self.call_app("quickref", "search_cards", query=query)
            if isinstance(cards, list):
                for c in cards:
                    sources.append(
                        {"type": "quickref", "title": c.get("title", ""), "id": c.get("id", "")}
                    )
        except Exception:
            pass

        return sources[:10]

    @web_route("GET", "/api/read")
    async def api_read(self, request):
        path = request.query_params.get("path", "")
        if not path:
            return {"error": "path required"}
        try:
            # Resolve path — handle forward slashes from normalized JS paths
            resolved = Path(path)
            if not resolved.is_absolute():
                vault = self.kernel.config.notes_path
                if vault:
                    resolved = vault / path
            content = await self.read(str(resolved))
            return {"path": path, "content": content}
        except Exception as e:
            return {"error": str(e), "path": path}

    @web_route("GET", "/api/recent")
    async def api_recent(self, request):
        """Recent search queries from activity log."""
        entries = self.read_activity(limit=30, filter_key="action", filter_val="search")
        seen = set()
        recent = []
        for e in entries:
            q = e.get("query", "")
            if q and q not in seen:
                seen.add(q)
                recent.append({"query": q, "mode": e.get("mode", "search"), "ts": e.get("ts", "")})
        return recent[:15]

    @web_route("GET", "/api/suggest")
    async def api_suggest(self, request):
        """Quick search suggestions from recent queries + vault folder names."""
        q = request.query_params.get("q", "").lower()
        suggestions = []

        # Recent queries
        entries = self.read_activity(limit=50, filter_key="action", filter_val="search")
        seen = set()
        for e in entries:
            query = e.get("query", "")
            if query and query.lower() not in seen and (not q or q in query.lower()):
                seen.add(query.lower())
                suggestions.append({"text": query, "source": "recent"})

        # Vault top-level folders
        vault = self.kernel.config.notes_path
        if vault and vault.exists():
            for d in sorted(vault.iterdir()):
                if d.is_dir() and not d.name.startswith("."):
                    name = d.name
                    if not q or q in name.lower():
                        suggestions.append({"text": name, "source": "folder"})

        return suggestions[:20]

    @web_route("GET", "/api/stats")
    async def api_search_stats(self, request):
        """Search usage statistics."""
        entries = self.read_activity(limit=200, filter_key="action", filter_val="search")
        by_mode = {}
        queries = set()
        for e in entries:
            mode = e.get("mode", "search")
            by_mode[mode] = by_mode.get(mode, 0) + 1
            queries.add(e.get("query", ""))
        return {
            "total_searches": len(entries),
            "unique_queries": len(queries),
            "by_mode": by_mode,
        }

    @staticmethod
    def _normalize_query(query: str) -> str:
        """Strip stray punctuation from inside words (e.g. p'lan → plan)."""
        cleaned = re.sub(r"(?<=\w)[''\"'`](?=\w)", "", query)
        return re.sub(r"\s+", " ", cleaned).strip()

    async def _search(
        self,
        query: str,
        top: int = 15,
        *,
        tokenize: bool = True,
        within: str | None = None,
    ) -> list:
        """Search vault notes for matching files. Returns path strings only;
        the snippet/rank layer lives in _search_hits.

        ``tokenize=False`` preserves exact-per-term behavior for the semantic
        expander, which already owns its own multi-term recall and ranking.
        ``within`` narrows the search to one folder of the vault.
        """
        hits = await self._search_hits(query, top, tokenize=tokenize, within=within)
        return [h["path"] for h in hits]

    async def _search_hits(
        self,
        query: str,
        top: int = 15,
        *,
        tokenize: bool = True,
        within: str | None = None,
    ) -> list[dict]:
        """Grounded vault note search: [{path, snippet, matches}, ...].

        ``within`` is the folder to search (default: the whole vault) — the
        Where filter, applied by the search itself instead of by filtering the
        first ``top`` hits afterwards.

        Search the exact phrase plus meaningful query tokens, union the
        candidate files, then inspect their real text. Rank exact-phrase hits
        first, followed by distinct-term coverage, filename coverage, total
        occurrences, and matching-line count. This keeps title/phrase lookups
        strong while making ordinary natural-language questions retrievable;
        repeating one common word cannot outrank a note covering the question.
        Only markdown files survive even when a provider ignores ``glob``.
        """
        import asyncio

        query = self._normalize_query(query)
        if not query:
            return []
        search_terms = _grep_query_terms(query) if tokenize else [query]

        where = within or self._vault_path()
        phrase_is_distinct = len(search_terms) > 1
        words = search_terms[1:] if phrase_is_distinct else search_terms

        async def _find(term: str, **more):
            try:
                return await self.search(term, path=where, glob="*.md", **more)
            except Exception:
                return []

        # A pass costs the same whatever it looks for (measured 2026-11-14,
        # 24,805 notes: about 0.5 s, all cores), so a pass per term made a
        # seven-word question seven times as slow as one word. When the words
        # are plain text they are tallied together in ONE pass, and — for a
        # question of several words — the whole phrase gets a pass of its own:
        # the tally reads a bounded number of lines per note, and in a long
        # note the words fill those lines before the phrase appears (measured:
        # 18 phrase hits in a top 20 became 1). Anything else — a regex-shaped
        # or one-letter word, a provider with no tally, a tally that failed or
        # grew too large — is searched a pass per term, as it always was.
        tallies: list = []
        with_phrase: list | None = None
        if _tallyable(words):
            # Longest first: where two words start at the same place the tally
            # reports the first listed, and the longer one holds the shorter.
            by_length = sorted(words, key=len, reverse=True)
            tallies, with_phrase = await asyncio.gather(
                _find(by_length[0], mode="tally", patterns=by_length, limit=_TALLY_LIMIT),
                _find(search_terms[0], limit=_TALLY_LIMIT) if phrase_is_distinct
                else asyncio.sleep(0, result=[]),
            )
        head = tallies[0] if tallies and isinstance(tallies[0], dict) else {}
        tallied = head.get("tally") is True
        batches: list = []
        if not tallied:
            # The phrase pass, if it ran, is not run again — and keeps the cap
            # a pass has always had.
            first = [(with_phrase or [])[:_PASS_CAP]] if with_phrase is not None and phrase_is_distinct else []
            rest = search_terms[len(first):]
            batches = first + list(await asyncio.gather(*[_find(term) for term in rest]))

        keyword_terms = search_terms[1:] if tokenize and len(search_terms) > 1 else [query]
        query_folded = query.casefold()
        keyword_folded = [term.casefold() for term in keyword_terms]
        exact_phrase_is_distinct = len(search_terms) > 1
        vault_prefix = str(self._vault_path()).replace("\\", "/").rstrip("/") + "/"
        vault_folded = vault_prefix.casefold()

        def _note(p: str) -> bool:
            # Enforce md-only even when the provider ignored the glob (the
            # plain-grep fallback has no --include wiring), and skip dot-folders.
            if not p or not p.lower().endswith(".md"):
                return False
            # Only folders BELOW the vault are judged: a vault that itself sits
            # under a dot-folder is still searched. (Compared ignoring case and
            # slash style; cut by the prefix's own length, not a folded copy's.)
            rel = p.replace("\\", "/")
            if rel[:len(vault_prefix)].casefold() == vault_folded:
                rel = rel[len(vault_prefix):]
            return not any(part.startswith(".") for part in rel.split("/") if part)

        def _candidates() -> list[str]:
            # path -> one entry per search term: times seen, 0 = not seen in
            # this note, None = in it, count unknown.
            found: dict[str, list] = {}
            truncated: set[str] = set()
            if tallied:
                lead = [0] if phrase_is_distinct else []
                for row in tallies[1:]:
                    p = row.get("path", "") if isinstance(row, dict) else ""
                    if not _note(p) or not isinstance(row.get("matches"), dict):
                        continue
                    found[p] = lead + _term_counts(row["matches"], words)
                    if row.get("truncated"):
                        truncated.add(p)
                extra = 0
                for result in with_phrase or []:
                    p = result.get("path", "") if isinstance(result, dict) else str(result)
                    if p in found:
                        found[p][0] = None
                    elif extra < _PASS_CAP and _note(p):
                        # In the phrase pass only: the phrase is read as a
                        # regex and the words as text, so a regex-shaped phrase
                        # can match notes that hold none of the words. Such
                        # notes come with no counts to order them by, so they
                        # keep the cap a pass has always had.
                        found[p] = [None] * len(search_terms)
                        extra += 1
            else:
                for index, results in enumerate(batches):
                    for result in results:
                        p = result.get("path", "") if isinstance(result, dict) else str(result)
                        if p not in found:
                            if not _note(p):
                                continue
                            found[p] = [0] * len(search_terms)
                        found[p][index] = None
            return _shortlist(found, keyword_folded, exact_phrase_is_distinct, top, truncated)

        # Up to every note in the vault passes through here: off the event loop.
        paths = await asyncio.to_thread(_candidates)

        def _scan() -> list[dict]:
            ranked: list[tuple[tuple, dict]] = []
            for p in paths:
                try:
                    text = Path(p).read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                phrase_hit = False
                matched_terms: set[int] = set()
                occurrence_count = 0
                matching_lines = 0
                snippet = ""
                snippet_rank = (-1, -1, -1)
                for line in text.splitlines():
                    folded = line.casefold()
                    phrase_here = exact_phrase_is_distinct and query_folded in folded
                    line_terms = {
                        index for index, term in enumerate(keyword_folded)
                        if term in folded
                    }
                    if not phrase_here and not line_terms:
                        continue
                    matching_lines += 1
                    if phrase_here:
                        phrase_hit = True
                    matched_terms.update(line_terms)
                    line_occurrences = sum(folded.count(keyword_folded[i]) for i in line_terms)
                    occurrence_count += line_occurrences
                    rank = (int(phrase_here), len(line_terms), line_occurrences)
                    if rank > snippet_rank:
                        snippet_rank = rank
                        snippet = line.strip()

                # Preserve the pre-T14 behavior for regex-shaped provider hits:
                # keep the candidate even if literal verification found no line.
                if not matching_lines:
                    matching_lines = 1
                stem = Path(p).stem.replace("-", " ").replace("_", " ").casefold()
                title_coverage = sum(term in stem for term in keyword_folded)
                hit = {
                    "path": p.replace("\\", "/"),
                    "snippet": _files.snippet_window(
                        snippet, ([query] if exact_phrase_is_distinct else []) + keyword_terms),
                    "matches": matching_lines,
                }
                rank_key = (
                    int(phrase_hit),
                    len(matched_terms),
                    title_coverage,
                    occurrence_count,
                    matching_lines,
                )
                ranked.append((rank_key, hit))

            ranked.sort(key=lambda row: (
                -row[0][0], -row[0][1], -row[0][2], -row[0][3], -row[0][4],
                row[1]["path"].casefold(),
            ))
            return [hit for _rank, hit in ranked]

        hits = await asyncio.to_thread(_scan)
        return hits[:top]

    async def voice_search(self, query: str) -> dict:
        """Voice/Aura wrapper over _search — speak the hit count + top note names
        and hand back a card + a link into the full search page with the query
        pre-loaded. The verb registry's `voice` surface dispatches here."""
        query = (query or "").strip()
        if not query:
            return {"say": "What should I search your vault for?"}
        paths = await self._search(query, top=5)
        if not paths:
            return {"say": f"I didn't find any notes matching {query}."}

        def _name(p: str) -> str:
            return p.rsplit("/", 1)[-1][:-3] if p.endswith(".md") else p.rsplit("/", 1)[-1]

        names = [_name(p) for p in paths]
        n = len(paths)
        say = f"Found {n} note{'s' if n != 1 else ''} matching {query}. Top result: {names[0]}."
        from urllib.parse import quote

        return {
            "say": say,
            "card": {"renderer": "task-list", "data": [{"text": nm} for nm in names]},
            "link": {"text": "Open in search", "href": f"/search/?q={quote(query, safe='')}"},
        }

    # ── Vault overview (landing page data) ─────────────────
    @web_route("GET", "/api/vault-overview")
    async def api_vault_overview(self, request):
        """Vault stats, recent files, folder breakdown, popular tags for the landing page.

        Uses VaultIndex (in-memory) instead of os.walk for instant response.
        """
        import time as _time

        vi = self.kernel.services.get("vault_index")
        if not vi or not vi._files:
            return {"folders": [], "recent_files": [], "tags": {}, "total_files": 0}

        # Folder breakdown (top-level)
        folders: dict[str, int] = {}
        for entry in vi._files.values():
            top = entry["folder"].split("/")[0] if entry["folder"] else "_root"
            folders[top] = folders.get(top, 0) + 1

        # Recent files (top 12 by mtime from index)
        by_mtime = sorted(vi._files.values(), key=lambda e: -e.get("modified", 0))
        now = _time.time()
        recent = []
        for entry in by_mtime[:12]:
            age = now - entry.get("modified", 0)
            if age < 3600:
                ago = f"{int(age / 60)}m ago"
            elif age < 86400:
                ago = f"{int(age / 3600)}h ago"
            else:
                ago = f"{int(age / 86400)}d ago"
            recent.append(
                {
                    "path": entry["path"],
                    "name": entry["name"],
                    "folder": entry["folder"],
                    "ago": ago,
                }
            )

        # Sort folders by PARA order
        _PARA = self.vault_config(
            "para_folders", "Inbox,Projects,Areas,Resources,Archive,Journal,Attachments"
        )
        _para_names = [f.strip() for f in _PARA.split(",")]
        para_order = {}
        for i, name in enumerate(_para_names):
            for k in folders:
                if name.lower() in k.lower():
                    para_order[k] = i
                    break
        folder_list = [
            {"name": k, "count": v, "order": para_order.get(k, 99)}
            for k, v in folders.items()
            if k != "_root"
        ]
        folder_list.sort(key=lambda x: x["order"])

        # Tags from index — sorted by count descending
        tag_data = vi.tag_counts()
        top_tags = sorted(tag_data.items(), key=lambda x: -x[1])[:20]

        # Search stats
        entries = self.read_activity(limit=200, filter_key="action", filter_val="search")
        total_searches = len(entries)
        unique_queries = len({e.get("query", "") for e in entries})

        return {
            "total_files": vi.file_count(),
            "folders": folder_list,
            "recent_files": recent,
            "tags": [{"name": t, "count": c} for t, c in top_tags],
            "search_stats": {"total": total_searches, "unique": unique_queries},
        }

    # ── Ask (extracted to ask.py) ──
    api_ask               = _ask_mod.api_ask
    _resolve_tool_capable = _ask_mod._resolve_tool_capable
    _ask_agentic          = _ask_mod._ask_agentic
    _ask                  = _ask_mod._ask

    # ── Semantic (extracted to semantic.py) ──
    _MAX_EMBED_NOTES  = _semantic._MAX_EMBED_NOTES
    _EMBED_TEXT_LIMIT = _semantic._EMBED_TEXT_LIMIT
    _EMBED_MIN_SCORE  = _semantic._EMBED_MIN_SCORE
    _semantic_enabled = _semantic._semantic_enabled
    _embed_search     = _semantic._embed_search
    _semantic_search  = _semantic._semantic_search
