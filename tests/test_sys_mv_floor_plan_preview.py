"""Browser regression coverage for the shipped floor-plan scene examples."""

import pytest
from playwright.sync_api import expect

from page_helpers import assert_no_js_errors


@pytest.fixture
def browser_context_args(browser_context_args):
    # These request-level fault injections need to bypass the offline cache.
    return {**browser_context_args, "service_workers": "block"}


@pytest.mark.interactive
def test_floor_plan_style_previews_match_selection(page, base_url, page_errors):
    render_requests = []

    def intercept_render(route):
        if route.request.method == "POST":
            render_requests.append(route.request.url)
            route.fulfill(json={"run_id": "linework-example", "status": "complete"})
        else:
            route.continue_()

    page.route("**/mv-studio/api/floor-plans", intercept_render)
    page.route("**/mv-studio/api/floor-plan-styles", lambda route: route.fulfill(json={
        "styles": {"blockout": "Blockout", "colored-linework": "Colored Linework", "manly-coastal": "Manly Coastal"},
    }))
    response = page.goto(base_url + "/mv-studio/pages/mvs.html")
    if response.status == 404:
        pytest.skip("MV Studio is unavailable")
    page.get_by_text("Build a floor-plan scene", exact=True).click()
    page.get_by_label("Floor-plan JSON in the vault").fill("Example/plan.json")
    page.get_by_label("Living-master folder in the vault").fill("Example/living-master")
    select = page.get_by_label("Rendering style")
    preview = page.locator("#mv-floor-preview")
    linework = preview.get_by_role("button", name="Colored Linework")
    coastal = preview.get_by_role("button", name="Manly Coastal")
    expect(select).to_have_value("blockout")
    expect(linework).to_have_attribute("aria-pressed", "false")
    expect(coastal).to_have_attribute("aria-pressed", "false")
    for button, name in ((linework, "colored-linework"), (coastal, "manly-coastal")):
        image = button.locator("img")
        expect(image).to_have_attribute("src", f"/mv-studio/pages/assets/floor-plan-{name}.webp")
        image.evaluate("img => img.decode()")

    coastal.click()
    expect(select).to_have_value("manly-coastal")
    expect(coastal).to_have_attribute("aria-pressed", "true")
    expect(linework).to_have_attribute("aria-pressed", "false")
    select.select_option("colored-linework")
    expect(linework).to_have_attribute("aria-pressed", "true")
    expect(coastal).to_have_attribute("aria-pressed", "false")

    page.set_viewport_size({"width": 390, "height": 844})
    page.evaluate("document.fonts.ready")
    assert linework.bounding_box()["y"] == coastal.bounding_box()["y"]
    assert preview.bounding_box()["height"] <= 200
    assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
    select.select_option("blockout")
    expect(linework).to_have_attribute("aria-pressed", "false")
    expect(coastal).to_have_attribute("aria-pressed", "false")
    assert not render_requests
    linework.click()
    expect(select).to_have_value("colored-linework")
    with page.expect_response(lambda response: response.url.endswith("/api/floor-plans")
                              and response.request.method == "POST") as submitted:
        page.get_by_role("button", name="Build scene").click()
    assert submitted.value.request.post_data_json["style"] == "colored-linework"
    assert len(render_requests) == 1
    assert_no_js_errors(page_errors)


@pytest.mark.interactive
def test_floor_plan_keeps_style_select_when_comparison_cannot_load(page, base_url, page_errors):
    page.route("**/mv-studio/api/floor-plan-styles", lambda route: route.fulfill(json={
        "styles": {"blockout": "Blockout", "colored-linework": "Colored Linework", "manly-coastal": "Manly Coastal"},
    }))
    page.route("**/floor-plan-colored-linework.webp", lambda route: route.fulfill(status=404))
    response = page.goto(base_url + "/mv-studio/pages/mvs.html")
    if response.status == 404:
        pytest.skip("MV Studio is unavailable")
    with page.expect_response("**/floor-plan-colored-linework.webp") as failed_preview:
        page.get_by_text("Build a floor-plan scene", exact=True).click()
    assert failed_preview.value.status == 404
    select = page.get_by_label("Rendering style")
    select.select_option("colored-linework")
    expect(page.locator("#mv-floor-preview")).to_be_hidden()
    expect(select).to_have_value("colored-linework")
    expect(page.get_by_role("button", name="Build scene")).to_be_enabled()
    assert_no_js_errors(page_errors)


