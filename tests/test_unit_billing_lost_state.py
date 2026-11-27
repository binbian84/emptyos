"""Billing fails closed for paid cloud calls when its saved settings were lost.

`BaseApp.load_state` keeps a file it cannot read as `billing.json.corrupt-<ms>`
and hands back defaults. For billing those defaults include "no daily spend
cap", so a lost file would silently lift the user's cap. The spend guard
instead refuses providers billed per call until the cap is set again on
/billing; subscription and free providers keep working.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest


@pytest.fixture(scope="module")
def billing_mod():
    from helpers import load_app_module

    return load_app_module("billing", "app", preload=("usage_ingest",))


class _Syslog:
    def __init__(self):
        self.lines = []

    def log(self, level, source, message, data=None, job_id=""):
        self.lines.append((level, message))


class _Req:
    def __init__(self, body):
        self._body = body

    async def json(self):
        return self._body


class _Cap:
    def __init__(self, providers):
        self._p = providers

    def all_providers(self):
        return self._p


PAID = SimpleNamespace(name="openrouter", is_cloud=True)                 # metered by default
SUBSCRIPTION = SimpleNamespace(name="claude-cli", is_cloud=True, metered=False)


@pytest.fixture
def app(billing_mod, tmp_path):
    a = object.__new__(billing_mod.BillingApp)
    caps = {"think": _Cap([PAID, SUBSCRIPTION])}
    a.kernel = SimpleNamespace(config=SimpleNamespace(data_dir=tmp_path), syslog=_Syslog(),
                               capabilities=SimpleNamespace(get=caps.get))
    a.manifest = SimpleNamespace(id="billing")
    a.state_path = tmp_path / "state" / "billing.json"
    a.state_path.parent.mkdir(parents=True)
    a.spent = 0.0
    a._today_total_cost = lambda: a.spent
    a._get_day = lambda d: {"cost": a.spent, "image_cost": 0}
    a._counterfactual_saved = lambda by: 0
    a.nudges = []

    async def _nudge(**kw):
        a.nudges.append(kw)
    a.proactive_notify_or_raw = _nudge
    return a


def _guard(app, provider="openrouter"):
    return asyncio.run(app._spend_guard(provider, "think"))


def _confirm(app, limit):
    return asyncio.run(app.api_set_hard_limit(_Req({"daily_hard_limit": limit})))


def _errors(app):
    return [m for lvl, m in app.kernel.syslog.lines if lvl == "error" and "blocked" in m]


def test_a_healthy_file_with_a_cap_behaves_as_before(app):
    app.state_path.write_text(json.dumps({"daily_hard_limit": 1.0}), encoding="utf-8")
    assert _guard(app) is None
    app.spent = 1.5
    assert "cap reached" in _guard(app)


def test_no_file_at_all_means_no_cap_not_lost(app):
    assert _guard(app) is None


def test_a_lost_file_blocks_paid_calls_only(app):
    app.state_path.write_bytes(b"")              # the 2026-09-18 truncation
    reason = _guard(app)
    assert reason and "settings were lost" in reason and "/billing" in reason
    assert _guard(app, "claude-cli") is None     # subscription: not bounded by the cap
    assert "settings were lost" in _guard(app, "some-new-provider")   # unknown counts as paid
    assert "settings were lost" in _guard(app)   # still blocked after the file moved aside
    assert asyncio.run(app.api_get_hard_limit(None))["cap_unconfirmed"] is True


def test_the_block_is_reported_once_per_loss(app):
    app.state_path.write_bytes(b"")
    for _ in range(3):
        _guard(app)
    assert len(_errors(app)) == 1
    (nudge,) = app.nudges
    assert nudge["kind"] == "budget" and nudge["dedup_key"].startswith("billing-lost-cap:")


def test_today_summary_says_why_cloud_is_blocked(app):
    app.state_path.write_bytes(b"")
    s = asyncio.run(app.today_summary())
    assert s["cloud_blocked"] is True and "settings were lost" in s["cloud_blocked_reason"]
    _confirm(app, 0)
    s = asyncio.run(app.today_summary())
    assert s["cloud_blocked"] is False and s["cloud_blocked_reason"] == ""


def test_setting_the_cap_again_unblocks(app):
    app.state_path.write_bytes(b"{broken")
    assert "settings were lost" in _guard(app)
    out = _confirm(app, 2.0)
    assert out["ok"] and out["daily_hard_limit"] == 2.0
    assert _guard(app) is None
    assert asyncio.run(app.api_get_hard_limit(None))["cap_unconfirmed"] is False


def test_confirming_no_cap_also_unblocks(app):
    app.state_path.write_bytes(b"")
    _guard(app)
    _confirm(app, 0)
    assert _guard(app) is None


def test_saving_the_budget_does_not_confirm_the_cap(app):
    app.state_path.write_bytes(b"")
    _guard(app)
    asyncio.run(app.api_set_budget(_Req({"daily_budget": 5})))
    assert "settings were lost" in _guard(app)


def test_a_later_loss_blocks_again_whatever_the_clock_says(app, monkeypatch):
    import time as _time
    app.state_path.write_bytes(b"")
    _guard(app)
    _confirm(app, 2.0)
    # The next loss is found with the clock stepped BACK an hour.
    earlier = _time.time_ns() - 3_600_000_000_000
    monkeypatch.setattr(_time, "time_ns", lambda: earlier)
    app.state_path.write_bytes(b"")
    assert _guard(app) is not None


def test_confirming_works_even_if_the_loss_was_stamped_in_the_future(app, monkeypatch):
    import time as _time
    future = _time.time_ns() + 36_000_000_000_000   # clock 10 h ahead when found
    monkeypatch.setattr(_time, "time_ns", lambda: future)
    app.state_path.write_bytes(b"")
    _guard(app)
    monkeypatch.undo()
    _confirm(app, 1.0)
    assert _guard(app) is None


def test_valid_but_unusable_state_counts_as_unknown(app):
    app.state_path.write_bytes(b"[]")
    assert "settings were lost" in _guard(app)


def test_load_state_raising_counts_as_unknown_not_as_no_cap(app):
    def _raise(default=None):
        raise OSError(28, "No space left on device")
    app.load_state = _raise
    assert "settings were lost" in _guard(app)


def test_an_old_kept_copy_beside_a_healthy_file_blocks_until_confirmed(app):
    (app.state_path.parent / "billing.json.corrupt-1700000000000").write_bytes(b"")
    app.state_path.write_text(json.dumps({"daily_hard_limit": 1.0}), encoding="utf-8")
    assert "settings were lost" in _guard(app)
    _confirm(app, 1.0)
    assert _guard(app) is None
