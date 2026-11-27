"""Replay task state transitions in a real browser against a leased sandbox."""

from datetime import date
from uuid import uuid4

import pytest
from playwright.sync_api import expect


@pytest.fixture(scope="module", autouse=True)
def cleanup_after_all():
    """The replay fixture already removes its own file from the leased vault."""


@pytest.fixture
def task_pair(on_a_sandbox_member, daemon_vault, http_client):
    """Each replay gets its own copy of the same two-task Markdown fixture."""
    prefix = f"PLAYWRIGHT-TEST-task-replay-{uuid4().hex[:10]}"
    rel = f"00_Inbox/{prefix}.md"
    target = daemon_vault / rel
    assert target.resolve().is_relative_to(daemon_vault.resolve())
    target.parent.mkdir(exist_ok=True)
    titles = [f"{prefix} {name}" for name in ("alpha", "beta")]
    due = date.today().isoformat()
    with target.open("x", encoding="utf-8") as handle:
        handle.write("# Task replay\n\n" + "".join(f"- [ ] {title} 📅 {due}\n" for title in titles))
    try:
        assert http_client.post("/task/api/refresh").json()["status"] == "refreshed"
        yield rel, titles
    finally:
        target.unlink(missing_ok=True)
        http_client.post("/task/api/refresh").raise_for_status()


@pytest.mark.parametrize("sequence", [(0, 1, 0, 1, 0), (1, 1, 0, 1, 0, 1)], ids=["interleaved", "repeat-one"])
def test_task_replay_agrees_with_lists_after_each_transition(app_page, http_client, task_pair, sequence):
    path, titles = task_pair
    page = app_page("task", wait_idle=False)
    finished = set()
    search = page.locator("#search-input")

    def show_tab(tab):
        control = page.locator(f'.eos-tab[data-tab="{tab}"]')
        if tab == "done":
            with page.expect_response(lambda response: response.url.endswith("/task/api/tasks?status=done")) as loaded:
                control.click()
            assert loaded.value.ok
            rows = page.locator("#view-done .tier-group").first
            empty = page.locator("#view-done").get_by_text("No completed tasks yet")
            expect(rows.or_(empty)).to_be_visible()
        else:
            control.click()

    def row(tab, title):
        return page.locator(f"#view-{tab} .task-item").filter(has_text=title)

    def assert_state():
        for tab, query in [("list", ""), ("done", "?status=done")]:
            response = http_client.get("/task/api/tasks" + query)
            response.raise_for_status()
            items = [item for item in response.json() if item.get("file") == path]
            known_titles = [title for title in titles if (title in finished) == (tab == "done")]
            actual_titles = [item["text"].split(" 📅", 1)[0] for item in items]
            assert sorted(actual_titles) == sorted(known_titles)

            # Search results and Done must show each seeded task exactly once
            # in the appropriate view, even with unrelated tasks in the vault.
            show_tab(tab)
            for title in titles:
                expect(row(tab, title)).to_have_count(int(title in known_titles))

    search.fill(titles[0].rsplit(" ", 1)[0])
    assert_state()
    for index in sequence:
        title = titles[index]
        was_finished = title in finished
        tab = "done" if was_finished else "list"
        show_tab(tab)
        with page.expect_response(lambda response: response.url.endswith("/task/api/toggle")) as toggled:
            row(tab, title).locator(".task-cb").click()
        assert toggled.value.json()["status"] == ("reopened" if was_finished else "completed")
        finished.symmetric_difference_update({title})
        assert_state()

    page.reload(wait_until="domcontentloaded")
    search.fill(titles[0].rsplit(" ", 1)[0])
    assert_state()
