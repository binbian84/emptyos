"""task — read-only task routes.

Extracted from app.py to keep the core spine atomic (P4 Atomic, CLAUDE.md
rule 4). Owns: the routes that list, filter or summarise tasks (today,
overdue, agenda, calendar, focus, tags, stats, the read feed and the AI
suggestion), ``POST /api/refresh`` (re-scan the vault), the shared ``filter=``
handling, and the suggestion prompt. All of them read the indexer through
``queries``; none writes a note.

Cross-module callers reach methods here via ``self.X`` after re-binding.
Reaches into other modules: self._idx and self.list_tasks on the spine, and
self.think_cached / self.last_provenance on BaseApp for the suggestion.
Do not import from ``.app`` (it imports us, which would cycle).
"""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING

from emptyos.sdk import web_route

from . import queries

if TYPE_CHECKING:
    from .app import TaskApp  # noqa: F401 — for type hints only


# ─── Bind to TaskApp class as ────────────────────────────────
#   _apply_filter       = _views._apply_filter
#   api_tasks           = _views.api_tasks
#   api_list            = _views.api_list
#   api_focus_view      = _views.api_focus_view
#   api_today           = _views.api_today
#   api_overdue         = _views.api_overdue
#   api_tomorrow        = _views.api_tomorrow
#   api_refresh         = _views.api_refresh
#   api_someday_sample  = _views.api_someday_sample
#   api_suggest         = _views.api_suggest
#   api_calendar        = _views.api_calendar
#   api_agenda          = _views.api_agenda
#   api_focus           = _views.api_focus
#   api_read_feed       = _views.api_read_feed
#   api_tags            = _views.api_tags
#   api_recurring       = _views.api_recurring
#   api_by_context      = _views.api_by_context
#   api_stats           = _views.api_stats
# Adding a new method here? Add a matching binding line in app.py.
# ─────────────────────────────────────────────────────────────────────


TASK_SUGGEST_SYSTEM = (
    "You are a calm prioritisation assistant. Given a flat list of tasks "
    "with optional due dates, recommend what the user should do today. "
    "Output a single short paragraph (2-3 sentences) that names the top "
    "two or three tasks and a one-clause reason for each.\n\n"
    "Do NOT:\n"
    "- Use bullet points, headings, or numbered lists.\n"
    "- Recommend more than three items.\n"
    "- Echo the input list back verbatim.\n"
    "- Moralise about productivity or workload."
)


def _apply_filter(self, tasks: list[dict], request) -> list[dict] | dict:
    """?filter=today|overdue|tomorrow|this_week|later|undated narrows to
    one agenda bucket. Returns the bucket, an error dict, or the input."""
    flt = (request.query_params.get("filter") or "").strip().lower()
    if not flt:
        return tasks
    buckets = queries.agenda(tasks, date.today())
    if flt in buckets:
        return buckets[flt]
    return {"error": f"unknown filter '{flt}'", "available": list(buckets)}


@web_route("GET", "/api/tasks")
async def api_tasks(self, request):
    status = request.query_params.get("status", "open")
    open_tasks, done_tasks = await self._idx.get()
    tasks = done_tasks[:200] if status == "done" else open_tasks
    return self._apply_filter(tasks, request)


@web_route("GET", "/api/list")
async def api_list(self, request):
    items = [t.to_dict() for t in await self.list_tasks()]
    return self._apply_filter(items, request)


@web_route("GET", "/api/focus-view")
async def api_focus_view(self, request):
    """Open tasks grouped by actionability (next / waiting / someday),
    plus inferred life-domain counts for the wellbeing readout.

    The primary organizing axis — collapses a capture-graveyard backlog
    into a small Next list + a Waiting list + a collapsed Someday bin.
    """
    open_tasks, _ = await self._idx.get()
    groups = queries.group_by_actionability(open_tasks)
    return {
        "groups": groups,
        "counts": {k: len(v) for k, v in groups.items()},
        "balance": queries.domain_balance(open_tasks),
        "total": len(open_tasks),
    }


@web_route("GET", "/api/today")
async def api_today(self, request):
    open_tasks, _ = await self._idx.get()
    buckets = queries.agenda(open_tasks, date.today())
    return {
        "today": buckets.get("today", []),
        "overdue": buckets.get("overdue", []),
        "count": len(buckets.get("today", [])) + len(buckets.get("overdue", [])),
    }


@web_route("GET", "/api/overdue")
async def api_overdue(self, request):
    open_tasks, _ = await self._idx.get()
    buckets = queries.agenda(open_tasks, date.today())
    return {"tasks": buckets.get("overdue", []), "count": len(buckets.get("overdue", []))}


@web_route("GET", "/api/tomorrow")
async def api_tomorrow(self, request):
    open_tasks, _ = await self._idx.get()
    buckets = queries.agenda(open_tasks, date.today())
    return {"tasks": buckets.get("tomorrow", []), "count": len(buckets.get("tomorrow", []))}


