"""Learn — study log: what the learner did on each lesson, day by day.

Extracted from app.py to keep the core spine atomic (P4 Atomic, CLAUDE.md
rule 4). Owns: the study-log store (`data/apps/learn/study-log.json`), the
rule for what one time report from the page may add, and the totals the
catalog, course page and lesson header show. It is machine bookkeeping, like
progress and SRS state, so it lives in `data/`.

Four things are counted per day, course and lesson, and nothing else:

- ``seconds``   time the lesson was open with the learner active, reported by
                the page (pages/lesson-time.js);
- ``questions`` questions asked about the lesson that got an answer (ask.py);
- ``quizzes``   quizzes submitted for the lesson (the ``learn:quiz_taken``
                event);
- ``completed`` the lesson's completion, counted once ever, on the day the
                log first sees its ``learn:lesson_completed`` event. That
                event also fires when a finished lesson is marked complete
                again, so later ones add nothing. Two consequences: a lesson
                finished before this log existed is counted on the day it is
                next marked complete, and a lesson completed again after
                "Reset progress" is not counted a second time (reset clears
                progress, not this history).

The quiz and completion counts come from the app's own events rather than
from lines inside those two routes, so the routes stay unaware of the log.

Counts only: the text of a question or an answer is never stored here.

The page's time reports are trusted. Each report is capped, so a single bad
report cannot add hours; nothing limits how many reports a client sends,
which is the right trade for a single-user daemon (the only person who can
inflate the figures is the learner they describe). Days are the server's
local dates.

A log file that exists but cannot be read is never treated as empty: reading
it as empty and then saving one count would replace the whole history. The
reads raise ``StudyLogUnreadable``, nothing is written, and the routes say so.

Cross-module callers reach methods here via ``self.X`` after re-binding.
Reaches into other modules: ``self._find_course`` (app.py).
Do not import from ``.app`` (it imports us, which would cycle).
"""

from __future__ import annotations

import asyncio
import json
import math
from datetime import date, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from emptyos.sdk import atomic_write_text, on_event, web_route

from .shared import _parse_lessons

if TYPE_CHECKING:
    from .app import LearnApp  # noqa: F401 — for type hints only


# ─── Bind to LearnApp class as ───────────────────────────────────────
#   _study_log_path     = _study_log._study_log_path
#   _load_study_log     = _study_log._load_study_log
#   _read_study_log     = _study_log._read_study_log        # async
#   _record_study       = _study_log._record_study          # async
#   on_quiz_taken_study_log       = _study_log.on_quiz_taken_study_log        # @on_event learn:quiz_taken
#   on_lesson_completed_study_log = _study_log.on_lesson_completed_study_log  # @on_event learn:lesson_completed
#   api_study_time_add  = _study_log.api_study_time_add     # POST /api/study-time
#   api_study_log       = _study_log.api_study_log          # GET  /api/study-log
# Adding a new method here? Add a matching binding line in app.py.
# ─────────────────────────────────────────────────────────────────────


FIELDS = ("seconds", "questions", "quizzes", "completed")

# The page reports every 30 s (REPORT_MS in lesson-time.js). A report may be
# late (a slow request, a throttled tab), so allow four intervals; anything
# above that is counted as this much and the reply says so (`counted`,
# `capped`). The page sends no more than this per report and keeps the rest
# for the next one, so the cap cuts nothing the page's own clock produced.
# A working value chosen by judgement. tests/test_unit_learn_study_log.py pins
# it against the page's REPORT_MS and MAX_REPORT_SECONDS.
MAX_REPORT_SECONDS = 120
# Days in the "this week" figures and in the daily list, today included.
WEEK_DAYS = 7


UNREADABLE_MESSAGE = "The study log could not be read, so nothing was changed."


class StudyLogUnreadable(RuntimeError):
    """The log file exists but could not be read or is not a log."""


