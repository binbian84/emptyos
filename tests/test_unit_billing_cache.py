"""Unit tests for the prefix-cache observability helpers.

`_cache_hit_pct` is a module-level kernel-free helper in the billing app;
`ensure_column` is its SDK sibling in `emptyos.sdk.utils` (shared with
assistant sessions). `.claude/rules/prompt-prefix-cache.md` — cache-hit rate
as the key observability signal. No daemon required.

Run: python -m pytest tests/test_unit_billing_cache.py -v
"""
from __future__ import annotations

import sqlite3

import pytest

from emptyos.sdk.utils import ensure_column


@pytest.fixture(scope="module")
def billing_mod():
    from helpers import load_app_module

    return load_app_module("billing", "app", preload=("usage_ingest",))


class TestCacheHitPct:
    def test_normal_share(self, billing_mod):
        assert billing_mod._cache_hit_pct(500, 1000) == 50.0
        assert billing_mod._cache_hit_pct(333, 1000) == 33.3

    def test_zero_prompt_tokens(self, billing_mod):
        assert billing_mod._cache_hit_pct(0, 0) == 0.0
        assert billing_mod._cache_hit_pct(100, 0) == 0.0

    def test_cached_clamped_to_prompt(self, billing_mod):
        # cached_tokens is a subset of prompt_tokens — never report >100%.
        assert billing_mod._cache_hit_pct(2000, 1000) == 100.0

    def test_malformed_inputs(self, billing_mod):
        assert billing_mod._cache_hit_pct(None, None) == 0.0
        assert billing_mod._cache_hit_pct("n/a", 1000) == 0.0
        assert billing_mod._cache_hit_pct(-50, 1000) == 0.0


class TestEnsureColumn:
    def test_adds_missing_column_once(self):
        db = sqlite3.connect(":memory:")
        db.execute("CREATE TABLE t (date TEXT PRIMARY KEY, calls INTEGER)")
        assert ensure_column(db, "t", "cached_tokens", "INTEGER NOT NULL DEFAULT 0")
        # Idempotent — second call is a no-op.
        assert not ensure_column(db, "t", "cached_tokens", "INTEGER NOT NULL DEFAULT 0")
        cols = {r[1] for r in db.execute("PRAGMA table_info(t)").fetchall()}
        assert "cached_tokens" in cols

    def test_default_applies_to_existing_rows(self):
        db = sqlite3.connect(":memory:")
        db.execute("CREATE TABLE t (date TEXT PRIMARY KEY, calls INTEGER)")
        db.execute("INSERT INTO t VALUES ('2026-07-03', 5)")
        ensure_column(db, "t", "cached_tokens", "INTEGER NOT NULL DEFAULT 0")
        row = db.execute("SELECT cached_tokens FROM t").fetchone()
        assert row[0] == 0
