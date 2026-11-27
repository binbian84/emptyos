"""The EmptyOS mark and command UI on its two home surfaces."""

import re

import pytest
from playwright.sync_api import expect


@pytest.mark.interactive
def test_miniature_home_keeps_next_action_in_view(page, base_url):
    page.set_viewport_size({"width": 390, "height": 600})
    page.add_init_script("localStorage.setItem('eos-theme', 'miniature')")
    page.route("**/hub/api/next-move", lambda route: route.fulfill(json={}))
    page.route("**/hub/api/panels", lambda route: route.fulfill(json={"blocks": []}))
    page.route("**/hub/api/digest", lambda route: route.fulfill(json={
        "next_move": {"title": "Plan a focus session", "action_href": "/focus/",
                      "action_label": "Open Focus"},
    }))
    response = page.goto(base_url + "/hub/")
    if response.status == 404:
        pytest.skip("Hub is unavailable")

    expect(page.locator("html")).to_have_class(re.compile(r"\btheme-miniature\b"))
    expect(page.locator("#hub-search-mount input")).to_be_in_viewport(ratio=1)
    expect(page.get_by_role("link", name="Open Focus")).to_be_in_viewport(ratio=1)
    expect(page.locator('img[src="/static/miniature-workroom.webp"]')).to_have_count(0)


@pytest.mark.interactive
def test_portal_loads_the_emptyos_mark(page, base_url):
    page.route("**/hub/api/next-move", lambda route: route.fulfill(json={}))
    response = page.goto(base_url + "/portal/")
    if response.status == 404:
        pytest.skip("Portal is unavailable")

    mark = page.locator(".portal-title img")
    expect(mark).to_have_attribute("src", "/static/favicon.svg")
    mark.evaluate("image => image.decode()")
    expect(page.locator("#hero-input")).to_be_visible()
