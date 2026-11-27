"""app-analytics: a `?days=` / `?limit=` that is not a whole number in range is
answered in-band, before anything is read.

Six routes did `int(request.query_params.get(...))`, so `?days=soon` or
`?limit=²` was an unhandled 500 (found 2026-11-12 while adding the origin
filter). Daemon-free: each handler is called with a fake request, and the
fakes record what the handler went on to read.
"""
from __future__ import annotations

import asyncio
import sqlite3
from types import SimpleNamespace

import pytest
from helpers import load_app_module

from emptyos.sdk.time_series import TimeSeriesCounter

DAYS = "days must be a whole number from 1 to 3650"
LIMIT = "limit must be a whole number from 1 to 5000"


class _Vault:
    def __init__(self, calls):
        self.calls = calls

    async def recent(self, limit):
        self.calls.append(("recent", limit))
        return []

    async def largest(self, limit):
        self.calls.append(("largest", limit))
        return []

    async def stale(self, days, limit):
        self.calls.append(("stale", days, limit))
        return []


def _app():
    # Loaded here, not at module scope: an import error then fails a test
    # instead of aborting collection for the whole suite.
    cls = load_app_module("app-analytics", "app", preload=("vault_mixin",)).AppAnalyticsApp
    app = object.__new__(cls)
    app.calls = []

    # The real signature (event_bus.history): limit is the SECOND parameter,
    # so a positional limit would land in event_type.
    async def history(event_type=None, limit=50):
        assert event_type is None, event_type
        app.calls.append(("history", limit))
        return []

    app.kernel = SimpleNamespace(events=SimpleNamespace(history=history),
                                 apps=SimpleNamespace(manifests={}))
    app.vault_analytics = _Vault(app.calls)
    # errors-vs-usage reads these two; record that it got that far.
    app._all_app_ids = lambda: app.calls.append(("apps",)) or []
    app._errors_by_app = lambda days: app.calls.append(("errors", days)) or {}
    app.usage = TimeSeriesCounter(sqlite3.connect(":memory:"), "usage",
                                  dims=["app", "kind", "hour"], granularity="day")
    return app


def _call(app, handler, path_params=None, **q):
    req = SimpleNamespace(query_params=q, path_params=path_params or {})
    return asyncio.run(getattr(app, handler)(req))


BAD = ["soon", "²", "٣", "0", "-1", "1.5", "9" * 4301]

ROUTES = [  # handler, parameter, the error it answers, path params
    ("api_errors_vs_usage", "days", DAYS, None),
    ("api_vault_stale", "days", DAYS, None),
    ("api_vault_stale", "limit", LIMIT, None),
    ("api_vault_recent", "limit", LIMIT, None),
    ("api_vault_largest", "limit", LIMIT, None),
    ("api_analytics", "limit", LIMIT, None),
    ("api_app_detail", "limit", LIMIT, {"app_id": "task"}),
]


@pytest.mark.parametrize("handler,param,error,path_params", ROUTES)
@pytest.mark.parametrize("bad", BAD)
def test_a_bad_number_is_refused_before_anything_is_read(handler, param, error, path_params, bad):
    app = _app()
    assert _call(app, handler, path_params, **{param: bad}) == {"error": error}
    assert app.calls == []


def test_out_of_range_is_refused_at_each_top():
    app = _app()
    assert _call(app, "api_vault_stale", days="3651") == {"error": DAYS}
    assert _call(app, "api_vault_recent", limit="5001") == {"error": LIMIT}
    assert app.calls == []


def test_a_good_number_reaches_the_read_as_an_int_and_absent_takes_the_default():
    app = _app()
    _call(app, "api_vault_recent", limit=" 6 ")
    _call(app, "api_vault_recent")
    _call(app, "api_vault_largest", limit="5000")
    _call(app, "api_vault_largest")
    _call(app, "api_vault_stale", days="3650", limit="7")
    _call(app, "api_vault_stale")
    _call(app, "api_analytics", limit="9")
    _call(app, "api_analytics")
    _call(app, "api_app_detail", {"app_id": "task"}, limit="8")
    _call(app, "api_app_detail", {"app_id": "task"})
    assert app.calls == [
        ("recent", 6), ("recent", 20), ("largest", 5000), ("largest", 20),
        ("stale", 3650, 7), ("stale", 90, 30),
        ("history", 9), ("history", 500), ("history", 8), ("history", 200),
    ]
    app.calls.clear()
    out = _call(app, "api_errors_vs_usage", days="45")
    assert "error" not in out and ("errors", 45) in app.calls
    app.calls.clear()
    _call(app, "api_errors_vs_usage")
    assert ("errors", 30) in app.calls