@pytest.mark.interactive
def test_seaside_plaza_template_fills_the_editable_plan_and_selects_manly(page, base_url, page_errors):
    prefix = "Example/living-master"
    generated = prefix + "/scene-templates/seaside-plaza.json"
    page.route("**/mv-studio/api/floor-plan-styles", lambda route: route.fulfill(json={
        "styles": {"blockout": "Blockout", "manly-coastal": "Manly Coastal"},
        "templates": {"seaside-plaza": "Seaside Plaza"},
    }))
    page.route("**/mv-studio/api/floor-plan-template", lambda route: route.fulfill(json={
        "created": True, "master": prefix, "plan": generated,
    }))
    response = page.goto(base_url + "/mv-studio/pages/mvs.html")
    if response.status == 404:
        pytest.skip("MV Studio is unavailable")
    page.get_by_text("Build a floor-plan scene", exact=True).click()
    page.get_by_label("Living-master folder in the vault").fill(prefix)
    with page.expect_response("**/mv-studio/api/floor-plan-template") as copied:
        page.get_by_role("button", name="Use Seaside Plaza template").click()
    assert copied.value.request.post_data_json == {"master": prefix, "template": "seaside-plaza"}
    expect(page.get_by_label("Floor-plan JSON in the vault")).to_have_value(generated)
    expect(page.get_by_label("Rendering style")).to_have_value("manly-coastal")
    assert_no_js_errors(page_errors)


@pytest.mark.interactive
def test_compare_replaces_the_examples_with_the_submitted_plan(page, base_url, page_errors):
    styles = {"blockout": "Blockout", "colored-linework": "Colored Linework", "manly-coastal": "Manly Coastal"}
    compared = ("colored-linework", "manly-coastal")
    plan, master = "Example/courtyard.json", "Example/living-master"
    previews = {f"{style}-preview": f"/mv-studio/pages/assets/floor-plan-{style}.webp?run=courtyard"
                for style in compared}
    page.route("**/mv-studio/api/floor-plan-styles",
               lambda route: route.fulfill(json={"styles": styles, "comparison": compared}))
    page.route("**/mv-studio/api/floor-plans", lambda route: route.fulfill(json={
        "run_id": "courtyard", "status": "complete", "inputs": {"plan": plan, "master": master, "compare": True},
        "review_url": "/viz/#courtyard", "files": previews,
    }))
    response = page.goto(base_url + "/mv-studio/pages/mvs.html")
    if response.status == 404:
        pytest.skip("MV Studio is unavailable")
    page.get_by_text("Build a floor-plan scene", exact=True).click()
    plan_field = page.get_by_label("Floor-plan JSON in the vault")
    plan_field.fill("./" + plan)
    page.get_by_label("Living-master folder in the vault").fill("./" + master)
    with page.expect_response("**/mv-studio/api/floor-plans") as submitted:
        page.get_by_role("button", name="Compare styles").click()
    assert submitted.value.request.post_data_json["compare"] is True
    preview = page.locator("#mv-floor-preview")
    expect(preview.locator("figcaption")).to_have_text("Your plan · same camera")
    expect(plan_field).to_have_value(plan)
    for style in compared:
        button = preview.get_by_role("button", name=styles[style])
        expect(button.locator("img")).to_have_attribute("src", previews[f"{style}-preview"])
        button.click()
        expect(page.get_by_label("Rendering style")).to_have_value(style)
    expect(page.get_by_role("link", name="Viz comparison")).to_have_attribute("href", "/viz/#courtyard")
    with page.expect_response("**/mv-studio/api/floor-plans") as build:
        page.get_by_role("button", name="Build scene").click()
    assert build.value.request.post_data_json["comparison_run"] == "courtyard"

    plan_field.fill("Example/other.json")
    expect(preview.locator("figcaption")).to_have_text("Same example plan and camera")
    expect(preview.get_by_role("button", name="Colored Linework").locator("img")).to_have_attribute(
        "src", "/mv-studio/pages/assets/floor-plan-colored-linework.webp")
    assert_no_js_errors(page_errors)


