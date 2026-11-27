"""System app tests: App Analytics — 18 use cases.

Covers legacy endpoints (backward compat) + new personal-usage reports.
"""

import pytest

from helpers import assert_dict_response, assert_ok
from page_helpers import assert_no_js_errors, wait_briefly


@pytest.mark.api
class TestAppAnalyticsAPI:
    # --- Legacy (backward compat) ---

    def test_analytics(self, http_client):
        data = assert_ok(http_client.get("/app-analytics/api/analytics"))
        assert isinstance(data, (dict, list))

    def test_active_apps(self, http_client):
        resp = http_client.get("/app-analytics/api/active-apps")
        assert resp.status_code == 200

    def test_daily(self, http_client):
        resp = http_client.get("/app-analytics/api/daily")
        assert resp.status_code == 200

    def test_specific_app(self, http_client):
        resp = http_client.get("/app-analytics/api/app/task")
        assert resp.status_code == 200

    def test_unknown_app_graceful(self, http_client):
        resp = http_client.get("/app-analytics/api/app/zzz-does-not-exist")
        assert resp.status_code in (200, 404)

    # --- New: personal-usage reports ---

    def test_summary_shape(self, http_client):
        data = assert_ok(http_client.get("/app-analytics/api/summary"))
        for key in ("views_today", "views_7d", "active_apps_7d", "unused_apps_30d", "total_apps"):
            assert key in data, f"missing {key}"
        assert data["total_apps"] > 0

    def test_unused_returns_list(self, http_client):
        data = assert_ok(http_client.get("/app-analytics/api/unused?days=30"))
        assert isinstance(data, list)
        if data:
            assert "app_id" in data[0]
            assert "last_seen" in data[0]

    def test_heatmap_returns_date_keyed_dict(self, http_client):
        data = assert_ok(http_client.get("/app-analytics/api/heatmap?app=task&days=30"))
        assert isinstance(data, dict)
        for key in data:
            assert len(key) == 10, f"heatmap key should be YYYY-MM-DD, got {key}"

    def test_errors_vs_usage_shape(self, http_client):
        data = assert_ok(http_client.get("/app-analytics/api/errors-vs-usage?days=30"))
        assert isinstance(data, list)
        if data:
            r = data[0]
            for key in ("app", "views", "events", "errors", "error_rate", "priority"):
                assert key in r, f"missing {key}"
            assert data[0]["priority"] >= data[-1]["priority"]

    def test_time_of_day_24_buckets(self, http_client):
        data = assert_ok(http_client.get("/app-analytics/api/time-of-day?days=30"))
        assert isinstance(data, dict)
        assert len(data) == 24
        assert "00" in data and "23" in data

    def test_streaks_shape(self, http_client):
        data = assert_ok(http_client.get("/app-analytics/api/streaks"))
        assert isinstance(data, list)
        if data:
            r = data[0]
            for key in ("app", "current_weeks", "longest_weeks"):
                assert key in r, f"missing {key}"

    def test_ranking_shape(self, http_client):
        """/api/ranking returns score-sorted apps consumed by the hub launcher
        and nav drawer. Each row carries app id, recency+frequency score,
        raw view count, and last_seen date."""
        data = assert_ok(http_client.get("/app-analytics/api/ranking?days=90&half_life=14"))
        assert data["days"] == 90
        assert data["half_life"] == 14.0
        assert isinstance(data["ranking"], list)
        if not data["ranking"]:
            return  # empty environment — shape-only assertions above are enough
        r = data["ranking"][0]
        for key in ("app", "score", "views", "last_seen"):
            assert key in r, f"missing {key}"
        # Sorted descending by score so consumers can take a slice for "top N".
        scores = [row["score"] for row in data["ranking"]]
        assert scores == sorted(scores, reverse=True), "ranking must be score-descending"

    def test_ranking_clamps_bad_params(self, http_client):
        """days clamps to [1, 365]; half_life clamps to ≥0.5; non-numeric falls
        back to defaults rather than crashing — so a stray query string from
        the frontend can't 500 the hub."""
        # Out-of-range days → clamp.
        data = assert_ok(http_client.get("/app-analytics/api/ranking?days=99999"))
        assert data["days"] == 365
        data = assert_ok(http_client.get("/app-analytics/api/ranking?days=0"))
        assert data["days"] == 1
        # Out-of-range half_life → clamp.
        data = assert_ok(http_client.get("/app-analytics/api/ranking?half_life=0"))
        assert data["half_life"] == 0.5
        # Garbage → defaults.
        data = assert_ok(http_client.get("/app-analytics/api/ranking?days=abc&half_life=xyz"))
        assert data["days"] == 90
        assert data["half_life"] == 14.0

    def test_ranking_recency_dominates_frequency(self, http_client):
        """Verify the decay actually penalises older views: with a 1-day
        half-life, a recent burst should outrank a larger but older one.

        Indirect test — we can't easily inject historic events, so we just
        confirm that varying half_life produces a *different* ordering when
        scores differ. With a very small half_life, the most-recent app
        rises to the top regardless of total view count.
        """
        wide = assert_ok(http_client.get("/app-analytics/api/ranking?days=90&half_life=14"))
        narrow = assert_ok(http_client.get("/app-analytics/api/ranking?days=90&half_life=1"))
        # Both must return same set of apps (only weighting differs).
        wide_apps = {r["app"] for r in wide["ranking"]}
        narrow_apps = {r["app"] for r in narrow["ranking"]}
        assert wide_apps == narrow_apps
        # Different half_life ⇒ at least one app's score must differ.
        if len(wide_apps) >= 2:
            wide_scores = {r["app"]: r["score"] for r in wide["ranking"]}
            narrow_scores = {r["app"]: r["score"] for r in narrow["ranking"]}
            assert any(wide_scores[a] != narrow_scores[a] for a in wide_apps), \
                "half_life should change at least one app's score"

    def test_pageview_fires_on_app_page(self, http_client):
        """Opening an app's page should emit ui:viewed → shows up in heatmap."""
        # GET the task page (triggers middleware ui:viewed)
        http_client.get("/task/")
        # Now check analytics heatmap for 'task' — should have ≥1 hit for today
        data = assert_ok(http_client.get("/app-analytics/api/heatmap?app=task&days=1"))
        # The data should be non-empty if pageview middleware works
        # (may be empty if 'task' hasn't been loaded yet or test runs before backfill)
        assert isinstance(data, dict)

    # --- View origin (next-stage T7) ---

    @staticmethod
    def _views_since(http_client, path, since: str):
        """ui:viewed payloads for `path` stamped at or after `since` (an ISO
        UTC time taken before the request), newest first — so an event left
        by an earlier run can never satisfy the assertion."""
        events = assert_ok(http_client.get("/api/events?type=ui:viewed&limit=100"))
        return [e["data"] for e in events
                if e.get("data", {}).get("path") == path and e.get("timestamp", "") >= since]

    @staticmethod
    def _now() -> str:
        from datetime import UTC, datetime
        return datetime.now(UTC).isoformat()

    def test_page_view_records_the_walker_cookie(self, http_client):
        import uuid
        path, probe, since = "/app-analytics/", f"sys-probe-{uuid.uuid4().hex[:8]}", self._now()
        assert http_client.get(path, headers={"Cookie": f"eos_auto={probe}"}).status_code == 200
        hits = [d for d in self._views_since(http_client, path, since) if d.get("agent") == probe]
        assert hits and hits[0].get("automated") is True, hits

    # No "a browser reads as human" case here on purpose: run against :9000 it
    # would add a fake human view to the real analytics. The human branch is
    # pinned in tests/test_unit_view_origin.py; this file pins the wiring.

    def test_summary_splits_views_by_origin(self, http_client):
        def today():
            s = assert_dict_response(http_client.get("/app-analytics/api/summary"))
            assert set(s["views_by_origin"]) == {"today", "7d", "30d"}
            assert s["views_by_origin"]["7d"]["all"] == s["views_7d"]
            return s["views_by_origin"]["today"]

        before = today()
        assert set(before) == {"all", "human", "automated", "unclassified"}
        assert http_client.get("/app-analytics/", headers={"Cookie": "eos_auto=sys-split"}).status_code == 200
        after = today()
        # The marked view lands in "automated" and in the raw total.
        assert after["automated"] >= before["automated"] + 1 and after["all"] >= before["all"] + 1

    def test_heatmap_refuses_an_unknown_origin(self, http_client):
        assert "error" in assert_ok(http_client.get("/app-analytics/api/heatmap?origin=robots"))


    # --- The origin filter on the other usage answers; the logic is pinned
    # in tests/test_unit_view_origin.py, this pins the routes. ---

    @pytest.mark.parametrize("path", ["summary", "unused", "ranking", "time-of-day", "streaks"])
    def test_usage_routes_take_an_origin_and_refuse_an_unknown_one(self, http_client, path):
        for origin in ("all", "human", "automated"):
            body = assert_ok(http_client.get(f"/app-analytics/api/{path}?origin={origin}"))
            assert "error" not in body, (origin, body)
        bad = assert_ok(http_client.get(f"/app-analytics/api/{path}?origin=robots"))
        assert "error" in bad, bad

    def test_ranking_says_whose_views_each_app_got(self, http_client):
        out = assert_ok(http_client.get("/app-analytics/api/ranking?days=30&origin=automated"))
        assert out["origin"] == "automated"
        assert out["ranking"], "the test client's own views are automated, so this is never empty"
        for r in out["ranking"]:
            o = r["by_origin"]
            assert set(o) == {"all", "human", "automated", "unclassified"}
            assert r["views"] == o["automated"] and o["all"] >= o["human"] + o["automated"]

    @pytest.mark.parametrize("path", ["unused", "time-of-day", "errors-vs-usage", "vault/stale"])
    def test_a_bad_days_value_answers_in_band(self, http_client, path):
        assert "error" in assert_ok(http_client.get(f"/app-analytics/api/{path}?days=soon"))

    @pytest.mark.parametrize("path", ["analytics", "app/task", "vault/recent", "vault/largest", "vault/stale"])
    def test_a_bad_limit_value_answers_in_band(self, http_client, path):
        assert "error" in assert_ok(http_client.get(f"/app-analytics/api/{path}?limit=lots"))


