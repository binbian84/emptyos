"""Unit tests for billing per-trace cost retention (`_record_trace_call`).

Module-level kernel-free helper in the billing app — the dark-flagged
per-call row keyed by the agent-turn trace id (`emptyos.sdk.trace`).
No daemon required; uses an in-memory sqlite db with the same schema.

Run: python -m pytest tests/test_unit_billing_trace.py -v
"""
from __future__ import annotations

import sqlite3

import pytest

_SCHEMA = """
CREATE TABLE trace_calls (
    ts TEXT NOT NULL,
    trace_id TEXT NOT NULL,
    app TEXT NOT NULL,
    provider TEXT NOT NULL,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    cost REAL NOT NULL DEFAULT 0.0,
    latency_ms INTEGER NOT NULL DEFAULT 0
);
"""


@pytest.fixture(scope="module")
def billing_mod():
    from helpers import load_app_module

    return load_app_module("billing", "app", preload=("usage_ingest",))


@pytest.fixture()
def db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    return conn


def _rows(db):
    return db.execute("SELECT * FROM trace_calls").fetchall()


_EVENT = {
    "trace_id": "trace-abc1234567",
    "app": "agent",
    "provider": "openai-mini",
    "latency_ms": 850,
}


class TestRecordTraceCall:
    def test_flag_off_writes_nothing(self, billing_mod, db):
        ok = billing_mod._record_trace_call(
            db, _EVENT, ts="2026-06-11T00:00:00", prompt_tokens=100,
            completion_tokens=20, cost=0.001, enabled=False,
        )
        assert ok is False
        assert _rows(db) == []

    def test_no_trace_id_writes_nothing(self, billing_mod, db):
        ok = billing_mod._record_trace_call(
            db, {"app": "journal", "provider": "ollama"}, ts="2026-06-11T00:00:00",
            prompt_tokens=100, completion_tokens=20, cost=0.0, enabled=True,
        )
        assert ok is False
        assert _rows(db) == []

    def test_writes_row_with_attribution(self, billing_mod, db):
        ok = billing_mod._record_trace_call(
            db, _EVENT, ts="2026-06-11T00:00:00", prompt_tokens=100,
            completion_tokens=20, cost=0.0015, enabled=True,
        )
        assert ok is True
        rows = _rows(db)
        assert len(rows) == 1
        r = rows[0]
        assert r["trace_id"] == "trace-abc1234567"
        assert r["app"] == "agent"
        assert r["provider"] == "openai-mini"
        assert r["prompt_tokens"] == 100
        assert r["completion_tokens"] == 20
        assert r["cost"] == pytest.approx(0.0015)
        assert r["latency_ms"] == 850

    def test_multiple_calls_accumulate_per_trace(self, billing_mod, db):
        for _ in range(3):
            billing_mod._record_trace_call(
                db, _EVENT, ts="2026-06-11T00:00:00", prompt_tokens=10,
                completion_tokens=5, cost=0.0001, enabled=True,
            )
        agg = db.execute(
            "SELECT COUNT(*) AS calls, SUM(cost) AS cost FROM trace_calls"
            " WHERE trace_id = ?",
            ("trace-abc1234567",),
        ).fetchone()
        assert agg["calls"] == 3
        assert agg["cost"] == pytest.approx(0.0003)

    def test_missing_fields_default_safely(self, billing_mod, db):
        ok = billing_mod._record_trace_call(
            db, {"trace_id": "trace-x"}, ts="2026-06-11T00:00:00",
            prompt_tokens=None, completion_tokens=None, cost=None, enabled=True,
        )
        assert ok is True
        r = _rows(db)[0]
        assert r["app"] == "unknown"
        assert r["provider"] == "unknown"
        assert r["prompt_tokens"] == 0
        assert r["cost"] == 0.0
        assert r["latency_ms"] == 0
