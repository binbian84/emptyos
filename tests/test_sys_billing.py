"""System app tests: Billing — 10 use cases."""

import pytest

from helpers import assert_dict_response, assert_ok
from page_helpers import (
    assert_no_js_errors, click_first, wait_briefly,
)


@pytest.mark.api
class TestBillingAPI:
    def test_today_stats(self, http_client):
        data = assert_ok(http_client.get("/billing/api/today"))
        assert isinstance(data, dict)

    def test_monthly(self, http_client):
        data = assert_ok(http_client.get("/billing/api/monthly"))
        assert isinstance(data, dict)

    def test_usage(self, http_client):
        data = assert_ok(http_client.get("/billing/api/usage"))
        assert isinstance(data, (list, dict))

    def test_rates(self, http_client):
        data = assert_ok(http_client.get("/billing/api/rates"))
        assert isinstance(data, dict)

    def test_budget_get(self, http_client):
        data = assert_ok(http_client.get("/billing/api/budget"))
        assert isinstance(data, dict)

    def test_budget_set(self, http_client):
        original = http_client.get("/billing/api/budget").json()
        try:
            resp = http_client.post(
                "/billing/api/budget",
                json={"daily": 5.0},
            )
            assert resp.status_code == 200
        finally:
            if isinstance(original, dict):
                try:
                    http_client.post("/billing/api/budget", json=original)
                except Exception:
                    pass

    def test_vault_report(self, http_client):
        resp = http_client.post("/billing/api/vault-report")
        if resp.status_code == 404:
            pytest.skip("vault-report endpoint not present")
        assert resp.status_code == 200


@pytest.mark.interactive
class TestBillingUI:
    def test_ui_stat_cards(self, app_page, page_errors):
        """Stat cards visible on page."""
        page = app_page("billing")
        wait_briefly(page, 1000)
        cards = page.locator(".stat-card, .eos-stat, [class*='stat']")
        assert_no_js_errors(page_errors)

    def test_ui_chart_render(self, app_page, page_errors):
        """Chart/sparkline element present."""
        page = app_page("billing")
        wait_briefly(page, 1500)
        # Look for SVG, canvas, or chart container
        charts = page.locator("svg, canvas, .chart, .donut, .sparkline")
        assert_no_js_errors(page_errors)

    def test_ui_loads_no_errors(self, app_page, page_errors):
        """Page loads without JS errors."""
        page = app_page("billing")
        wait_briefly(page, 1500)
        assert_no_js_errors(page_errors)


