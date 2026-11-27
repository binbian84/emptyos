"""Voice-assistant — plan-then-execute dispatcher + confirm gate + debug surface.

Extracted from app.py to keep the core spine atomic (P4 Atomic, CLAUDE.md
rule 4). Owns: the Phase-1 plan/execute pair (LLM plans intent calls,
caller previews, then runs), the one-shot /api/dispatch path, the
confirm-gated intent replay (/api/confirm-intent), and /debug/intents.
Voice keeps its inline streaming dispatcher in chat_pipeline.py — these
methods serve quick-action and any caller that wants preview-then-run.

Cross-module callers reach methods here via ``self.X`` after re-binding.
Reaches into other modules: no cross-module reach (scope + validate shims
resolve on self).
Do not import from ``.app`` (it imports us, which would cycle).
"""
from __future__ import annotations

import re
import unicodedata
from typing import TYPE_CHECKING

from emptyos.sdk import web_route
from emptyos.sdk.intents import RESERVED_FOR_CONTEXT

from .intents import MAX_INTENTS_IN_PROMPT, build_plan_dict
from .prompts import PROMPTS

if TYPE_CHECKING:
    from .app import VoiceAssistantApp  # noqa: F401 — type hints only


# ─── Bind to VoiceAssistantApp class as ─────────────────────────────────
#   _plan_review_verbs = _planning._plan_review_verbs
#   plan_actions       = _planning.plan_actions
#   execute_plan       = _planning.execute_plan
#   api_plan           = _planning.api_plan
#   api_execute_plan   = _planning.api_execute_plan
#   api_dispatch       = _planning.api_dispatch
#   api_confirm_intent = _planning.api_confirm_intent
#   debug_intents      = _planning.debug_intents
# Adding a new method here? Add a matching binding line in app.py.
# ────────────────────────────────────────────────────────────────────────

# How many verbs a full-scope plan may put in its prompt. Unlike the voice
# turn (which scopes to a dozen or two for latency), a plan is one call that
# needs the verb it was asked for, so the registry is offered whole while it
# fits: 90 verbs and ~20k characters on 2026-11-24, ~220 characters each. 120
# is a product bound on that measure, ~26k characters of verb text; past it
# the verbs nearest the user's words are kept, with RESERVED_FOR_CONTEXT
# slots the always-verbs cannot take.
PLAN_INTENT_CAP = 120
def _ideographic(ch: str) -> bool:
    """A letter of a script written without spaces: CJK ideographs in every
    block, kana (with its length and iteration marks), Hangul. Each such
    character is a term, and so is each pair of neighbours."""
    return ord(ch) >= 0x2E80 and unicodedata.category(ch) in ("Lo", "Lm")


def _terms(text: str) -> set[str]:
    """The words of ``text`` for ranking: runs of letters and digits in
    scripts written with spaces (Latin with accents, Cyrillic, Greek, Thai…),
    and ideographic characters with their neighbouring pairs, a pair never
    spanning a space, punctuation or another script. Enough to tell
    "记一下运动" from "加个任务" without an embedding."""
    folded = unicodedata.normalize("NFKC", str(text or "")).lower()
    terms: set[str] = set()
    word: list[str] = []
    run: list[str] = []

    def _flush_word():
        if word:
            terms.add("".join(word))
            word.clear()

    def _flush_run():
        terms.update(run)
        terms.update(a + b for a, b in zip(run, run[1:]))
        run.clear()

    for ch in folded:
        if _ideographic(ch):
            _flush_word()
            run.append(ch)
        elif ch.isalnum() or unicodedata.category(ch) in ("Mn", "Mc"):
            _flush_run()
            word.append(ch)
        else:
            _flush_word()
            _flush_run()
    _flush_word()
    _flush_run()
    return terms


def review_verbs(registry) -> set[str] | None:
    """Verbs the registry says a plan must not run unseen: any whose
    eligibility is not ``stable`` (``gated`` is always reviewed, ``never``
    is never auto), and any whose voice entry asks for ``confirm``. The
    voice intents built from the registry carry neither field, so the plan
    reads them here. ``None`` when the registry cannot be read: an
    unreviewed run then treats every verb as needing review."""
    try:
        return {e.verb for e in registry
                if e.eligibility != "stable" or (e.voice or {}).get("confirm")}
    except Exception:  # noqa: BLE001 — a registry that cannot be read fails closed
        return None


