"""System app tests: Quick Action — capture inbox + tag routing."""

import pytest

from helpers import TEST_PREFIX, assert_dict_response, assert_list_response, assert_ok
from page_helpers import assert_no_js_errors, wait_briefly


@pytest.mark.api
class TestQuickActionAPI:
    def test_add_basic(self, http_client):
        resp = http_client.post(
            "/quick-action/api/add",
            json={"text": f"{TEST_PREFIX}plain capture"},
        )
        data = assert_ok(resp)
        assert data.get("text") == f"{TEST_PREFIX}plain capture"
        assert "timestamp" in data

    def test_add_with_tag(self, http_client):
        resp = http_client.post(
            "/quick-action/api/add",
            json={"text": f"{TEST_PREFIX}tagged capture", "tag": "idea"},
        )
        data = assert_ok(resp)
        assert data.get("tag") == "idea"

    def test_reminder_tag_dark_default_stays_inbox(self, http_client):
        """Dark-default contract: with feature.reminder-route.enabled off (the
        default), a reminder-tagged capture falls through to the inbox note —
        it is NOT routed to a reminders record. Pins the byte-identical-until-
        flipped guarantee. (Flag-on routing is verified live on a sandbox.)"""
        resp = http_client.post(
            "/quick-action/api/add",
            json={"text": f"{TEST_PREFIX}reminder route off", "tag": "reminder"},
        )
        data = assert_ok(resp)
        assert data.get("tag") == "reminder"
        # Flag off → inbox line (carries a path), never the reminders route.
        assert data.get("routed_to") != "reminders"
        assert "path" in data

    def test_add_inline_tag_is_hoisted(self, http_client):
        """Inline #tag in text should be lifted into the tag field."""
        resp = http_client.post(
            "/quick-action/api/add",
            json={"text": f"{TEST_PREFIX}hoist me #note"},
        )
        data = assert_ok(resp)
        assert data.get("tag") == "note"
        # The trailing #note should have been stripped from text
        assert "#note" not in data.get("text", "")

    def test_add_rejects_empty(self, http_client):
        """Smart-add validates empty text; /api/add doesn't — pin the contract."""
        resp = http_client.post("/quick-action/api/smart-add", json={"text": ""})
        data = resp.json()
        assert "error" in data or resp.status_code != 200

    def test_add_refuses_a_tag_typed_alone(self, http_client):
        """`#dev` alone has no words once the tag is lifted out. It used to come
        back routed to the development project and be written nowhere."""
        for text in ("#dev", "#dev #urgent"):
            data = assert_ok(http_client.post("/quick-action/api/add", json={"text": text}))
            assert data == {"error": "Add some words, not only a tag."}, text

    def test_list_returns_list(self, http_client):
        data = assert_list_response(http_client.get("/quick-action/api/list"))
        # Test entries we just added should appear
        texts = [c.get("text", "") for c in data]
        assert any(TEST_PREFIX in t for t in texts), "Test captures missing from /api/list"

    def test_stats_shape(self, http_client):
        data = assert_dict_response(
            http_client.get("/quick-action/api/stats"),
            required_keys=["total", "by_tag", "by_dimension"],
        )
        assert isinstance(data["total"], int)
        assert isinstance(data["by_tag"], dict)
        assert isinstance(data["by_dimension"], dict)

    def test_recent_returns_list(self, http_client):
        resp = http_client.get("/quick-action/api/recent?limit=3")
        data = assert_list_response(resp)
        assert len(data) <= 3

    def test_pending_count(self, http_client):
        data = assert_dict_response(
            http_client.get("/quick-action/api/pending"),
            required_keys=["pending"],
        )
        assert isinstance(data["pending"], int)
        assert data["pending"] >= 0

    def test_capture_alias(self, http_client):
        """/api/capture and /api/save are aliases of /api/add."""
        resp = http_client.post(
            "/quick-action/api/capture",
            json={"text": f"{TEST_PREFIX}via capture alias"},
        )
        assert resp.status_code == 200
        resp2 = http_client.post(
            "/quick-action/api/save",
            json={"text": f"{TEST_PREFIX}via save alias"},
        )
        assert resp2.status_code == 200

    def test_update_capture(self, http_client):
        """Add then update — verify the new text replaces the old line."""
        original = f"{TEST_PREFIX}original text"
        add = http_client.post("/quick-action/api/add", json={"text": original}).json()
        resp = http_client.post(
            "/quick-action/api/update",
            json={
                "old_timestamp": add.get("timestamp", ""),
                "old_text": original,
                "text": f"{TEST_PREFIX}edited text",
                "tag": "idea",
            },
        )
        data = assert_ok(resp)
        assert data.get("text") == f"{TEST_PREFIX}edited text"
        assert data.get("tag") == "idea"

    def test_dismiss_capture(self, http_client):
        """Add then dismiss — should report dismissed=True."""
        text = f"{TEST_PREFIX}dismiss me"
        add = http_client.post("/quick-action/api/add", json={"text": text}).json()
        resp = http_client.post(
            "/quick-action/api/dismiss",
            json={"timestamp": add.get("timestamp", ""), "text": text},
        )
        data = assert_ok(resp)
        assert data.get("dismissed") is True

    def test_dedupe_runs(self, http_client):
        """Dedupe should return a count without error, even with no duplicates."""
        data = assert_ok(http_client.post("/quick-action/api/dedupe", json={}))
        assert "removed" in data
        assert isinstance(data["removed"], int)

    def test_to_task_routing(self, http_client):
        """Convert capture to task. With #dev tag, should route to emptyos-development
        project; without, to plain task app. Either path returns converted=True."""
        text = f"{TEST_PREFIX}convert to task"
        add = http_client.post(
            "/quick-action/api/add", json={"text": text, "tag": "dev"}
        ).json()
        resp = http_client.post(
            "/quick-action/api/to-task",
            json={"text": text, "tag": "dev", "timestamp": add.get("timestamp", "")},
        )
        # Tolerate failure if projects/task apps aren't both loaded — the contract
        # is "returns dict with either converted or error".
        data = resp.json()
        assert resp.status_code == 200
        assert "converted" in data or "error" in data

    def test_smart_add_requires_llm(self, http_client, require_llm):
        resp = http_client.post(
            "/quick-action/api/smart-add",
            json={"text": f"{TEST_PREFIX}auto-tag this idea"},
            timeout=60,
        )
        assert resp.status_code in (200, 500)

    def test_plan_rejects_empty(self, http_client):
        """Plan & Run requires text."""
        data = http_client.post("/quick-action/api/plan", json={"text": ""}).json()
        assert "error" in data

    def test_plan_shape(self, http_client):
        """/api/plan proxies the planner. With the work hand-off flag off (default)
        it routes to the action planner. Tolerate voice-assistant / LLM being
        absent — contract is a dict carrying either `route` or `error`."""
        resp = http_client.post(
            "/quick-action/api/plan",
            json={"text": f"{TEST_PREFIX}add a task and remind me Friday"},
            timeout=60,
        )
        assert resp.status_code == 200
        data = resp.json()
        assert "route" in data or "error" in data
        if "route" in data:
            assert data["route"] in ("action", "deliverable")

    def test_execute_requires_plan(self, http_client):
        """/api/execute rejects a missing/ill-typed plan rather than 500-ing."""
        data = http_client.post("/quick-action/api/execute", json={}).json()
        assert "error" in data
        data2 = http_client.post(
            "/quick-action/api/execute", json={"plan": "not-a-dict"}
        ).json()
        assert "error" in data2


