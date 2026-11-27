"""search — answer a question from the vault.

Extracted from app.py to keep the core spine atomic (P4 Atomic, CLAUDE.md
rule 4). Owns: the ``/api/ask`` route and the two ways it answers: one retrieval
pass followed by a grounded reply, or a tool loop in which a tool-capable
provider searches and reads the vault itself. Also the two answer prompts and
the ``VaultSearch`` tool handed to that loop.

Cross-module callers reach methods here via ``self.X`` after re-binding.
Reaches into other modules: self._search, self._embed_search and
self._semantic_search (app.py, semantic.py) to retrieve.
Do not import from ``.app`` (it imports us, which would cycle).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from emptyos.sdk import web_route
from emptyos.sdk.agent_tools.base import Tool, ToolResult

if TYPE_CHECKING:
    from .app import SearchApp  # noqa: F401 — for type hints only


# The alias is ``_ask_mod`` because ``_ask`` is itself a method (name-collision
# rule in .claude/rules/multi-module-apps.md).
# ─── Bind to SearchApp class as ────────────────────────────────
#   api_ask                = _ask_mod.api_ask
#   _resolve_tool_capable  = _ask_mod._resolve_tool_capable
#   _ask_agentic           = _ask_mod._ask_agentic
#   _ask                   = _ask_mod._ask
# Adding a new method here? Add a matching binding line in app.py.
# ─────────────────────────────────────────────────────────────────────


VAULT_RAG_SYSTEM = """You are a knowledge assistant answering questions from a personal note vault (markdown files).

## Rules
- Answer based ONLY on the provided notes. If the notes don't contain the answer, say so clearly.
- Cite sources: mention note titles so the user can find the original.
- Be concise: 2-4 sentences for factual questions, up to a paragraph for analytical questions.
- If multiple notes conflict, acknowledge the discrepancy.

## DO NOT:
- Invent information not in the provided notes.
- Give generic knowledge-base answers when the user is clearly asking about their personal data.
- Start with "Based on your notes..." — they know where the data comes from."""


AGENTIC_VAULT_SYSTEM = """You are a knowledge assistant answering a question from the user's personal markdown note vault.

You have two tools:
- VaultSearch(query): full-text search the vault, returns matching note paths.
- Read(path): read a note's full contents (pass a path VaultSearch returned).

## Workflow
1. Search the vault for the question. Use the user's EXACT terms first — including
   any non-English terms verbatim. Do NOT translate before trying the original.
2. If the first search returns nothing, try synonyms, an English translation, or
   the individual keywords one at a time.
3. Read the most promising notes before answering — don't answer off the path list alone.
4. Answer ONLY from what you actually read. Mention the note(s) you found it in.

## Rules
- The user's data is personal. A query like "交房租 账号" means a specific note exists —
  search for it, never answer from general knowledge.
- Be concise: 2-4 sentences for a factual lookup.
- If, after genuinely searching, you can't find it, say so and suggest terms to try.