def _needs_review(entry: dict, review: set[str] | None = frozenset()) -> bool:
    """A verb the voice turn never runs straight away: ``confirm`` (a
    confirm dialog), ``risk = "high"`` (the Apply/Reject queue), a registry
    verb that is not ``stable`` (``review``), and the voice assistant's own
    verbs (``aura.confirm`` applies a pending action). A plan that runs with
    no preview must not offer or run them."""
    if review is None:
        return True
    return (bool(entry.get("confirm")) or str(entry.get("risk") or "low").strip().lower() == "high"
            or entry.get("verb") in review or entry.get("_app_id") == "voice-assistant")


def select_plan_intents(entries: list[dict], user_text: str, limit: int = PLAN_INTENT_CAP,
                        *, unreviewed: bool = False, review: set[str] | None = frozenset()) -> list[dict]:
    """The verbs a full-scope plan offers for ``user_text``. Every verb, in
    registration order, while there are no more than ``limit`` (a stable
    prompt). Past it: the ``always`` verbs, then the rest by how many words
    they share with the user's text (verb, description, example), ties in
    registration order. Verbs that share a word with the text hold up to
    RESERVED_FOR_CONTEXT slots the always-verbs cannot take; slots they do
    not need go back to the always-verbs, then to the rest. Registration
    order alone cut the later apps out whatever was asked (the first 20 held
    no task.add, no workout.log).

    ``unreviewed``: the plan will run with no preview (``/api/dispatch``), so
    verbs that need review are not offered (``_needs_review`` with ``review``,
    from ``review_verbs``)."""
    if unreviewed:
        entries = [e for e in entries if not _needs_review(e, review)]
    if len(entries) <= limit:
        return list(entries)
    asked = _terms(user_text)

    def _score(entry: dict) -> int:
        words = _terms(" ".join(str(entry.get(k) or "") for k in ("verb", "description", "example")))
        return len(asked & words)

    always = [e for e in entries if e.get("always")]
    scored = sorted(((_score(e), i, e) for i, e in enumerate(entries) if not e.get("always")),
                    key=lambda t: (-t[0], t[1]))
    near = [e for s, _i, e in scored if s > 0]
    far = [e for s, _i, e in scored if s == 0]
    reserve = min(len(near), RESERVED_FOR_CONTEXT, limit)
    out = always[:limit - reserve]
    out += near[:limit - len(out)]
    out += always[limit - reserve:][:limit - len(out)]
    out += far[:limit - len(out)]
    return out


def _plan_limit(value) -> int:
    """A caller's ``limit``: a whole number from 1 to PLAN_INTENT_CAP, else the cap."""
    if isinstance(value, bool):
        return PLAN_INTENT_CAP
    try:
        n = int(value)
    except (TypeError, ValueError):
        return PLAN_INTENT_CAP
    return n if 1 <= n <= PLAN_INTENT_CAP else PLAN_INTENT_CAP


def _plan_review_verbs(self) -> set[str] | None:
    """``review_verbs`` over this daemon's verb registry."""
    try:
        registry = self.kernel.apps.get_verbs()
    except Exception:  # noqa: BLE001 — no registry: fail closed
        return None
    return review_verbs(registry)


async def plan_actions(self, user_text: str, scope: str = "full", limit: int = PLAN_INTENT_CAP,
                       unreviewed: bool = False) -> dict:
    """LLM-plan a sequence of intent calls for *user_text*. Does NOT execute.

    scope='full' surfaces the registry (``select_plan_intents``: all of it up
    to *limit*, past that the always verbs and the ones nearest the text).
    scope='voice' uses the same _scope_intents logic the voice path uses.
    ``unreviewed``: the plan will run with no preview; verbs that need review
    are left out.
    """
    if not user_text or not user_text.strip():
        return {"raw_reply": "", "say": "", "calls": [], "error": "empty input"}

    review = self._plan_review_verbs() if unreviewed else frozenset()
    if scope == "voice":
        scoped = self._scope_intents(None)
    else:
        scoped = select_plan_intents(list(self._intents.values()), user_text, _plan_limit(limit),
                                     unreviewed=unreviewed, review=review)
    if unreviewed:
        scoped = [e for e in scoped if not _needs_review(e, review)]

    intent_block = self._intent_prompt_block(scoped)
    system = PROMPTS.aura_system + intent_block + PROMPTS.plan_system_foot
    try:
        reply = await self.think(user_text, system=system, domain="text", temperature=0.2)
    except Exception as e:
        return {"raw_reply": "", "say": "", "calls": [], "error": f"think failed: {e}"}
    return build_plan_dict(reply or "", scoped)


