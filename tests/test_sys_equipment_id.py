"""System app tests: Equipment Numbering — the HTTP surface and the page.

The engine is pinned daemon-free in test_unit_equipment_id_engine.py; these
prove the routes, settings, export round-trip, saved plants and the UI.

Acceptance criteria → tests (30_Resources/EmptyOS/grill/new-app-equipment-id-20261123.md):
  AC Generate  → test_generate_bess_round_trips_clean, test_generate_reports_options
  AC Decode    → test_decode_published_code
  AC Check     → test_check_flags_and_counts
  AC Export    → test_export_csv_round_trips_through_check, test_export_markdown
  AC Pack      → test_packs_and_templates
  Saved plants → test_plant_save_load_delete
  UI           → test_page_loads, test_generate_flow, test_decode_flow, test_check_flow
Edge/regression: test_bad_bodies_answer_in_band, test_plant_id_refused
"""

import csv
import io

import pytest
from helpers import TEST_PREFIX, assert_dict_response
from page_helpers import assert_no_js_errors

APP = "/equipment-id"
BESS = {"template": "bess", "hv_kv": 132, "mv_kv": 33, "transformers": 2, "boards": 2, "feeders_per_board": 2,
        "blocks_per_feeder": 2, "inverters_per_block": 2, "strings_per_block": 2, "earthing_tx_per_board": 1,
        "aux_tx_per_board": 1, "harmonic_filter": True}