## DO NOT
- Answer before searching.
- Invent information that wasn't in a note you read.
- Refuse or pre-translate a non-English query — search it verbatim first."""


class _VaultSearchTool(Tool):
    """Full-text vault search tool for the agentic AI-ask loop.

    Backs onto the search app's own ``_search`` (grep over the vault), so the
    model gets the same recall the RAG path uses — but can iterate: search,
    read, search again with different terms. This is what lets a non-agentic
    provider (ollama, openai-mini) find a note the way claude-cli does natively.
    """

    name = "VaultSearch"
    description = (
        "Full-text search across the user's personal markdown vault. Returns "
        "matching note file paths. Find candidate notes, then Read the most "
        "relevant. Try the user's exact terms first, then synonyms/translations."
    )
    permission = "auto"
    readonly = True
    input_schema = {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "Search keywords — the user's exact terms, a translation, or a synonym",
            },
            "top": {"type": "integer", "description": "Max results (default 10)"},
        },
        "required": ["query"],
    }

    async def run(self, app, **kwargs) -> ToolResult:
        query = (kwargs.get("query") or "").strip()
        if not query:
            return ToolResult(ok=False, content="error: query is required")
        top_raw = kwargs.get("top")
        try:
            top = int(top_raw) if top_raw is not None else 10
        except (TypeError, ValueError):
            top = 10
        try:
            paths = await app._search(query, top)
        except Exception as e:
            return ToolResult(ok=False, content=f"search error: {e}")
        if not paths:
            return ToolResult(
                ok=False,
                content=f"No notes matched '{query}'. Try different keywords, a translation, or single terms.",
            )
        listing = "\n".join(f"- {p}" for p in paths)
        return ToolResult(
            ok=True,
            content=f"{len(paths)} notes matched '{query}':\n{listing}",
            display={"query": query, "count": len(paths)},
        )


@web_route("GET", "/api/ask")
async def api_ask(self, request):
    query = request.query_params.get("q", "")
    top = int(request.query_params.get("top", "5"))
    provider = request.query_params.get("provider", "")
    if not query:
        return {"error": "q required"}
    answer, used_provider, latency = await self._ask(query, top, provider=provider)
    await self.emit("search:query", {"query": query, "mode": "ask", "provider": used_provider})

    # Get available providers for retry buttons
    cap = self.kernel.capability("think")
    available = []
    for p in cap.providers:
        try:
            if await p.available() and p.name not in [a["name"] for a in available]:
                available.append({"name": p.name})
        except Exception:
            pass

    return {
        "answer": answer,
        "query": query,
        "provider": used_provider,
        "latency_ms": latency,
        "available_providers": available,
        "provenance": self.last_provenance(),
    }


# Agentic AI-ask ────────────────────────────────────────────────
# A tool-capable provider (ollama, openai-mini) gets VaultSearch + Read
# tools and iterates like claude-cli does natively — searching the vault
# itself rather than answering only from the pre-retrieved RAG context.
# Gated behind the dark flag [apps.search] feature.agentic-ask.enabled.
def _resolve_tool_capable(self, name: str):
    """Find a ToolCapableProvider by name across the think chain + domain/bucket
    sub-chains. Returns None for unknown names and for NativelyAgenticProviders
    (claude-cli) — those already run their own loop and stay on the RAG path."""
    try:
        from emptyos.capabilities.providers._tool_capable import ToolCapableProvider
    except Exception:
        return None
    for p in self.kernel.capability("think").all_providers():
        if p.name == name and isinstance(p, ToolCapableProvider):
            return p
    return None


async def _ask_agentic(self, query: str, provider_name: str, context_parts: list) -> str | None:
    """Answer via a bounded read-only tool loop. Returns the answer text, or
    None if the provider isn't tool-capable / unavailable / produced nothing
    (caller then falls back to the pure-RAG path for the same provider).

    Seeded with the semantically-retrieved notes (``context_parts``) because
    VaultSearch is plain grep and can't reliably match multi-word CJK on its
    own — the seed carries recall, the tools let the model dig further."""
    provider = self._resolve_tool_capable(provider_name)
    if provider is None:
        return None
    try:
        if not await provider.available():
            return None
    except Exception:
        return None

    import time as _time

    from emptyos.sdk.agent_loop import AgentSession, run_turn
    from emptyos.sdk.agent_tools.read import ReadTool

    tools = {"VaultSearch": _VaultSearchTool(), "Read": ReadTool()}
    session = AgentSession(
        id=f"search-ask-{int(_time.monotonic() * 1000)}",
        provider_kind=provider.kind,
    )
    seed = ""
    if context_parts:
        seed = "\n\n[Candidate notes already found — read more or search again as needed]\n" + (
            "\n\n".join(context_parts)[:3000]
        )
    try:
        turn = await run_turn(
            session=session,
            user_text=f"{query}{seed}",
            provider=provider,
            tools=tools,
            tool_consent=None,  # read-only tools — nothing to gate
            events=None,
            app_ref=self,
            system=AGENTIC_VAULT_SYSTEM,
            max_iters=6,
            temperature=0.3,
        )
    except Exception:
        return None

    texts = [
        getattr(b, "text", "")
        for b in turn.assistant_blocks
        if getattr(b, "type", "") == "text"
    ]
    answer = "\n".join(t for t in texts if t).strip()
    if not answer:
        return None
    # Mirror _think_with_provider so last_provenance() reflects the agentic call.
    self._record_think_provider({
        "provider": provider_name,
        "is_cloud": bool(getattr(provider, "is_cloud", False)),
        "model": getattr(provider, "model", None),
        "latency_ms": None,
    })
    return answer


async def _ask(self, query: str, top: int = 5, provider: str = "") -> tuple[str, str, int]:
    """RAG: search vault, read top results, synthesize answer.

    Returns (answer, provider_name, latency_ms).
    """
    import asyncio
    import time

    # Retrieval — embedding-cosine recall FIRST when available. A natural-
    # language question ("what is the IEC 60287 ampacity master equation")
    # embeds close to the note that answers it; keyword grep + frequency
    # ranking instead buries the specific note under hundreds of broad-
    # keyword matches (a whole-word AND on "60287" never even matches
    # "60287-1-1"), which produced confident false negatives. Fall back to
    # the LLM-expansion + multi-term grep path, which stays LOAD-BEARING:
    # it's the no-embeddings / CJK-keyword recall AND the seed for the
    # agentic loop. Don't make this lazy.
    results = []
    # Scoped-first (Rule-9 2nd consumer of BaseApp.scoped_retrieve, dark):
    # narrow to a folder/tag slice for a faster, more precise context when the
    # query clearly belongs to one. Falls through to whole-vault on any miss,
    # so flag-off (or no usable scope) is byte-identical to the path below.
    if self.app_config("feature.scoped-first.enabled", False) and self.embeddings_available:
        try:
            _sres = await self.scoped_retrieve(query, top_k=top)
            if _sres.usable:
                results = [s["path"] for s in _sres.snippets]
        except Exception:
            results = []
    if not results and self.embeddings_available:
        try:
            results, _scores, _method, _meta = await self._embed_search(query, top)
        except Exception:
            results = []
    if not results:
        results, _terms = await self._semantic_search(query, top)

    async def _read_safe(path):
        try:
            content = await self.read(path)
            return f"--- {path} ---\n{content[:2000]}"
        except Exception:
            return None

    parts = await asyncio.gather(*[_read_safe(p) for p in results[:top]])
    context_parts = [p for p in parts if p]

    if not context_parts:
        prompt = (
            f"The user asked: {query}\n\n"
            f"No relevant notes were found in the vault. "
            f"If this seems like a personal question about their data, say you couldn't find "
            f"relevant notes and suggest more specific search terms. "
            f"Otherwise, answer briefly from general knowledge."
        )
    else:
        context = "\n\n".join(context_parts)
        prompt = f"Question: {query}\n\nVault notes:\n{context}"

    settings = self.kernel.services.get_optional("settings")
    TIMEOUT = 30
    default_order = "ollama,claude-cli,openai"
    if settings:
        TIMEOUT = int(settings.get("search.ai_timeout", 30) or 30)
        default_order = settings.get("search.ai_providers", default_order) or default_order

    # Provider order: explicit > settings > default
    if provider:
        providers_to_try = [provider]
    else:
        providers_to_try = [p.strip() for p in default_order.split(",") if p.strip()]

    # Agentic AI-ask: tool-capable providers (ollama, openai-mini) get a
    # VaultSearch + Read loop, SEEDED with the retrieved notes, so they can
    # confirm + dig further the way claude-cli does natively.
    agentic = bool(self.app_config("feature.agentic-ask.enabled", False))

    t0 = time.monotonic()
    result = None
    used = "none"

    think_kwargs = {"system": VAULT_RAG_SYSTEM} if context_parts else {}
    for prov in providers_to_try:
        try:
            raw = None
            # Agentic loop first for tool-capable providers; on any miss
            # (not tool-capable, unavailable, empty answer) fall through to
            # the pure-RAG path for the SAME provider.
            if agentic:
                try:
                    raw = await asyncio.wait_for(
                        self._ask_agentic(query, prov, context_parts),
                        timeout=TIMEOUT * 2,  # the loop does several round-trips
                    )
                except Exception:
                    raw = None
            if raw is None:
                raw = await asyncio.wait_for(
                    self._think_with_provider(prov, prompt, "text", think_kwargs),
                    timeout=TIMEOUT,
                )
            if raw is not None:
                result = raw
                used = prov
                break
        except TimeoutError:
            continue
        except Exception:
            continue

    # Final fallback: default chain (no timeout — last resort)
    if result is None:
        try:
            cap = self.kernel.capability("think")
            raw = await cap.execute(prompt=prompt, domain="text", **think_kwargs)
            result = raw.value
            used = raw.provider
        except Exception as e:
            result = f"All LLM providers failed or timed out. Error: {e}"
            used = "error"

    latency = round((time.monotonic() - t0) * 1000)
    return result, used, latency