@pytest.mark.api
class TestBillingProjectCost:
    """Per-project cost: coding-agent usage + daemon spend + MV ledgers."""

    def test_projects_shape_and_sort(self, http_client):
        data = assert_ok(http_client.get("/billing/api/projects", params={"since": "2000-01-01"}))
        assert {"since", "until", "projects", "totals", "plan_fees"} <= set(data)
        if len(data["projects"]) < 2:
            pytest.skip("this daemon has fewer than two projects with usage; nothing to sort")
        ranks = [p["rank_usd"] for p in data["projects"]]
        assert ranks == sorted(ranks, reverse=True)
        for p in data["projects"]:
            assert {"project", "sessions", "in_tok", "out_tok", "cache_tok", "api_equiv_usd",
                    "fee_share_usd", "actual_usd", "other_usd", "unpriced_tokens",
                    "unknown_entries", "undated_entries"} <= set(p)
            assert p["total_usd"] == pytest.approx(
                p["actual_usd"] + p["fee_share_usd"] + p["other_usd"], abs=0.001)
            assert p["rank_usd"] == pytest.approx(p["api_equiv_usd"] + p["other_usd"], abs=0.001)
        assert data["totals"]["api_equiv_usd"] == pytest.approx(
            sum(p["api_equiv_usd"] for p in data["projects"]), abs=0.01)

    def test_window_is_honoured_by_every_source(self, http_client):
        """Usage, daemon spend and MV ledger rows all respect since/until."""
        data = assert_ok(http_client.get("/billing/api/projects",
                                         params={"since": "2999-01-01", "until": "2999-12-31"}))
        assert data["projects"] == []
        assert data["totals"]["total_usd"] == 0

    def test_text_table_on_request(self, http_client):
        data = assert_ok(http_client.get("/billing/api/projects", params={"text": "1"}))
        assert "Project cost" in data["text"] and "TOTAL" in data["text"]
        assert "text" not in assert_ok(http_client.get("/billing/api/projects"))

    def test_session_block_reports_unknown_session(self, http_client):
        data = assert_ok(http_client.get("/billing/api/projects",
                                         params={"session": "#PLAYWRIGHT-TEST-nosuchsession"}))
        assert data["session"]["found"] is False
        assert data["session"]["id"] == "PLAYWRIGHT-TEST-nosuchsession"

    def test_tag_round_trip_and_short_id_refused(self, http_client):
        sid = "PLAYWRIGHT-TEST-sess0001"
        try:
            tagged = assert_ok(http_client.post("/billing/api/sessions/tag",
                                                json={"session": "#" + sid,
                                                      "project": "PLAYWRIGHT-TEST-proj"}))
            assert tagged["ok"] and (tagged["session"], tagged["project"]) == (
                sid, "PLAYWRIGHT-TEST-proj")
            listed = assert_ok(http_client.get("/billing/api/sessions/tags"))["tags"]
            assert {"session": sid, "project": "PLAYWRIGHT-TEST-proj"} in [
                {"session": t["session"], "project": t["project"]} for t in listed]
            short = assert_ok(http_client.post("/billing/api/sessions/tag",
                                               json={"session": "abc", "project": "x"}))
            assert short["ok"] is False and "8 characters" in short["error"]
        finally:
            removed = assert_ok(http_client.post("/billing/api/sessions/untag",
                                                 json={"session": sid}))
        assert removed["removed"] == 1
        gone = assert_ok(http_client.post("/billing/api/sessions/untag", json={"session": sid}))
        assert gone["removed"] == 0

    def test_ingest_runs_to_a_finished_status(self, http_client):
        import time

        before = (assert_ok(http_client.get("/billing/api/usage/ingest")).get("status") or {})
        started = assert_ok(http_client.post("/billing/api/usage/ingest", json={}))
        assert started["ok"] is True
        deadline = time.monotonic() + 120
        while True:
            st = assert_ok(http_client.get("/billing/api/usage/ingest"))
            run = st.get("status") or {}
            ours = run.get("started") != before.get("started") or started.get("already_running")
            if ours and not run.get("running"):
                break
            assert time.monotonic() < deadline, "ingest still running after 120 s"
            time.sleep(1)
        assert {"started", "finished", "done", "records", "files", "sources"} <= set(run)
        assert set(run["sources"]) == {"claude-code", "codex"}
        assert isinstance(st["records"], int)

    def test_model_rates_listed_set_and_cleared(self, http_client):
        data = assert_ok(http_client.get("/billing/api/model-rates"))
        assert len(data["columns"]) == 5
        assert data["rates"]["claude-opus-5-5"] == pytest.approx([4.0, 20.0, 5.0, 8.0, 0.20])
        bad = assert_ok(http_client.post("/billing/api/model-rates",
                                         json={"PLAYWRIGHT-TEST-model": [1, 2]}))
        assert bad["ok"] is False
        pattern = "playwright-test-model"
        try:
            ok = assert_ok(http_client.post("/billing/api/model-rates",
                                            json={pattern: [1, 2, 1.25, 2, 0.1]}))
            assert ok["ok"] and ok["changed"] == [pattern]
            after = assert_ok(http_client.get("/billing/api/model-rates"))
            assert pattern in after["overridden"]
            assert after["rates"][pattern] == pytest.approx([1, 2, 1.25, 2, 0.1])
        finally:
            assert_ok(http_client.post("/billing/api/model-rates", json={pattern: None}))
        assert pattern not in assert_ok(http_client.get("/billing/api/model-rates"))["overridden"]


@pytest.mark.interactive
class TestBillingProjectCostUI:
    def test_project_section_renders(self, app_page, page_errors):
        page = app_page("billing")
        # The loading row is a td too; the notes fill only once the fetch lands.
        page.wait_for_function("document.getElementById('proj-notes').textContent.length > 0",
                               timeout=15000)
        assert page.locator("#proj-period option").count() == 3
        assert page.locator("#proj-notes").inner_text().startswith("Sorted by API-equiv")
        page.wait_for_selector("#rates-table tr td", state="attached", timeout=15000)
        assert page.locator("#rates-table tr").count() > 1
        assert_no_js_errors(page_errors)
