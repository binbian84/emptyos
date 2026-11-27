"""Page views by origin — human, automated, unclassified (next-stage T7).

On 2026-11-04 about 97% of app-analytics' page views were walkers (the
readability sweep, pytest's browser tests), and hub's "90 views" was 49 views
plus 41 app events. These tests pin the three parts of the fix, daemon-free:

1. `emptyos.web.view_origin.classify` — the walker cookie wins and names the
   tool; a known automation user agent is the fallback; anything else is a
   person.
2. app-analytics counts views by origin BESIDE the raw counter (raw counts
   never change), calls a view with no verdict "unclassified" rather than
   human, and its heatmap counts views only.
3. `scripts/_eos_browser.eos_storage_state` marks every walker, with or
   without an auth token.
"""
from __future__ import annotations

import asyncio
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from helpers import load_app_module

from emptyos.sdk.time_series import TimeSeriesCounter, today_utc
from emptyos.web.view_origin import classify

ROOT = Path(__file__).resolve().parents[1]

CHROME = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


# ── 1. classify ───────────────────────────────────────────────────────

def test_a_person_in_a_browser_is_human():
    assert classify({}, CHROME) == {"automated": False, "agent": ""}
    assert classify(None, None) == {"automated": False, "agent": ""}


def test_the_walker_cookie_wins_and_names_the_tool():
    assert classify({"eos_auto": "check_readability"}, CHROME) == {"automated": True, "agent": "check_readability"}
    assert classify({"eos_auto": "UI Walk!<x>"}, CHROME)["agent"] == "ui-walk-x"
    assert classify({"eos_auto": ""}, CHROME) == {"automated": True, "agent": "cookie"}
    assert len(classify({"eos_auto": "a" * 99}, CHROME)["agent"]) == 40


@pytest.mark.parametrize("ua,agent", [
    ("Mozilla/5.0 (X11) AppleWebKit/537.36 HeadlessChrome/131.0.0.0 Safari/537.36", "ua:headlesschrome"),
    ("python-httpx/0.28.1", "ua:python-httpx"),
    ("python-requests/2.32", "ua:python-requests"),
    ("Python-urllib/3.13", "ua:python-urllib"),
    ("curl/8.9.1", "ua:curl"),
    ("Python/3.13 aiohttp/3.10.5", "ua:aiohttp"),
    ("Wget/1.21.4", "ua:wget"),
])
def test_automation_user_agents_are_automated(ua, agent):
    assert classify({}, ua) == {"automated": True, "agent": agent}


# ── 2. app-analytics ──────────────────────────────────────────────────

def _app():
    cls = load_app_module("app-analytics", "app", preload=("vault_mixin",)).AppAnalyticsApp
    app = object.__new__(cls)
    db = sqlite3.connect(":memory:")
    app.usage = TimeSeriesCounter(db, "usage", dims=["app", "kind", "hour"], granularity="day")
    app.view_origins = TimeSeriesCounter(db, "view_origin", dims=["app", "origin"], granularity="day")
    app.view_origin_hours = TimeSeriesCounter(db, "view_origin_hour", dims=["origin", "hour"], granularity="day")
    app.kernel = SimpleNamespace(apps=SimpleNamespace(manifests={"hub": None, "task": None}))
    return app


def _view(app, source, data):
    app._on_event(SimpleNamespace(type="ui:viewed", source=source, timestamp="2026-11-11T10:00:00", data=data))


def _req(**q):
    return SimpleNamespace(query_params=q)


def test_views_split_three_ways_and_raw_counts_are_unchanged():
    app = _app()
    _view(app, "hub", {"path": "/hub/", "automated": False, "agent": ""})
    _view(app, "hub", {"path": "/hub/", "automated": True, "agent": "pytest"})
    _view(app, "hub", {"path": "/hub/", "automated": True, "agent": "ui-walk"})
    _view(app, "hub", {"path": "/hub/"})                      # recorded before T7: no verdict
    _view(app, "task", {"path": "/task/", "automated": "yes"})  # not a bool: no verdict either
    app._on_event(SimpleNamespace(type="task:added", source="hub", timestamp="", data={"automated": False}))
    day = today_utc()
    assert app._views_split(day, day, "hub") == {"all": 4, "human": 1, "automated": 2, "unclassified": 1}
    assert app._views_split(day, day) == {"all": 5, "human": 1, "automated": 2, "unclassified": 2}
    assert app.usage.total(where={"kind": "view"}) == 5        # raw: every view, as before
    assert app.usage.total(where={"kind": "event"}) == 1       # an event is never a view


def test_unclassified_is_never_negative():
    """The two counters can drift apart (trimmed or bumped separately); a
    negative "unclassified" would make the split sum to more than the views."""
    split = load_app_module("app-analytics", "app", preload=("vault_mixin",)).origin_split
    assert split(3, 2, 2) == {"all": 3, "human": 2, "automated": 2, "unclassified": 0}
    assert split(5, 1, 1)["unclassified"] == 3


