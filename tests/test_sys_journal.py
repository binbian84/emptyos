"""System app tests: Journal — 14 use cases."""

import uuid
from urllib.parse import parse_qs, urlsplit

import pytest

import factories
from helpers import TEST_PREFIX, assert_dict_response, assert_list_response, assert_ok
from page_helpers import (
    assert_no_js_errors, click_first, switch_tab, wait_briefly, wait_for_toast,
)


def requested_day(route):
    return parse_qs(urlsplit(route.request.url).query)["date"][0]


def day_response(day):
    return {"date": day, "entries": [{"text": "Entry for " + day}], "milestone": "Saved " + day}


@pytest.mark.api
class TestJournalAPI:
    def test_timeline_items_contract(self, http_client):
        """Life-suite timeline contract (docs/suites/life-cohesion.md):
        every item carries ts/title/kind/href; kind distinguishes human
        entries ('journal') from AI/reactor breadcrumbs ('journal-auto')."""
        data = assert_dict_response(http_client.get("/journal/api/timeline-items?days=7"))
        items = data.get("items")
        assert isinstance(items, list)
        for it in items[:10]:
            assert {"ts", "title", "kind", "href"} <= set(it), it
            assert it["kind"] in ("journal", "journal-auto")

    def test_today_entries(self, http_client):
        data = assert_ok(http_client.get("/journal/api/today"))
        assert isinstance(data, (dict, list))

    def test_today_reports_draft_flag(self, http_client):
        """api/today echoes the three-things-draft flag so the page can
        feature-detect the ✨ Draft button without a probe call.

        Asserts the flag is REPORTED, not that it is off. These two tests read
        `draft_enabled` from the daemon rather than assuming the dark default,
        because the operator is allowed to turn the feature on — and once Kevin
        did (`[apps.journal] feature.three-things-draft.enabled = true`) they
        failed on a working system, which is a test bug, not a regression.
        """
        data = assert_dict_response(http_client.get("/journal/api/today"))
        assert isinstance(data.get("draft_enabled"), bool), (
            "api/today must report draft_enabled so the page can feature-detect"
        )

    def test_draft_three_things_contract(self, http_client):
        """Whichever side of the flag this machine is on, the endpoint answers
        in the shape the page expects and never raises.

        Off → no drafts, reason 'disabled' (byte-identical to pre-feature).
        On  → a drafts list. Both are contracts worth pinning; only one of them
        is true on any given machine.
        """
        today = assert_dict_response(http_client.get("/journal/api/today"))
        enabled = bool(today.get("draft_enabled"))

        data = assert_dict_response(http_client.get("/journal/api/three-things/draft"))
        assert isinstance(data.get("drafts"), list)
        if not enabled:
            assert data.get("drafts") == []
            assert data.get("reason") == "disabled"

    def test_add_entry(self, http_client):
        payload = factories.journal_entry(text="entry from pytest", mood="good")
        data = assert_ok(http_client.post("/journal/api/entry", json=payload))
        assert isinstance(data, dict)

    def test_recent_list(self, http_client):
        data = assert_ok(http_client.get("/journal/api/recent"))
        assert isinstance(data, (list, dict))

    def test_heatmap_date_map(self, http_client):
        data = assert_ok(http_client.get("/journal/api/heatmap"))
        # Accept either dict {date: count} or list [{date, count}, ...]
        assert isinstance(data, (dict, list))
        if isinstance(data, list) and data:
            assert "date" in data[0], f"Heatmap entry missing 'date': {data[0]}"

    def test_mood_trend(self, http_client):
        data = assert_ok(http_client.get("/journal/api/mood-trend"))
        assert isinstance(data, (list, dict))

    def test_streak_counter(self, http_client):
        data = assert_dict_response(http_client.get("/journal/api/streak"))
        assert "streak" in data or "current" in data

    def test_search_result_shape(self, http_client):
        """Search returns {results: [{date, entries: [{text, ...}]}]} — the
        shape the UI renders. Regression guard: the frontend once read this as
        a bare array and search silently died."""
        token = f"{TEST_PREFIX}searchtok{uuid.uuid4().hex[:6]}"
        assert_ok(http_client.post("/journal/api/entry",
                                   json={"text": f"a note about {token} today", "mood": "good"}))
        data = assert_dict_response(http_client.get(f"/journal/api/search?q={token}"))
        assert isinstance(data.get("results"), list), "search must return {results: [...]}"
        assert data["results"], "just-written entry should be found"
        first = data["results"][0]
        assert "date" in first and isinstance(first.get("entries"), list)
        assert token in first["entries"][0].get("text", "")

    def test_milestone_set_semantics_and_restore(self, http_client):
        """Milestone is single-value set-semantics (not append), honours the
        ``date`` param, and is readable back via /api/today. Regression guards:
        autosave-on-pause used to append a new 🏆 bullet on every keystroke
        pause; the write path ignored ``date`` (always wrote today); and the
        read used a mismatched section name so nothing was ever restored.
        Writes to a dedicated past date so the user's real today note is
        untouched (leak guard strips the TEST_PREFIX bullet on teardown)."""
        past = "2001-02-03"
        first = f"{TEST_PREFIX}ms-first-{uuid.uuid4().hex[:6]}"
        second = f"{TEST_PREFIX}ms-second-{uuid.uuid4().hex[:6]}"
        assert_ok(http_client.post("/journal/api/milestone", json={"date": past, "text": first}))
        assert_ok(http_client.post("/journal/api/milestone", json={"date": past, "text": second}))
        day = assert_dict_response(http_client.get(f"/journal/api/today?date={past}"))
        milestone = day.get("milestone", "")
        assert second in milestone, "latest milestone must be readable back for the written date"
        assert first not in milestone, "milestone must replace, not append"
        assert milestone.count("🏆") == 1, "exactly one milestone bullet per day"

    def test_templates_available(self, http_client):
        data = assert_ok(http_client.get("/journal/api/templates"))
        assert isinstance(data, (list, dict))

    def test_related_endpoint_short_query_no_results(self, http_client):
        """Related-entries endpoint returns empty when query is too short
        to embed meaningfully — protects against junk hits on one-liners."""
        data = assert_ok(http_client.get("/journal/api/related?text=hi&top_k=3"))
        assert isinstance(data, dict)
        assert data.get("results") == []

    def test_related_endpoint_returns_shape(self, http_client):
        """Substantive query returns the documented response shape, even if
        results is empty (vault may not have semantically-similar entries).

        Long timeout: on a fresh boot the embedding index hasn't warmed yet
        (3-year corpus walk + per-chunk embed call ≈ 30–60s on OpenAI)."""
        q = "had a productive coding session today and finished the feature I had been working on"
        data = assert_ok(http_client.get(f"/journal/api/related?text={q}&top_k=3", timeout=90))
        assert isinstance(data, dict)
        assert "text" in data and "results" in data
        assert isinstance(data["results"], list)
        for r in data["results"]:
            assert {"date", "score"} <= set(r.keys())
            assert isinstance(r["score"], (int, float))