async def execute_plan(self, plan: dict, only_indices: list[int] | None = None,
                       unreviewed: bool = False) -> list[dict]:
    """Run plan calls serially. Returns one result dict per requested step.

    Each step is `{"index", "verb", ok|error|skipped, "result"?}`.
    Failed steps are isolated — execution continues. Recent-apps deque is
    updated on each successful call so subsequent voice turns inherit scope.

    **The plan is untrusted.** ``POST /api/execute-plan`` (and quick-action's
    forwarder) accept a caller-supplied plan dict, and validation used to live
    only in ``build_plan_dict`` — which those endpoints never call. So every
    step is re-resolved here against the intent registry:

    * the verb must be a known, in-scope intent;
    * ``app``/``method`` are **derived from the registry entry**, never read
      from the plan — otherwise a step could name a benign verb and dispatch
      something else entirely;
    * args are re-validated against the entry's schema.

    ``build_plan_dict`` sets ``app``/``method`` from the same registry, so the
    legitimate path is unchanged; this is the defense-in-depth pass
    ``/api/confirm-intent`` already does.

    ``unreviewed`` (``/api/dispatch``, which runs with no preview): a step
    whose verb needs review (``_needs_review``) is refused, as the voice turn
    would route it to a confirm dialog or the Apply/Reject queue.
    """
    calls = plan.get("calls") or []
    indices = (
        list(range(len(calls)))
        if only_indices is None
        else [i for i in only_indices if 0 <= i < len(calls)]
    )
    idx_set = set(indices)
    review = self._plan_review_verbs() if unreviewed else frozenset()
    results: list[dict] = []
    for i, call in enumerate(calls):
        if i not in idx_set:
            results.append({"index": i, "verb": call.get("verb"), "skipped": True})
            continue
        if call.get("error"):
            results.append({"index": i, "verb": call.get("verb"), "error": call["error"]})
            continue
        verb = call.get("verb") or ""
        entry = (getattr(self, "_intents", None) or {}).get(verb)
        if entry is None:
            results.append(
                {"index": i, "verb": verb, "error": f"unknown or out-of-scope intent: {verb}"}
            )
            continue
        if unreviewed and _needs_review(entry, review):
            results.append({"index": i, "verb": verb,
                            "error": f"{verb} needs review: use the voice or chat surface, or plan and preview it"})
            continue
        # Derived, not read from the plan — see the docstring.
        app_id = entry.get("_app_id")
        method = entry.get("method")
        if not app_id or not method:
            results.append({"index": i, "verb": verb, "error": "missing app/method"})
            continue
        args = call.get("args") or {}
        ok, msg = self._validate_args(entry.get("args") or {}, args)
        if not ok:
            results.append({"index": i, "verb": verb, "error": msg})
            continue
        try:
            res = await self.call_app(app_id, method, **args)
        except Exception as e:
            results.append({"index": i, "verb": call.get("verb"), "error": str(e)})
            continue
        if app_id in self._recent_apps:
            self._recent_apps.remove(app_id)
        self._recent_apps.append(app_id)
        self._persist_recent_apps()
        results.append(
            {
                "index": i,
                "verb": call.get("verb"),
                "ok": True,
                "result": res if isinstance(res, dict) else {"value": res},
            }
        )
    return results


@web_route("POST", "/api/plan")
async def api_plan(self, request):
    """Plan-only — LLM produces a list of intent calls, nothing executes."""
    data = await request.json()
    text = (data.get("text") or "").strip()
    if not text:
        return {"error": "text required"}
    scope = data.get("scope") or "full"
    limit = _plan_limit(data.get("limit"))
    return await self.plan_actions(text, scope=scope, limit=limit)


@web_route("POST", "/api/execute-plan")
async def api_execute_plan(self, request):
    """Run a plan returned by /api/plan. Optional `only_indices` to skip steps."""
    data = await request.json()
    plan = data.get("plan")
    if not isinstance(plan, dict):
        return {"error": "plan required"}
    only = data.get("only_indices")
    if only is not None and not isinstance(only, list):
        return {"error": "only_indices must be a list"}
    results = await self.execute_plan(plan, only_indices=only)
    return {"results": results}