@pytest.mark.api
class TestEquipmentIdAPI:
    def test_packs_and_templates(self, http_client):
        d = assert_dict_response(http_client.get(f"{APP}/api/packs"))
        assert "eql-stnw3001-r10" in [p["id"] for p in d["packs"]]
        assert {"bess", "single_bus", "h", "double_bus", "breaker_and_half"} <= set(d["templates"])
        assert d["options"]["protection_style"] in ("letter", "numeric")

    def test_decode_published_code(self, http_client):
        d = assert_dict_response(http_client.post(f"{APP}/api/decode", json={"code": "=REA01"}))
        assert d["kind"] == "designation" and not d["issues"]
        values = [(p["position"], p["value"]) for part in d["parts"] for p in part["positions"]]
        assert ("2 function", "R") in values and ("2 voltage", "EA") in values
        assert all(p["kb"].startswith("eql-stnw3001-2026") for part in d["parts"] for p in part["positions"])

    def test_check_flags_and_counts(self, http_client):
        text = "=EB06-Q00, feeder CB\n=EB06-Q00, again\n-T10\n=PG01, BESS inverter\n=TX01-TE01"
        d = assert_dict_response(http_client.post(f"{APP}/api/check", json={"text": text}))
        s = d["summary"]
        assert s["rows"] == 5 and s["error"] == 2 and s["warning"] == 2
        rules = [{i["rule"] for i in r["issues"]} for r in d["rows"]]
        assert "duplicate" in rules[1] and "item-range" in rules[2] and "bess-as-pg" in rules[3]

    def test_generate_bess_round_trips_clean(self, http_client):
        d = assert_dict_response(http_client.post(f"{APP}/api/generate", json={"spec": BESS}))
        assert "error" not in d, d
        assert d["check"]["error"] == 0 and d["check"]["rows"] == len(d["rows"])  # the self-check saw every row
        codes = [r["code"] for r in d["rows"]]
        assert "=EB01" in codes and "=PE08" in codes and "=PE09" not in codes
        assert "=EB05-W02" in codes and "=EB05-W03" not in codes  # board 1: incomer, ET, aux, filter, then feeders
        assert all(r["clause"] and r["kb"] for r in d["rows"])

    def test_generate_bess_project_applies_device_suffix_to_self_check(self, http_client):
        spec = {"template": "bess", "mv_kv": 33, "blocks_only": True,
                "mv_transformers_per_block": [1, 2], "battery_units_per_transformer": 2}
        d = assert_dict_response(http_client.post(f"{APP}/api/generate", json={"spec": spec}))
        assert "error" not in d, d
        assert d["conventions"] == ["b8-device-suffix"]
        assert d["check"]["rows"] == len(d["rows"]) and d["check"]["error"] == 0
        assert any(r["code"] == "=PE02.12.2-G101" for r in d["rows"])

    def test_generate_reports_options(self, http_client):
        spec = {**BESS, "options": {"include_protection": True, "protection_style": "suffix_number", "earthing_tx_form": "TE"}}
        d = assert_dict_response(http_client.post(f"{APP}/api/generate", json={"spec": spec}))
        assert d["options"]["protection_style"] == "suffix_number"
        codes = [r["code"] for r in d["rows"]]
        assert "=TX01-J871" in codes and any(c.endswith("-TE01") for c in codes)
        assert d["check"]["error"] == 0 and d["check"]["warning"] >= 1  # TE01 is flagged, not refused

    def test_export_csv_round_trips_through_check(self, http_client):
        gen = assert_dict_response(http_client.post(f"{APP}/api/generate", json={"spec": BESS}))
        exp = assert_dict_response(http_client.post(f"{APP}/api/export", json={"rows": gen["rows"], "format": "csv"}))
        assert exp["filename"].endswith(".csv")
        rows = list(csv.DictReader(io.StringIO(exp["content"])))
        assert len(rows) == len(gen["rows"]) and set(rows[0]) >= {"code", "location", "clause", "kb"}
        back = "\n".join(f"{r['code']} {r['location']}".strip() + "\t" + r["description"] for r in rows)
        chk = assert_dict_response(http_client.post(f"{APP}/api/check", json={"text": back}))
        assert chk["summary"]["error"] == 0

    def test_export_markdown(self, http_client):
        exp = assert_dict_response(http_client.post(f"{APP}/api/export", json={
            "rows": [{"code": "=EB01-Q00", "location": "+1A1", "description": "CB"}], "format": "md"}))
        assert exp["content"].startswith("|") and "=EB01-Q00" in exp["content"]

    def test_bad_bodies_answer_in_band(self, http_client):
        for path, body in (("decode", {"code": "x" * 300}), ("generate", {"spec": {"template": "nope"}}),
                           ("export", {"rows": [], "format": "pdf"}), ("check", {"rows": [{}] * 6000})):
            d = assert_dict_response(http_client.post(f"{APP}/api/{path}", json=body))
            assert "error" in d, (path, d)
        r = http_client.post(f"{APP}/api/decode", content=b"not json", headers={"Content-Type": "application/json"})
        assert r.status_code == 200 and "error" in r.json()

    def test_convention_is_opt_in_per_request(self, http_client):
        """=PE01.11 is an R10 error; the pack's Annex B.8 convention reads it when the request names it."""
        packs = assert_dict_response(http_client.get(f"{APP}/api/packs"))
        pack = next(p for p in packs["packs"] if p["id"] == "eql-stnw3001-r10")
        assert "b8-device-suffix" in [c["id"] for c in pack["conventions"]]
        assert isinstance(packs["conventions_on"], list)
        off = assert_dict_response(http_client.post(f"{APP}/api/decode", json={"code": "=PE01.11", "conventions": []}))
        assert off["conventions"] == [] and "function-section-digits" in {i["rule"] for i in off["issues"]}
        on = assert_dict_response(http_client.post(f"{APP}/api/decode", json={
            "code": "=PE01.11.1-W01", "conventions": ["b8-device-suffix"]}))
        assert on["conventions"] == ["b8-device-suffix"]
        assert not [i for i in on["issues"] if i["severity"] == "error"], on["issues"]
        values = [(p["position"], p["value"]) for part in on["parts"] for p in part["positions"]]
        assert ("5 device", "11") in values and ("5 sub-device", "1") in values

    def test_check_applies_convention(self, http_client):
        text = "=PE01.11.1-W01, LV cable\n=PE01.11.2-W01, LV cable"
        d = assert_dict_response(http_client.post(f"{APP}/api/check", json={
            "text": text, "conventions": ["b8-device-suffix"]}))
        assert d["summary"]["error"] == 0 and d["conventions"] == ["b8-device-suffix"], d["summary"]

    def test_convention_setting_applies_when_the_request_names_none(self, http_client):
        """No `conventions` in the request → the setting decides; a stray id surfaces as a warning."""
        key = "equipment-id.conventions"
        prior = http_client.get("/settings/api/get", params={"key": key}).json().get("value")
        try:
            seeded = http_client.post("/settings/api/set", json={"key": key, "value": "b8-device-suffix"}).json()
            assert "error" not in seeded, seeded
            d = assert_dict_response(http_client.post(f"{APP}/api/decode", json={"code": "=PE01.11"}))
            assert d["conventions"] == ["b8-device-suffix"]
            assert not [i for i in d["issues"] if i["severity"] == "error"], d["issues"]
            packs = assert_dict_response(http_client.get(f"{APP}/api/packs"))
            assert packs["conventions_on"] == ["b8-device-suffix"] and not packs["warning"]
            stray = http_client.post("/settings/api/set", json={"key": key, "value": "b8-device-sufix"}).json()
            assert "error" not in stray, stray
            packs = assert_dict_response(http_client.get(f"{APP}/api/packs"))
            assert "b8-device-sufix" in packs["warning"] and "no rule pack declares" in packs["warning"]
            d = assert_dict_response(http_client.post(f"{APP}/api/decode", json={"code": "=PE01.11"}))
            assert d["conventions"] == [] and "function-section-digits" in {i["rule"] for i in d["issues"]}
        finally:
            restored = (http_client.post("/settings/api/set", json={"key": key, "value": prior}) if prior
                        else http_client.post("/settings/api/reset", json={"key": key}))
            assert restored.status_code == 200 and "error" not in restored.json(), restored.text

    def test_request_conventions_are_deduplicated_and_capped(self, http_client):
        d = assert_dict_response(http_client.post(f"{APP}/api/decode", json={
            "code": "=PE01.11", "conventions": ["b8-device-suffix", "b8-device-suffix"]}))
        assert d["conventions"] == ["b8-device-suffix"]
        d = assert_dict_response(http_client.post(f"{APP}/api/decode", json={
            "code": "=PE01", "conventions": ["b8-device-suffix"] * 21}))
        assert "At most" in d.get("error", ""), d

    def test_bad_conventions_answer_in_band(self, http_client):
        for conv, word in (("b8-device-suffix", "list"), ([3], "list"), (["nope"], "no convention")):
            for path, body in (("decode", {"code": "=PE01"}), ("check", {"text": "=PE01"})):
                d = assert_dict_response(http_client.post(f"{APP}/api/{path}", json={**body, "conventions": conv}))
                assert word in d.get("error", ""), (path, conv, d)

    def test_plant_save_load_delete(self, http_client):
        name = f"{TEST_PREFIX}plant one"
        saved = assert_dict_response(http_client.post(f"{APP}/api/plants", json={"name": name, "spec": BESS}))
        assert "error" not in saved, saved
        slug = saved["slug"]
        try:
            listed = assert_dict_response(http_client.get(f"{APP}/api/plants"))
            assert slug in [p["slug"] for p in listed["plants"]]
            loaded = assert_dict_response(http_client.get(f"{APP}/api/plants/{slug}"))
            assert loaded["spec"]["template"] == "bess" and loaded["spec"]["boards"] == 2
        finally:
            gone = assert_dict_response(http_client.delete(f"{APP}/api/plants/{slug}"))
        assert gone.get("ok") is True
        assert "error" in assert_dict_response(http_client.get(f"{APP}/api/plants/{slug}"))

    def test_plant_id_refused(self, http_client):
        """The path-segment guard answers, not a miss: the refusal names the plant id."""
        for bad in ("nul", "a..b", "x."):
            for d in (assert_dict_response(http_client.get(f"{APP}/api/plants/{bad}")),
                      assert_dict_response(http_client.delete(f"{APP}/api/plants/{bad}"))):
                assert "plant id" in d.get("error", ""), (bad, d)
                assert "No saved plant" not in d["error"]

    def test_plant_name_collision_refused(self, http_client):
        first = assert_dict_response(http_client.post(f"{APP}/api/plants", json={"name": f"{TEST_PREFIX}Site A", "spec": BESS}))
        assert "error" not in first, first
        try:
            clash = assert_dict_response(http_client.post(f"{APP}/api/plants", json={"name": f"{TEST_PREFIX}site-a!", "spec": BESS}))
            assert "already uses the file name" in clash.get("error", ""), clash
            same = assert_dict_response(http_client.post(f"{APP}/api/plants", json={"name": f"{TEST_PREFIX}Site A", "spec": BESS}))
            assert same.get("slug") == first["slug"]  # re-saving the same plant updates it
        finally:
            http_client.delete(f"{APP}/api/plants/{first['slug']}")