def test_backfilled_history_is_split_the_same_way():
    app = _app()
    app._bump_from_dict({"type": "ui:viewed", "source": "hub", "timestamp": "", "data": {"automated": True}})
    app._bump_from_dict({"type": "ui:viewed", "source": "hub", "timestamp": "", "data": {}})
    day = today_utc()
    assert app._views_split(day, day, "hub") == {"all": 2, "human": 0, "automated": 1, "unclassified": 1}


def test_summary_carries_the_split_beside_the_raw_counts():
    app = _app()
    _view(app, "hub", {"automated": False})
    _view(app, "hub", {"automated": True})
    s = app._summary_data(30)
    assert s["views_today"] == 2 and s["views_7d"] == 2
    assert s["views_by_origin"]["today"] == {"all": 2, "human": 1, "automated": 1, "unclassified": 0}
    assert s["views_by_origin"]["7d"]["human"] == 1 and s["views_by_origin"]["30d"]["automated"] == 1


def test_heatmap_counts_views_only_and_filters_by_origin():
    app = _app()
    _view(app, "hub", {"automated": False})
    _view(app, "hub", {"automated": True})
    _view(app, "hub", {"automated": True})
    _view(app, "hub", {})
    app._on_event(SimpleNamespace(type="hub:refreshed", source="hub", timestamp="", data={}))
    day = today_utc()

    def heat(**q):
        return asyncio.run(app.api_heatmap(_req(app="hub", days="1", **q)))

    assert heat() == {day: 4}                         # views only: the event is not a visit
    assert heat(origin="all") == {day: 4}
    assert heat(origin="human") == {day: 1}
    assert heat(origin="automated") == {day: 2}
    assert heat(origin="unclassified") == {day: 1}
    assert "error" in heat(origin="robots")
    for bad in ("x", "²", "0", "99999", "-3"):
        assert "error" in asyncio.run(app.api_heatmap(_req(app="hub", days=bad))), bad   # in-band, never a 500
    assert "error" in asyncio.run(app.api_summary(_req(days="soon")))
    assert asyncio.run(app.api_heatmap(_req(app="hub"))) == {day: 4}                     # absent → the default


def test_an_old_spike_reads_as_unclassified_not_human():
    """The 2026-11-04 shape: views with no verdict never count as a person's."""
    app = _app()
    for _ in range(49):
        _view(app, "hub", {"path": "/hub/"})
    day = today_utc()
    assert asyncio.run(app.api_heatmap(_req(app="hub", days="1", origin="human"))) == {}
    assert asyncio.run(app.api_heatmap(_req(app="hub", days="1", origin="unclassified"))) == {day: 49}


def test_nightly_trim_trims_both_counters():
    app = _app()
    app.setting = lambda key, default=None: 1          # keep one day
    app.log = lambda *_: None
    app.usage.bump({"app": "hub", "kind": "view", "hour": "00"}, at=datetime(2020, 1, 1))
    app.view_origins.bump({"app": "hub", "origin": "human"}, at=datetime(2020, 1, 1))
    app.view_origin_hours.bump({"origin": "human", "hour": "09"}, at=datetime(2020, 1, 1))
    asyncio.run(app.nightly_trim())
    assert app.usage.total() == 0 and app.view_origins.total() == 0
    assert app.view_origin_hours.total() == 0


# ── 2b. the origin filter on ranking / unused / streaks / time-of-day ──

def _mixed():
    """hub: 1 human + 2 automated + 1 unclassified view and 1 event, at 10:00.
    task: 3 automated views. journal: 2 human views at 14:00. kb: nothing."""
    app = _app()
    app.kernel.apps.manifests.update({"kb": None, "journal": None})
    for _ in range(2):
        app._on_event(SimpleNamespace(type="ui:viewed", source="journal", timestamp="2026-11-11T14:05:00",
                                      data={"automated": False}))
    _view(app, "hub", {"automated": False})
    _view(app, "hub", {"automated": True})
    _view(app, "hub", {"automated": True})
    _view(app, "hub", {})
    app._on_event(SimpleNamespace(type="hub:refreshed", source="hub", timestamp="2026-11-11T10:00:00", data={}))
    for _ in range(3):
        _view(app, "task", {"automated": True})
    return app