@web_route("POST", "/api/dispatch")
async def api_dispatch(self, request):
    """One-shot: plan + execute in a single call. The "do it for me" path
    once a caller is confident enough not to need the preview step."""
    data = await request.json()
    text = (data.get("text") or "").strip()
    if not text:
        return {"error": "text required"}
    scope = data.get("scope") or "full"
    limit = _plan_limit(data.get("limit"))
    # No preview between plan and run: verbs that need review are neither
    # offered nor run (a sentence like "yes, apply it" must not reach aura.confirm).
    plan = await self.plan_actions(text, scope=scope, limit=limit, unreviewed=True)
    if plan.get("error") or not plan.get("calls"):
        return {"plan": plan, "results": []}
    results = await self.execute_plan(plan, unreviewed=True)
    return {"plan": plan, "results": results}


@web_route("POST", "/api/confirm-intent")
async def api_confirm_intent(self, request):
    """Run an intent that was previously gated by `confirm = true`.

    Frontend calls this after the user approves the confirm dialog. Re-validates
    args (defense-in-depth) and runs the same call_app + recent-apps logic the
    inline dispatcher uses. Returns the intent's `say` / `card` for the UI to
    speak / render.
    """
    data = await request.json()
    verb = (data.get("verb") or "").strip()
    args = data.get("args") or {}
    if not verb or verb not in self._intents:
        return {"error": f"unknown intent: {verb}"}
    entry = self._intents[verb]
    ok, msg = self._validate_args(entry.get("args") or {}, args)
    if not ok:
        return {"error": msg}
    app_id = entry.get("_app_id")
    method = entry.get("method")
    try:
        result = await self.call_app(app_id, method, **args)
    except Exception as e:
        return {"error": str(e)}
    if app_id:
        if app_id in self._recent_apps:
            self._recent_apps.remove(app_id)
        self._recent_apps.append(app_id)
        self._persist_recent_apps()
    # Record to the shared undo log so a confirmed intent is reversible too.
    from emptyos.sdk.actions_log import lookup_inverse, record_action
    inverse = lookup_inverse(self.kernel, app_id, method, result) if app_id else ""
    if inverse:
        record_action(self._actions_log_path(), app=app_id, method=method,
                      args=args, result=result, inverse=inverse)
    out: dict = {"ok": True, "verb": verb, "reversible": bool(inverse)}
    if isinstance(result, dict):
        if result.get("say"):
            out["say"] = result["say"]
        card = result.get("card")
        if isinstance(card, dict) and card.get("renderer"):
            out["card"] = {
                "renderer": card["renderer"],
                "data": card.get("data"),
                "title": card.get("title"),
            }
        # Forward the deep-link so a confirmed creator / form submit still gives
        # the "go check what you just did" affordance (parity with the turn path).
        link = result.get("link")
        if isinstance(link, dict) and link.get("href"):
            out["link"] = {"text": link.get("text") or "Open", "href": link["href"]}
    return out


@web_route("GET", "/debug/intents")
async def debug_intents(self, request):
    """Debug surface — full registry plus what's currently in scope.

    Mirrors /hub/debug/panels. Use ?companion=<id> to test the scope window
    for a specific companion.
    """
    companion_id = request.query_params.get("companion") or None
    if companion_id == "":
        companion_id = None
    scoped = self._scope_intents(companion_id)
    scoped_verbs = {e.get("verb") for e in scoped}
    return {
        "registry": [
            {
                "verb": e.get("verb"),
                "app": e.get("_app_id"),
                "method": e.get("method"),
                "example": e.get("example"),
                "always": bool(e.get("always")),
                "description": e.get("description"),
                "args": e.get("args") or {},
                "card": e.get("card"),
            }
            for e in self._intents.values()
        ],
        "scoped": sorted(scoped_verbs),
        "companion": companion_id,
        "recent_apps": list(self._recent_apps),
        "max_in_prompt": MAX_INTENTS_IN_PROMPT,
        "narrators": [
            {"intent": e.get("intent"), "app": e.get("_app_id"), "method": e.get("method")}
            for e in self._narrators
        ],
    }