def _whole(value) -> int | None:
    """A JSON number as a whole count, zero or more; None for anything else.

    An int is taken as it is, however large: ``math.isfinite`` raises on an
    int too big for a float, and a request body can carry one.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float) and math.isfinite(value) and value >= 0:
        return int(value)
    return None


def _count(value) -> int:
    """A stored count as a whole number; anything that is not one is 0."""
    return _whole(value) or 0


def _zero() -> dict:
    return dict.fromkeys(FIELDS, 0)


def bump(store: dict, day: str, course_id: str, idx: int, field: str, by: int = 1) -> int:
    """Add `by` to one count of one lesson on one day; returns the new count.

    A store entry of the wrong shape is replaced, not raised on. An unknown
    field is a programming error and raises.
    """
    if field not in FIELDS:
        raise ValueError(f"unknown study-log field: {field}")
    by_course = store.get(day)
    if not isinstance(by_course, dict):
        by_course = store[day] = {}
    by_lesson = by_course.get(course_id)
    if not isinstance(by_lesson, dict):
        by_lesson = by_course[course_id] = {}
    key = str(idx)
    counts = by_lesson.get(key)
    if not isinstance(counts, dict):
        counts = by_lesson[key] = {}
    counts[field] = _count(counts.get(field)) + by
    return counts[field]


def _iter_counts(store: dict):
    """Yield (day, course_id, lesson_key, {field: n}) for every well-formed
    lesson entry, with every field present and damaged values read as 0."""
    for day, by_course in store.items():
        if not isinstance(by_course, dict):
            continue
        for course_id, by_lesson in by_course.items():
            if not isinstance(by_lesson, dict):
                continue
            for key, counts in by_lesson.items():
                if isinstance(counts, dict):
                    yield day, course_id, key, {f: _count(counts.get(f)) for f in FIELDS}


def _add(into: dict, counts: dict) -> None:
    for f in FIELDS:
        into[f] += counts[f]


def course_totals(store: dict, course_id: str) -> dict:
    """All-time counts for one course: ``{"total": {field: n}, "lessons":
    {idx: {field: n}}}``. A lesson with nothing recorded is absent."""
    total = _zero()
    lessons: dict[str, dict] = {}
    for _day, cid, key, counts in _iter_counts(store):
        if cid != course_id or not any(counts.values()):
            continue
        _add(total, counts)
        _add(lessons.setdefault(key, _zero()), counts)
    return {"total": total, "lessons": lessons}


def summarize(store: dict, today: date) -> dict:
    """Counts across every course: today, the last WEEK_DAYS days, all time,
    seconds per course, and one row per day of the week window (oldest first,
    days with nothing recorded included as zeros so the list has no gaps)."""
    window = [(today - timedelta(days=n)).isoformat() for n in range(WEEK_DAYS - 1, -1, -1)]
    per_day = {d: _zero() for d in window}
    total = _zero()
    by_course: dict[str, int] = {}
    for day, course_id, _key, counts in _iter_counts(store):
        _add(total, counts)
        if counts["seconds"]:
            by_course[course_id] = by_course.get(course_id, 0) + counts["seconds"]
        if day in per_day:
            _add(per_day[day], counts)
    week = _zero()
    for counts in per_day.values():
        _add(week, counts)
    return {
        "today": per_day[today.isoformat()],
        "week": week,
        "total": total,
        "seconds_by_course": by_course,
        "days": [{"date": d, **counts} for d, counts in per_day.items()],
    }


def report_seconds(raw) -> int | None:
    """Whole seconds from a page report, or None when it is not a count.

    A fraction is rounded down; a report under one second is 0 (nothing to
    add). The cap is applied by the caller, which reports it.
    """
    return _whole(raw)


# ─── State persistence ──────────────────────────────────────────────


def _study_log_path(self) -> Path:
    return self.data_dir / "study-log.json"


def _load_study_log(self) -> dict:
    """The log as stored. A missing file is an empty log; a file that is
    there but unreadable raises StudyLogUnreadable (see the module docstring).
    Call it holding ``write_lock("study-log")``: on Windows a save replaces
    the file, and that fails while another handle has it open."""
    f = self._study_log_path()
    try:
        text = f.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as e:
        raise StudyLogUnreadable(f"{type(e).__name__}: {e}") from e
    try:
        data = json.loads(text)
    except (ValueError, RecursionError) as e:
        raise StudyLogUnreadable(f"not JSON: {e}") from e
    if not isinstance(data, dict):
        raise StudyLogUnreadable(f"not a log: top level is {type(data).__name__}")
    return data


async def _read_study_log(self) -> dict | None:
    """The log for a read-only route, or None when it cannot be read (logged)."""
    try:
        async with self.write_lock("study-log"):
            return self._load_study_log()
    except StudyLogUnreadable as e:
        self.log_warn(f"study log unreadable: {e}")
        return None


def ever_counted(store: dict, course_id: str, idx: int, field: str) -> bool:
    """Whether this lesson has that count on any day."""
    key = str(idx)
    return any(cid == course_id and k == key and counts[field]
               for _day, cid, k, counts in _iter_counts(store))


def event_lesson(data) -> tuple[str, int] | None:
    """(course_id, lesson_index) from an event payload, or None when the
    payload does not name one lesson."""
    if not isinstance(data, dict):
        return None
    course_id, idx = data.get("course_id"), data.get("lesson_index")
    if not isinstance(course_id, str) or not course_id.strip():
        return None
    if isinstance(idx, bool) or not isinstance(idx, int) or idx < 0:
        return None
    return course_id.strip(), idx


async def _record_study(self, course_id: str, idx: int, field: str, by: int = 1,
                        *, once: bool = False) -> dict | None:
    """Add to one count for today and save. Returns the store as saved.

    once=True adds nothing when the lesson already has that count on any day,
    and returns the store unchanged (a lesson is completed once, however
    often it is marked complete).

    Bookkeeping must never fail the action it records (an answered question,
    a submitted quiz), so a failure here is logged and None is returned. That
    includes a log file that cannot be read: nothing is written over it.
    """
    try:
        async with self.write_lock("study-log"):
            store = self._load_study_log()
            if field not in FIELDS:
                raise ValueError(f"unknown study-log field: {field}")
            if once and ever_counted(store, course_id, idx, field):
                return store
            bump(store, date.today().isoformat(), course_id, idx, field, by)
            text = json.dumps(store, ensure_ascii=False, indent=2)
            await asyncio.to_thread(atomic_write_text, self._study_log_path(), text)
            return store
    except Exception as e:
        self.log_warn(f"study log not written ({field}): {type(e).__name__}: {e}")
        return None


# ─── The app's own events ────────────────────────────────────────────
# background=True: a log row is a pure side effect; nothing reads a result,
# and the bus should not wait on a file write.


@on_event("learn:quiz_taken", background=True)
async def on_quiz_taken_study_log(self, event):
    lesson = event_lesson(getattr(event, "data", None))
    if lesson:
        await self._record_study(lesson[0], lesson[1], "quizzes")


@on_event("learn:lesson_completed", background=True)
async def on_lesson_completed_study_log(self, event):
    lesson = event_lesson(getattr(event, "data", None))
    if lesson:
        await self._record_study(lesson[0], lesson[1], "completed", once=True)


# ─── HTTP endpoints ─────────────────────────────────────────────────


@web_route("POST", "/api/study-time")
async def api_study_time_add(self, request):
    """Add study time to one lesson, for today.

    Body: ``{course_id, lesson_index, seconds}``. Returns ``{ok, counted,
    capped, lesson_seconds, today_seconds}``: `counted` is what was added,
    `capped` says a longer report was cut to the per-report limit, and
    `lesson_seconds` is that lesson's all-time total. A report of 0 seconds
    writes nothing and just reads the totals.
    """
    try:
        body = await self.read_json(request)
    except (ValueError, RecursionError):
        # RecursionError: json.loads on a body nested thousands deep.
        return {"error": "body must be JSON"}
    if not isinstance(body, dict):
        return {"error": "body must be a JSON object"}
    course_id = body.get("course_id")
    if not isinstance(course_id, str) or not course_id.strip():
        return {"error": "course_id required"}
    course_id = course_id.strip()
    idx = body.get("lesson_index")
    if isinstance(idx, bool) or not isinstance(idx, int):
        return {"error": "lesson_index must be an integer"}
    seconds = report_seconds(body.get("seconds"))
    if seconds is None:
        return {"error": "seconds must be a number, zero or more"}
    course = self._find_course(course_id)
    if not course:
        return {"error": "course not found"}
    if idx < 0 or idx >= len(_parse_lessons(course["fm"])):
        return {"error": "lesson index out of range"}
    counted = min(seconds, MAX_REPORT_SECONDS)
    if counted:
        store = await self._record_study(course_id, idx, "seconds", counted)
        if store is None:
            return {"error": "study time could not be saved"}
    else:
        store = await self._read_study_log()
        if store is None:
            return {"error": UNREADABLE_MESSAGE}
    lesson = course_totals(store, course_id)["lessons"].get(str(idx)) or _zero()
    return {
        "ok": True,
        "counted": counted,
        "capped": seconds > counted,
        "lesson_seconds": lesson["seconds"],
        "today_seconds": summarize(store, date.today())["today"]["seconds"],
    }


@web_route("GET", "/api/study-log")
async def api_study_log(self, request):
    """Study-log totals: today, this week, all time, per course, per day.

    ``?course=<id>`` adds that course's all-time counts under ``course``
    (``{total, lessons}``), for the course page. An unknown id gives zeros.
    """
    store = await self._read_study_log()
    if store is None:
        return {"error": UNREADABLE_MESSAGE}
    out = summarize(store, date.today())
    course_id = (request.query_params.get("course") or "").strip()
    if course_id:
        out["course"] = course_totals(store, course_id)
    return out