@pytest.mark.interactive
class TestEquipmentIdUI:
    def test_page_loads(self, page, page_errors, base_url):
        page.goto(f"{base_url}{APP}/", wait_until="domcontentloaded")
        page.wait_for_selector("#template option", state="attached")
        assert page.locator("#pack option").count() >= 1
        assert_no_js_errors(page_errors)

    def test_generate_flow(self, page, page_errors, base_url):
        page.goto(f"{base_url}{APP}/", wait_until="domcontentloaded")
        page.wait_for_selector("#template option", state="attached")
        page.select_option("#template", "h")
        page.click("#gen-btn")
        page.wait_for_selector("#gen-table tbody tr")
        assert "=EB01-Q00" in page.inner_text("#gen-table")
        assert "no errors" in page.locator("#gen-stats .eos-badge").all_inner_texts()
        assert "self-check unavailable" not in page.inner_text("#gen-stats")
        assert_no_js_errors(page_errors)

    def test_generate_and_check_bess_blocks_from_page(self, page, page_errors, base_url):
        page.goto(f"{base_url}{APP}/", wait_until="domcontentloaded")
        page.wait_for_selector("#template option", state="attached")
        page.select_option("#template", "bess")
        page.check("#f-blocks_only")
        assert page.locator("#f-hv_kv").is_disabled()
        page.fill("#f-mv_transformers_per_block", "1, 2")
        page.fill("#f-battery_units_per_transformer", "2")
        page.click("#gen-btn")
        page.wait_for_selector("#gen-table tbody tr")
        assert "=PE02.12.2-G101" in page.inner_text("#gen-table")
        assert "no errors" in page.locator("#gen-stats .eos-badge").all_inner_texts()
        page.click("#tab-check")
        page.get_by_role("button", name="Check the generated list").click()
        page.wait_for_selector("#chk-table tbody tr")
        assert page.locator('#conv input[value="b8-device-suffix"]').is_checked()
        assert "0 errors" in page.locator("#chk-stats .eos-badge").all_inner_texts()
        assert_no_js_errors(page_errors)

    def test_generate_bess_using_supplied_collector_tags(self, page, page_errors, base_url):
        page.goto(f"{base_url}{APP}/", wait_until="domcontentloaded")
        page.wait_for_selector("#template option", state="attached")
        page.select_option("#template", "bess")
        page.check("#f-blocks_only")
        page.fill("#f-mv_transformers_per_block", "1, 2")
        page.fill("#f-battery_units_per_transformer", "1")
        page.fill("#f-collector_circuits", "Board 94, =EB24-W04, board, 2\nBoard 94, =EB24-W07, 2, 1")
        assert page.locator("#f-blocks_only").is_disabled()
        assert page.locator("#f-feeders_per_board").is_disabled()
        page.click("#gen-btn")
        page.wait_for_selector("#gen-table tbody tr")
        table = page.inner_text("#gen-table")
        assert "=EB24-W04" in table and "Board 94 → block 02" in table
        assert "=EB24-W07" in table and "block 02 → block 01" in table
        assert "=PE02.12.1-G101" in table and "=EB01" not in table
        assert "no errors" in page.locator("#gen-stats .eos-badge").all_inner_texts()
        page.fill("#f-collector_circuits", "Board 94, =EB24-W04, Infinity, 2\nBoard 94, =EB24-W07, 2, 1")
        page.click("#gen-btn")
        page.wait_for_function("document.getElementById('gen-err').textContent.includes('block number')")
        assert page.locator("#gen-out").is_hidden()
        assert_no_js_errors(page_errors)

    def test_missing_self_check_is_not_shown_as_clean(self, page, page_errors, base_url):
        """A generate response without its self-check must not read 'no errors'. The route answers with
        the REAL response from the app, minus the `check` key."""
        def drop_check(route):
            resp = route.fetch()
            body = resp.json()
            body.pop("check", None)
            route.fulfill(response=resp, json=body)
        page.route("**/equipment-id/api/generate", drop_check)
        page.goto(f"{base_url}{APP}/", wait_until="domcontentloaded")
        page.wait_for_selector("#template option", state="attached")
        page.select_option("#template", "h")
        page.click("#gen-btn")
        page.wait_for_selector("#gen-table tbody tr")
        badges = page.locator("#gen-stats .eos-badge").all_inner_texts()
        assert "self-check unavailable" in badges and "no errors" not in badges, badges
        assert_no_js_errors(page_errors)

    def test_decode_flow(self, page, page_errors, base_url):
        page.goto(f"{base_url}{APP}/#decode", wait_until="domcontentloaded")
        page.wait_for_selector("#pane-decode:not([hidden])")
        page.fill("#dec-code", "-J51NS")
        page.keyboard.press("Enter")
        page.wait_for_selector("#dec-out table")
        txt = page.inner_text("#dec-out")
        assert "Sensitive relay" in txt and "inverse-time overcurrent" in txt
        assert_no_js_errors(page_errors)

    def test_check_flow(self, page, page_errors, base_url):
        page.goto(f"{base_url}{APP}/#check", wait_until="domcontentloaded")
        page.wait_for_selector("#pane-check:not([hidden])")
        page.fill("#chk-text", "-T10\n=EB01-Q00")
        page.click("#pane-check .eos-btn-primary")
        page.wait_for_selector("#chk-table tbody tr")
        badges = page.locator("#chk-stats .eos-badge").all_inner_texts()
        assert "1 errors" in badges and "0 warnings" in badges, badges
        assert_no_js_errors(page_errors)

    def test_convention_toggle_changes_the_decode(self, page, page_errors, base_url):
        page.goto(f"{base_url}{APP}/#decode", wait_until="domcontentloaded")
        page.wait_for_selector("#pane-decode:not([hidden])")
        page.wait_for_selector('#pack option[value="eql-stnw3001-r10"]', state="attached")
        page.select_option("#pack", "eql-stnw3001-r10")
        box = page.locator('#conv input[value="b8-device-suffix"]')
        box.wait_for(state="attached")
        box.set_checked(False)
        page.fill("#dec-code", "=PE01.11")
        page.keyboard.press("Enter")
        page.wait_for_selector("#dec-out table")
        assert "each section is a single digit" in page.inner_text("#dec-out")
        box.set_checked(True)
        page.fill("#dec-code", "=PE01.11.1")
        page.keyboard.press("Enter")
        page.wait_for_function("document.querySelector('#dec-out').innerText.includes('not R10 text')")
        txt = page.inner_text("#dec-out")
        assert "each section is a single digit" not in txt and "battery unit" in txt
        page.dispatch_event("#pack", "change")  # a pack re-render keeps the user's toggle
        assert page.locator('#conv input[value="b8-device-suffix"]').is_checked()
        assert_no_js_errors(page_errors)