@pytest.mark.interactive
def test_build_scene_works_with_markup_from_before_compare(page, base_url, page_errors):
    def earlier_markup(route):
        response = route.fetch()
        body = "\n".join(line for line in response.text().splitlines() if 'id="mv-floor-compare"' not in line)
        route.fulfill(response=response, body=body)

    page.route("**/mv-studio/pages/mvs.html", earlier_markup)
    page.route("**/mv-studio/api/floor-plans", lambda route: route.fulfill(json={
        "run_id": "built", "status": "complete",
    }))
    response = page.goto(base_url + "/mv-studio/pages/mvs.html")
    if response.status == 404:
        pytest.skip("MV Studio is unavailable")
    page.get_by_text("Build a floor-plan scene", exact=True).click()
    assert page.get_by_role("button", name="Compare styles").count() == 0
    page.get_by_label("Floor-plan JSON in the vault").fill("Example/plan.json")
    page.get_by_label("Living-master folder in the vault").fill("Example/living-master")
    with page.expect_response("**/mv-studio/api/floor-plans") as submitted:
        page.get_by_role("button", name="Build scene").click()
    assert "compare" not in submitted.value.request.post_data_json
    assert_no_js_errors(page_errors)


@pytest.mark.interactive
@pytest.mark.parametrize("reopen", [False, True], ids=["submitted-here", "reopened-run"])
def test_compare_preserves_a_draft_cleared_while_rendering(page, base_url, page_errors, reopen):
    styles = {"blockout": "Blockout", "colored-linework": "Colored Linework", "manly-coastal": "Manly Coastal"}
    compared = ("colored-linework", "manly-coastal")
    plan, master = "Example/courtyard.json", "Example/living-master"
    pending = []
    page.route("**/mv-studio/api/floor-plan-styles",
               lambda route: route.fulfill(json={"styles": styles, "comparison": compared}))
    api = "**/mv-studio/api/floor-plans"
    if reopen:
        page.route(api + "/courtyard", lambda route: pending.append(route))
        response = page.goto(base_url + "/mv-studio/pages/mvs.html?floor-plan=courtyard")
    else:
        page.route(api, lambda route: pending.append(route))
        response = page.goto(base_url + "/mv-studio/pages/mvs.html")
    if response.status == 404:
        pytest.skip("MV Studio is unavailable")
    if not reopen:
        page.get_by_text("Build a floor-plan scene", exact=True).click()
    plan_field = page.get_by_label("Floor-plan JSON in the vault")
    plan_field.fill(plan)
    page.get_by_label("Living-master folder in the vault").fill(master)
    if not reopen:
        with page.expect_request(api):
            page.get_by_role("button", name="Compare styles").click()
    plan_field.clear()
    assert len(pending) == 1
    pending[0].fulfill(json={
        "run_id": "courtyard", "status": "complete", "inputs": {"plan": plan, "master": master, "compare": True},
        "files": {f"{style}-preview": f"/mv-studio/pages/assets/floor-plan-{style}.webp?run=courtyard"
                  for style in compared},
    })
    expect(page.locator("#mv-floor-status")).to_contain_text("Style comparison ready")
    expect(plan_field).to_have_value("")
    expect(page.locator("#mv-floor-preview figcaption")).to_have_text("Same example plan and camera")
    assert_no_js_errors(page_errors)
