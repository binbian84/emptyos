"""The proactive gate's quiet days and the morning agenda (tg-life-surface T17).

Daemon-free: the gate is pure, and the agenda source runs on a bare
ProactiveApp whose call_app / call_contributions answer from fakes shaped like
the real calls (task.slot_today rows carry ``title``; reminders.upcoming is a
plain list of reminder dicts with ``text``).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from datetime import datetime
from types import SimpleNamespace

import pytest
from helpers import load_app_module

import emptyos.sdk.proactive as pro

_mod = load_app_module("proactive", "app")
ProactiveApp = _mod.ProactiveApp

MONDAY_NOON = datetime(2026, 11, 30, 12, 0)
TUESDAY_NOON = datetime(2026, 12, 1, 12, 0)
SUNDAY_NOON = datetime(2026, 11, 29, 12, 0)


def _policy(**over):
    p = dict(pro.DEFAULT_POLICY)
    p.update({"enabled": True, "quiet_start": "00:00", "quiet_end": "00:00",
              "min_gap_sec": 0, "daily_cap": 100, "kinds": {}})
    p.update(over)
    return p


def _state():
    return {"last_sent": {}, "day": {"date": "", "total": 0, "kinds": {}}, "dedup": {}}


def _decide(kind, now_dt, urgency="normal", **policy):
    return pro.decide(_policy(**policy), _state(), kind=kind, urgency=urgency, now=1.0, now_dt=now_dt)


# ── the gate ────────────────────────────────────────────────────────────


def test_a_quiet_day_holds_the_systems_own_nudges():
    held = _decide("morning-brief", SUNDAY_NOON, quiet_days=[6])
    assert (held.deliver, held.reason) == (False, "quiet-day")
    assert _decide("daily-brief", SUNDAY_NOON, quiet_days=[6]).reason == "quiet-day"
    assert _decide("morning-brief", MONDAY_NOON, quiet_days=[6]).deliver
    assert _decide("deadline", SUNDAY_NOON, urgency="critical", quiet_days=[6]).deliver


@pytest.mark.parametrize("kind", sorted(pro.QUIET_DAY_EXEMPT))
def test_what_the_user_set_up_or_asked_for_still_arrives_on_a_quiet_day(kind):
    assert _decide(kind, SUNDAY_NOON, quiet_days=[6]).deliver


@pytest.mark.parametrize("bad", [None, "1", 1, [True], [7], [-1], ["tue"]])
def test_a_malformed_quiet_days_list_never_holds_anything(bad):
    # Tuesday is weekday 1, and True == 1: an unchecked list would hold it.
    assert not pro.valid_quiet_days(bad)
    assert _decide("x", TUESDAY_NOON, quiet_days=bad).deliver


def test_defaults_quiet_days_none_and_the_agenda_off():
    assert pro.DEFAULT_POLICY["quiet_days"] == [] and pro.DEFAULT_POLICY["morning_brief_at"] == ""
    assert set(pro.DEFAULT_POLICY["kinds"]) == {"test"}


@pytest.mark.parametrize("value,minutes", [("09:30", 570), ("0:05", 5), ("23:59", 1439),
                                           ("24:00", None), ("9", None), ("", None), (None, None)])
def test_parse_hhmm(value, minutes):
    assert pro.parse_hhmm(value) == minutes


# ── the agenda source ───────────────────────────────────────────────────

TASKS = [{"title": f"task {i}", "subtitle": None, "href": "/task/", "badge": "due-today"} for i in range(5)]
REMINDERS = [{"id": "r1", "text": "dentist", "due": "2026-11-30", "time": "15:00", "status": "active"}]


def _app(tmp_path, *, tasks=None, reminders=None, lines=(), brief_at="09:30", sources=None):
    app = ProactiveApp.__new__(ProactiveApp)
    app.kernel = SimpleNamespace(config=SimpleNamespace(data_dir=tmp_path))
    pro.save_policy(tmp_path, _policy(morning_brief_at=brief_at))
    answers = {("task", "slot_today"): tasks, ("reminders", "upcoming"): reminders}
    app.asked = []

    async def call_app(app_id, method, **kw):
        app.asked.append((app_id, method, kw))
        res = answers.get((app_id, method))
        if isinstance(res, Exception):
            raise res
        return res

    async def call_contributions(target, slot):
        assert target == "proactive"
        return [({"id": f"c{i}"}, line) for i, line in enumerate(lines)] if slot == "brief_line" else []

    app.call_app, app.call_contributions = call_app, call_contributions
    return app


class _Clock(datetime):
    now_value = datetime(2026, 11, 30, 9, 45)

    @classmethod
    def now(cls, tz=None):
        return cls.now_value


def _at(when, coro_fn):
    _Clock.now_value = when
    real = _mod.datetime
    _mod.datetime = _Clock
    try:
        return asyncio.run(coro_fn())
    finally:
        _mod.datetime = real


MORNING = datetime(2026, 11, 30, 9, 45)


def test_the_agenda_names_what_is_due_and_the_contributed_lines(tmp_path):
    app = _app(tmp_path, tasks=TASKS, reminders=REMINDERS,
               lines=["先吃：酸奶 400 g（12-01 到期）。", None, "  ", "x" * 300])
    (cand,) = _at(MORNING, app._src_morning_brief)
    assert cand["kind"] == "morning-brief" and cand["dedup_key"].startswith("morning-brief:")
    assert cand["text"].split("\n") == [
        "Morning agenda",
        "Tasks due today: task 0; task 1; task 2 (+2 more)",
        "Reminders due today or overdue: dentist",
        "先吃：酸奶 400 g（12-01 到期）。",
        "x" * 199 + "…"]
    assert ("task", "slot_today", {}) in app.asked and ("reminders", "upcoming", {"days": 0}) in app.asked


@pytest.mark.parametrize("at", [datetime(2026, 11, 30, 9, 29), datetime(2026, 11, 30, 11, 0)])
def test_nothing_outside_the_window(tmp_path, at):
    assert _at(at, _app(tmp_path, tasks=TASKS)._src_morning_brief) == []


def test_a_quiet_morning_and_an_agenda_left_off_say_nothing(tmp_path):
    assert _at(MORNING, _app(tmp_path, tasks=[], reminders=[])._src_morning_brief) == []
    assert _at(MORNING, _app(tmp_path, tasks=TASKS, brief_at="")._src_morning_brief) == []


def test_a_failing_app_drops_only_its_line(tmp_path):
    app = _app(tmp_path, tasks=RuntimeError("down"), reminders=[{"text": "rent"}])
    (cand,) = _at(MORNING, app._src_morning_brief)
    assert cand["text"] == "Morning agenda\nReminders due today or overdue: rent"


def _gathered_kinds(app):
    async def run():
        return [c["kind"] for c in await app._gather()]
    return _at(MORNING, run)


def test_with_the_agenda_on_the_generic_nudges_do_not_run(tmp_path):
    app = _app(tmp_path, tasks=TASKS, reminders=REMINDERS)
    app.app_config = lambda key, default=None: default
    kinds = _gathered_kinds(app)
    assert "morning-brief" in kinds
    assert not {c for c in app.asked if c[1] in ("panel_todays_tasks",)}
    off = _app(tmp_path, tasks=TASKS, reminders=REMINDERS, brief_at="")
    off.app_config = lambda key, default=None: default
    _gathered_kinds(off)
    assert ("task", "panel_todays_tasks", {}) in off.asked


# ── the policy route ─────────────────────────────────────────────────────


class _Req:
    def __init__(self, body):
        self._body = body

    async def json(self):
        return self._body

    async def body(self):
        return json.dumps(self._body).encode()


def _save(app, body):
    app.write_lock = lambda key: contextlib.nullcontext()
    return asyncio.run(app.api_policy_save(_Req(body)))


@pytest.mark.parametrize("body", [{"quiet_days": [7]}, {"quiet_days": "6"}, {"morning_brief_at": "9.30"}])
def test_the_route_refuses_a_bad_value_and_saves_nothing(tmp_path, body):
    app = _app(tmp_path)
    before = pro.load_policy(tmp_path)
    assert _save(app, body)["ok"] is False
    assert pro.load_policy(tmp_path) == before


def test_the_route_saves_quiet_days_and_the_agenda_time(tmp_path):
    app = _app(tmp_path)
    assert _save(app, {"quiet_days": [6], "morning_brief_at": "08:15"})["ok"]
    pol = pro.load_policy(tmp_path)
    assert pol["quiet_days"] == [6] and pol["morning_brief_at"] == "08:15"
    assert _save(app, {"morning_brief_at": ""})["ok"] and pro.load_policy(tmp_path)["morning_brief_at"] == ""