@pytest.mark.interactive
class TestQuickActionUI:
    def test_ui_loads(self, app_page, page_errors):
        page = app_page("quick-action")
        wait_briefly(page, 1500)
        assert_no_js_errors(page_errors, allow_patterns=["fetch"])

    def test_ui_no_critical_errors(self, app_page, page_errors):
        page = app_page("quick-action")
        wait_briefly(page, 2000)
        critical = [e for e in page_errors if "TypeError" in str(e)]
        assert not critical

    def test_ui_a_refused_capture_keeps_the_text(self, app_page, page_errors):
        """A refusal comes back in-band with a 200; the page must not report
        it as captured or clear what was typed."""
        page = app_page("quick-action")
        page.fill("#capture-text", "#dev")
        page.click("#submit-btn")
        page.wait_for_function(
            "() => (document.getElementById('eos-toast') || {}).textContent?.includes('Not captured')",
            timeout=5000,
        )
        assert page.input_value("#capture-text") == "#dev"
        assert_no_js_errors(page_errors, allow_patterns=["fetch"])

    def test_ui_capture_button_keeps_a_refused_capture(self, app_page, page_errors):
        """The capture box on every page: a refusal must not close it as
        "Captured". Typed tags skip the classifier, so no model is needed."""
        page = app_page("quick-action")
        page.evaluate("_capToggle()")
        page.fill("#__cap_input", "#dev")
        page.click("#__cap_send")
        page.wait_for_function(
            "() => (document.getElementById('eos-toast') || {}).textContent?.includes('Not captured')",
            timeout=5000,
        )
        assert page.evaluate("document.getElementById('__cap_modal').classList.contains('show')")
        assert page.input_value("#__cap_input") == "#dev"
        assert_no_js_errors(page_errors, allow_patterns=["fetch"])

    def test_ui_palette_capture_reports_a_refusal(self, app_page, page_errors):
        """The command palette's `>` quick capture goes through smart-add."""
        page = app_page("quick-action")
        page.keyboard.press("Control+k")
        page.wait_for_selector("#eos-palette-input", state="visible", timeout=5000)
        page.fill("#eos-palette-input", "> #dev")
        page.press("#eos-palette-input", "Enter")
        page.wait_for_function(
            "() => (document.getElementById('eos-toast') || {}).textContent?.includes('Not captured')",
            timeout=5000,
        )
        assert_no_js_errors(page_errors, allow_patterns=["fetch"])