def test_ranking_ranks_by_the_chosen_origin_and_always_carries_the_split():
    app = _mixed()

    def rank(**q):
        out = asyncio.run(app.api_ranking(_req(**q)))
        return out["origin"], [(r["app"], r["views"]) for r in out["ranking"]], \
            {r["app"]: r["by_origin"] for r in out["ranking"]}

    hub = {"all": 4, "human": 1, "automated": 2, "unclassified": 1}
    task = {"all": 3, "human": 0, "automated": 3, "unclassified": 0}
    journal = {"all": 2, "human": 2, "automated": 0, "unclassified": 0}
    every = {"hub": hub, "task": task, "journal": journal}
    assert rank(split="1") == ("all", [("hub", 4), ("task", 3), ("journal", 2)], every)
    # task has no human view and journal no automated one: neither is ranked there.
    assert rank(origin="human") == ("human", [("journal", 2), ("hub", 1)], {"hub": hub, "journal": journal})
    assert rank(origin="automated") == ("automated", [("task", 3), ("hub", 2)], {"hub": hub, "task": task})
    # The plain call (the nav drawer's) ranks the same and does not pay for the split.
    plain = asyncio.run(app.api_ranking(_req()))
    assert [(r["app"], r["views"]) for r in plain["ranking"]] == [("hub", 4), ("task", 3), ("journal", 2)]
    assert all("by_origin" not in r for r in plain["ranking"])
    assert "error" in asyncio.run(app.api_ranking(_req(origin="robots")))
    assert "error" in asyncio.run(app.api_ranking(_req(origin="unclassified")))   # not a ranking filter


def test_unused_and_the_summary_counts_follow_the_origin():
    app = _mixed()

    def unused(**q):
        return [r["app_id"] for r in asyncio.run(app.api_unused(_req(**q)))]

    assert unused() == ["kb"]
    assert sorted(unused(origin="human")) == ["kb", "task"]     # task was only ever opened by automation
    assert sorted(unused(origin="automated")) == ["journal", "kb"]
    rows = {r["app_id"]: r for r in asyncio.run(app.api_unused(_req(origin="human")))}
    assert rows["task"]["last_seen"] is None                     # never seen by a person; the automated day is not it
    assert "error" in asyncio.run(app.api_unused(_req(origin="robots")))
    for bad in ("x", "²", "0"):
        assert "error" in asyncio.run(app.api_unused(_req(days=bad))), bad
        assert "error" in asyncio.run(app.api_time_of_day(_req(days=bad))), bad

    s = app._summary_data(30)
    assert (s["origin"], s["active_apps_7d"], s["unused_apps_30d"]) == ("all", 3, 1)
    s = app._summary_data(30, "human")
    assert (s["origin"], s["active_apps_7d"], s["unused_apps_30d"]) == ("human", 2, 2)
    assert s["origin_tracking"] == {"views": today_utc(), "hours": today_utc()}
    assert _app()._summary_data(30, "human")["origin_tracking"] == {"views": None, "hours": None}
    assert s["views_7d"] == 9                                     # the raw view counts never follow the filter
    assert asyncio.run(app.api_summary(_req(origin="human")))["active_apps_7d"] == 2   # all would say 3
    assert "error" in asyncio.run(app.api_summary(_req(origin="robots")))


def test_time_of_day_by_origin_counts_that_origins_views_only():
    app = _mixed()

    def tod(**q):
        out = asyncio.run(app.api_time_of_day(_req(**q)))
        assert len(out) == 24
        return {h: n for h, n in out.items() if n}

    app.view_origin_hours.bump({"origin": "human", "hour": "03"}, at=datetime(2020, 1, 1))   # outside any window asked
    assert tod() == {"10": 8, "14": 2}              # all: 9 views + 1 event, as before
    assert tod(origin="human") == {"10": 1, "14": 2}
    assert tod(origin="automated") == {"10": 5}
    assert tod(origin="human", days="1") == {"10": 1, "14": 2}
    assert "error" in asyncio.run(app.api_time_of_day(_req(origin="robots")))


def test_streaks_by_origin_read_only_that_origins_weeks():
    app = _mixed()

    def streaks(**q):
        return {r["app"]: r["longest_weeks"] for r in asyncio.run(app.api_streaks(_req(**q)))}

    assert streaks() == {"hub": 1, "task": 1, "journal": 1}
    assert streaks(origin="human") == {"hub": 1, "journal": 1}
    assert streaks(origin="automated") == {"hub": 1, "task": 1}
    assert "error" in asyncio.run(app.api_streaks(_req(origin="robots")))


# ── 3. the walkers' storage state ─────────────────────────────────────

def _browser():
    if str(ROOT / "scripts") not in sys.path:
        sys.path.insert(0, str(ROOT / "scripts"))
    import _eos_browser
    return _eos_browser


def test_every_walker_is_marked_with_or_without_a_token():
    b = _browser()
    bare = {c["name"]: c["value"] for c in b.eos_storage_state(None, tool="check_readability")["cookies"]}
    assert bare == {"eos_auto": "check_readability"}
    authed = {c["name"]: c["value"] for c in b.eos_storage_state("tok", tool="ui_walk_audit")["cookies"]}
    assert authed == {"eos_auto": "ui_walk_audit", "eos_session": "tok"}
    assert classify(bare, CHROME)["automated"] is True     # the marker the server reads
    named = {c["name"]: c["value"] for c in b.eos_storage_state(None)["cookies"]}
    assert named["eos_auto"]                                 # defaults to the running script's name