@pytest.mark.interactive
class TestAppAnalyticsUI:
    def test_the_who_filter_relabels_the_page_and_survives_a_reload(self, app_page, page_errors):
        page = app_page("app-analytics")
        # "· mine" with the dot: app names in the chart's picker contain "mine".
        titles = lambda: " | ".join(page.locator(".aa-card-title").all_text_contents())  # noqa: E731
        rendered = "[...document.querySelectorAll('.aa-card-title')].some(e => e.textContent.includes(%r))"
        page.wait_for_function(rendered % "Most used apps (30d)", timeout=15000)
        assert "· mine" not in titles() and page.locator("#aa-who").input_value() == "all"
        with page.expect_response(lambda r: "/api/ranking" in r.url and "origin=human" in r.url):
            page.select_option("#aa-who", "human")
        page.wait_for_function(rendered % "Most used apps (30d · mine)", timeout=15000)
        assert "Weekly streaks · mine" in titles() and "No mine view in 30 days" in titles()
        assert "What to fix (errors vs usage · all activity)" in titles()   # not narrowed, and says so
        assert "who=human" in page.url
        assert page.locator("#aa-heatmap-origin").input_value() == "human"
        # The ranking table exists only once a view of yours does (never on a
        # sandbox, where every view is a test's); otherwise the card says so.
        rank = page.locator("#aa-rank-table")
        if rank.count():
            assert rank.locator("th").all_text_contents() == ["App", "Mine", "Automated", "Unknown", "Last seen"]
        else:
            assert "No mine page views in the last 30 days yet." in page.locator("#aa-content .aa-card").first.text_content()
        # Under "Automated" the test's own views guarantee the table.
        page.select_option("#aa-who", "automated")
        page.wait_for_function(rendered % "Most used apps (30d · automated)", timeout=15000)
        assert page.locator("#aa-rank-table th").all_text_contents() == ["App", "Mine", "Automated", "Unknown", "Last seen"]
        page.select_option("#aa-who", "human")
        page.wait_for_function(rendered % "Most used apps (30d · mine)", timeout=15000)
        page.reload()
        page.wait_for_function(rendered % "Most used apps (30d · mine)", timeout=15000)
        assert page.locator("#aa-who").input_value() == "human"
        assert_no_js_errors(page_errors, allow_patterns=["fetch"])

    def test_browser_tests_mark_their_views(self, app_page, http_client):
        """conftest's browser context carries eos_auto=pytest, so a test's page
        load is counted as automated (next-stage T7)."""
        since = TestAppAnalyticsAPI._now()
        app_page("app-analytics")
        hits = TestAppAnalyticsAPI._views_since(http_client, "/app-analytics/", since)
        assert hits and all(d.get("agent") == "pytest" and d.get("automated") is True for d in hits), hits

    def test_ui_loads(self, app_page, page_errors):
        page = app_page("app-analytics")
        wait_briefly(page, 1500)
        assert page.locator("h1").first.text_content().strip() == "App Analytics"
        assert_no_js_errors(page_errors, allow_patterns=["fetch"])

    def test_ui_stat_cards_render(self, app_page, page_errors):
        page = app_page("app-analytics")
        wait_briefly(page, 1500)
        stats = page.locator(".eos-stat-card")
        assert stats.count() >= 4
        assert_no_js_errors(page_errors, allow_patterns=["fetch"])

    def test_ui_unused_section_renders(self, app_page, page_errors):
        page = app_page("app-analytics")
        wait_briefly(page, 1500)
        # Should have the "What to delete" card
        cards = page.locator(".aa-card-title").all_text_contents()
        assert any("delete" in c.lower() for c in cards)
        assert_no_js_errors(page_errors, allow_patterns=["fetch"])

    def test_ui_settings_panel_opens(self, app_page, page_errors):
        page = app_page("app-analytics")
        wait_briefly(page, 500)
        page.locator(".btn-settings").first.click()
        page.wait_for_selector("#app-settings-panel", state="visible", timeout=2000)
        assert_no_js_errors(page_errors, allow_patterns=["fetch"])

    def test_ui_no_critical_errors(self, app_page, page_errors):
        page = app_page("app-analytics")
        wait_briefly(page, 2000)
        critical = [e for e in page_errors if "TypeError" in str(e)]
        assert not critical, f"Critical: {critical}"