@web_route("POST", "/api/refresh")
async def api_refresh(self, request):
    self._idx.invalidate()
    self._idx.drop_disk_cache()
    open_tasks, done_tasks = await self._idx.get()
    return {"open": len(open_tasks), "done": len(done_tasks), "status": "refreshed"}


@web_route("GET", "/api/someday-sample")
async def api_someday_sample(self, request):
    """A review-ritual sample of the someday backlog — ``?n=5`` (cap 20).

    Oldest-biased so the ancient tail gets seen; the client renders
    Promote / Snooze / Archive / Keep per row against existing endpoints.
    """
    try:
        n = int(request.query_params.get("n", 5) or 5)
    except ValueError:
        n = 5
    n = max(1, min(n, 20))
    open_tasks, _ = await self._idx.get()
    someday = queries.group_by_actionability(open_tasks)["someday"]
    return {"items": queries.someday_sample(someday, n), "total": len(someday)}


@web_route("GET", "/api/suggest")
async def api_suggest(self, request):
    """AI 'what should I do today' — the CLI ``eos task suggest``, on the
    web, fed by urgency ranking instead of raw index order. Cached per
    (day, task set); ``?live=1`` forces a fresh model call.
    """
    open_tasks, _ = await self._idx.get()
    today = date.today()
    ranked = sorted(
        open_tasks, key=lambda t: queries.compute_urgency(t, today), reverse=True
    )[:20]
    if not ranked:
        return {"suggestion": "", "from_cache": False}
    task_text = "\n".join(f"- {t.get('text', '')} (due: {t.get('due') or 'none'})" for t in ranked)
    suggestion, from_cache = await self.think_cached(
        f"Tasks:\n{task_text}",
        key={"kind": "suggest", "date": today.isoformat(), "tasks": task_text},
        system=TASK_SUGGEST_SYSTEM,
        domain="text",
        temperature=0.4,
        force_live=request.query_params.get("live") == "1",
    )
    return {
        "suggestion": suggestion,
        "from_cache": from_cache,
        "provenance": self.last_provenance() if not from_cache else None,
    }


@web_route("GET", "/api/calendar")
async def api_calendar(self, request):
    open_tasks, done_tasks = await self._idx.get()
    return queries.group_by_date(open_tasks, done_tasks)


@web_route("GET", "/api/agenda")
async def api_agenda(self, request):
    """Time-bucketed open tasks: overdue / today / tomorrow / this_week / later / undated.

    Optional ?when=overdue|today|tomorrow|this_week|later|undated returns just that bucket.
    """
    open_tasks, _ = await self._idx.get()
    buckets = queries.agenda(open_tasks, date.today())
    when = (request.query_params.get("when") or "").strip().lower()
    if when:
        if when not in buckets:
            return {"error": f"unknown bucket '{when}'", "available": list(buckets)}
        return {"when": when, "tasks": buckets[when], "count": len(buckets[when])}
    return {k: {"count": len(v), "tasks": v} for k, v in buckets.items()}


@web_route("GET", "/api/focus")
async def api_focus(self, request):
    open_tasks, _ = await self._idx.get()
    return queries.top_focus(open_tasks, limit=3)


@web_route("GET", "/api/read-feed")
async def api_read_feed(self, request):
    """Hands-free read-aloud adapter — top focus tasks for eyes-off triage."""
    try:
        limit = max(1, min(20, int(request.query_params.get("limit") or "10")))
    except ValueError:
        limit = 10
    open_tasks, _ = await self._idx.get()
    scored = queries.top_focus(open_tasks, limit=limit)
    tasks = scored if scored else open_tasks[:limit]
    items = []
    for i, t in enumerate(tasks):
        text = (t.get("text") or "").strip()
        if not text:
            continue
        items.append(
            {
                "id": f"task-{t.get('file', '')}-{t.get('line', '')}-{i}",
                "text": text,
                "source": "task",
                "file": t.get("file"),
                "line": t.get("line"),
                "act": {
                    "label": "Complete",
                    "method": "POST",
                    "url": "/task/api/toggle",
                    "body": {"file": t.get("file"), "line": t.get("line")},
                },
            }
        )
    return {"items": items, "source": "tasks", "count": len(items)}


@web_route("GET", "/api/tags")
async def api_tags(self, request):
    open_tasks, done_tasks = await self._idx.get()
    return queries.tag_counts(open_tasks, done_tasks)


@web_route("GET", "/api/recurring")
async def api_recurring(self, request):
    open_tasks, _ = await self._idx.get()
    return queries.recurring_tasks(open_tasks)


@web_route("GET", "/api/by-context")
async def api_by_context(self, request):
    open_tasks, _ = await self._idx.get()
    return queries.group_by_context(open_tasks)


@web_route("GET", "/api/stats")
async def api_stats(self, request):
    open_tasks, done_tasks = await self._idx.get()
    return queries.stats(open_tasks, done_tasks, date.today())
