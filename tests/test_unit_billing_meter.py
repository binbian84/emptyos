"""Unit tests for the billing → autopilot budget-ledger bridge.

`_meter_spend` is a module-level kernel-free helper in the billing app
(spend attribution, `.claude/rules/autopilot-grants.md` § per-actor budget
caps). No daemon required.

Run: python -m pytest tests/test_unit_billing_meter.py -v
"""
from __future__ import annotations


import pytest

from emptyos.sdk.autopilot import budget_status


@pytest.fixture(scope="module")
def billing_mod():
    from helpers import load_app_module

    return load_app_module("billing", "app", preload=("usage_ingest",))


def _spent(tmp_path, actor):
    return budget_status(tmp_path, actor)["spent_usd"]


class TestMeterSpend:
    def test_disabled_records_nothing(self, billing_mod, tmp_path):
        assert billing_mod._meter_spend(tmp_path, "staff", 0.5, False) is False
        assert not (tmp_path / "autopilot" / "budgets.json").exists()

    def test_enabled_records_under_actor(self, billing_mod, tmp_path):
        assert billing_mod._meter_spend(tmp_path, "staff", 0.25, True) is True
        assert _spent(tmp_path, "staff") == pytest.approx(0.25)
        # Accumulates across calls.
        billing_mod._meter_spend(tmp_path, "staff", 0.05, True)
        assert _spent(tmp_path, "staff") == pytest.approx(0.30)

    def test_zero_or_negative_cost_is_noop(self, billing_mod, tmp_path):
        assert billing_mod._meter_spend(tmp_path, "staff", 0, True) is False
        assert billing_mod._meter_spend(tmp_path, "staff", -1, True) is False
        assert not (tmp_path / "autopilot" / "budgets.json").exists()

    def test_missing_actor_or_bad_cost_is_noop(self, billing_mod, tmp_path):
        assert billing_mod._meter_spend(tmp_path, "", 0.5, True) is False
        assert billing_mod._meter_spend(tmp_path, "staff", "n/a", True) is False
        assert not (tmp_path / "autopilot" / "budgets.json").exists()