@pytest.mark.interactive
class TestJournalUI:
    def test_autosave_retries_the_original_day_and_values(self, page, base_url):
        from playwright.sync_api import expect

        page.route("**/journal/api/today?*", lambda route: route.fulfill(json=day_response(requested_day(route))))
        attempts = []

        def save_milestone(route):
            attempts.append(route.request.post_data_json)
            route.fulfill(json={"error": "Temporary write failure"} if len(attempts) == 1 else {"ok": True})

        page.route("**/journal/api/milestone", save_milestone)
        page.route("**/journal/api/three-things", lambda route: route.fulfill(json={"ok": True}))
        day = "2001-02-03"
        page.goto(f"{base_url}/journal/?date={day}", wait_until="domcontentloaded")
        page.locator("#milestone").fill("An achievement")
        with page.expect_request("**/journal/api/three-things") as things:
            page.locator("#thing1").fill("A good thing")
            page.locator('[title="Next day"]').click()
        assert things.value.post_data_json == {"date": day, "things": ["A good thing", "", ""]}
        expect(page.locator("#milestone")).to_have_value("Saved 2001-02-04")
        page.locator('[title="Previous day"]').click()
        expect(page.locator("#milestone")).to_have_value("An achievement")
        page.locator("#milestone-save").get_by_role("button", name="Retry").click()
        expect(page.locator("#milestone-save")).to_be_empty()
        assert attempts == [{"date": day, "text": "An achievement"}] * 2

    def test_entry_drafts_survive_day_navigation_and_submit(self, page, base_url):
        from playwright.sync_api import expect

        page.route("**/journal/api/today?*", lambda route: route.fulfill(json=day_response(requested_day(route))))
        delayed = []
        hold_submit = True

        def save_entry(route):
            if hold_submit:
                delayed.append(route)
            else:
                route.fulfill(json={"status": "ok"})

        page.route("**/journal/api/entry", save_entry)
        page.add_init_script("""localStorage.setItem('eos.journal.draft', JSON.stringify({
            date: '2001-02-03', text: 'Legacy draft'
        }));""")
        page.goto(f"{base_url}/journal/?date=2001-02-03", wait_until="domcontentloaded")
        entry = page.locator("#entry-text")
        expect(entry).to_have_value("Legacy draft")
        entry.fill("Draft for first day")
        page.locator('[title="Next day"]').click()
        expect(entry).to_have_value("")
        entry.fill("Draft for second day")
        page.reload(wait_until="domcontentloaded")
        expect(entry).to_have_value("Draft for second day")
        page.locator('[title="Previous day"]').click()
        expect(entry).to_have_value("Draft for first day")
        with page.expect_request("**/journal/api/entry") as submitted:
            page.locator("#submit-btn").click()
        assert submitted.value.post_data_json["date"] == "2001-02-03"
        entry.fill("Newer draft for first day")
        page.locator('[title="Next day"]').click()
        delayed[0].fulfill(json={"status": "ok"})
        expect(page.locator("#submit-btn")).to_be_enabled()
        expect(entry).to_have_value("Draft for second day")
        page.locator('[title="Previous day"]').click()
        expect(entry).to_have_value("Newer draft for first day")
        hold_submit = False
        page.locator("#submit-btn").click()
        expect(entry).to_have_value("")
        page.locator('[title="Next day"]').click()
        expect(entry).to_have_value("Draft for second day")

    def test_draft_survives_day_switch_when_browser_storage_fails(self, page, base_url):
        from playwright.sync_api import expect

        page.route("**/journal/api/today?*", lambda route: route.fulfill(json=day_response(requested_day(route))))
        page.goto(f"{base_url}/journal/?date=2001-02-03", wait_until="domcontentloaded")
        page.evaluate("""() => {
            const original = Storage.prototype.setItem;
            Storage.prototype.setItem = function(key, value) {
                if (key.startsWith('eos.journal.draft.')) throw new Error('storage full');
                original.call(this, key, value);
            };
        }""")
        entry = page.locator("#entry-text")
        entry.fill("Draft without storage")
        page.locator('[title="Next day"]').click()
        expect(entry).to_have_value("")
        page.locator('[title="Previous day"]').click()
        expect(entry).to_have_value("Draft without storage")

    def test_day_load_discards_stale_response_and_can_retry(self, page, base_url):
        from playwright.sync_api import expect

        delayed = []
        fail_second_day = True
        hold_first_day = False

        def load_day(route):
            day = requested_day(route)
            if day == "2001-02-03" and hold_first_day:
                delayed.append(route)
            elif day == "2001-02-04" and fail_second_day:
                route.fulfill(status=503, json={"error": "Temporary read failure"})
            else:
                route.fulfill(json=day_response(day))

        page.route("**/journal/api/today?*", load_day)
        page.goto(f"{base_url}/journal/?date=2001-02-03", wait_until="domcontentloaded")
        entries = page.locator("#today-entries")
        expect(entries).to_contain_text("Entry for 2001-02-03")
        hold_first_day = True
        with page.expect_request("**/journal/api/today?date=2001-02-03"):
            page.evaluate("() => { window.staleDayLoad = loadToday(); }")
        page.locator('[title="Next day"]').click()
        expect(entries).to_contain_text("Could not load entries")
        fail_second_day = False
        entries.get_by_role("button", name="Retry").click()
        expect(entries).to_contain_text("Entry for 2001-02-04")
        delayed[0].fulfill(json=day_response("2001-02-03"))
        page.evaluate("() => window.staleDayLoad")
        expect(entries).to_contain_text("Entry for 2001-02-04")

    def test_ui_write_entry_flow(self, app_page, page_errors):
        """Select mood → type entry → submit → verify autosave/toast."""
        page = app_page("journal")
        wait_briefly(page, 600)
        # Click a mood button (any one)
        click_first(
            page,
            ".mood-btn[data-mood='good']",
            ".mood-btn",
            "button:has-text('🙂')",
        )
        textarea = page.locator("#entry-text, textarea.entry-input").first
        if textarea.count() == 0:
            pytest.skip("No journal entry textarea found")
        textarea.fill("PLAYWRIGHT-TEST-journal entry from UI")
        wait_briefly(page, 1500)  # let autosave run
        # Try to click submit if button exists
        click_first(
            page,
            "button:has-text('Submit')",
            ".submit-btn",
            "[onclick*='submitEntry']",
        )
        wait_briefly(page, 1000)
        assert_no_js_errors(page_errors, allow_patterns=["AbortError"])

    def test_ui_date_navigation(self, app_page, page_errors):
        """Click ◀ to go back a day."""
        page = app_page("journal")
        wait_briefly(page, 500)
        clicked = click_first(
            page,
            "[onclick*='changeDate(-1)']",
            "button:has-text('◀')",
        )
        if clicked:
            wait_briefly(page, 600)
        # Click Today to return
        click_first(page, "[onclick*='goToday']", "button:has-text('Today')")
        wait_briefly(page, 400)
        assert_no_js_errors(page_errors)

    def test_ui_milestone_entry(self, app_page, page_errors):
        """Type in milestone field → wait for autosave."""
        page = app_page("journal")
        wait_briefly(page, 500)
        ms = page.locator("#milestone").first
        if ms.count() == 0:
            pytest.skip("No milestone input")
        ms.fill("PLAYWRIGHT-TEST-milestone")
        wait_briefly(page, 1500)
        assert_no_js_errors(page_errors)

    def test_ui_three_things(self, app_page, page_errors):
        """Fill the three good things inputs."""
        page = app_page("journal")
        wait_briefly(page, 500)
        for sel, val in [
            ("#thing1", "PLAYWRIGHT-TEST-thing1"),
            ("#thing2", "PLAYWRIGHT-TEST-thing2"),
            ("#thing3", "PLAYWRIGHT-TEST-thing3"),
        ]:
            inp = page.locator(sel).first
            if inp.count() > 0:
                inp.fill(val)
        wait_briefly(page, 1500)
        assert_no_js_errors(page_errors)

    def test_ui_ai_reflect(self, app_page, page_errors, require_llm):
        """Click AI Reflect → verify reflection content streams in."""
        page = app_page("journal")
        wait_briefly(page, 500)
        clicked = click_first(
            page,
            "[onclick*='aiReflect']",
            "button:has-text('AI Reflect')",
            "button:has-text('Reflect')",
        )
        if not clicked:
            pytest.skip("AI Reflect button not present")
        wait_briefly(page, 4000)
        assert_no_js_errors(page_errors, allow_patterns=["AbortError", "fetch"])
