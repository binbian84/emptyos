"""Real Chromium + real vault routes, with response order controlled in memory.

Only a tmp_path vault is writable. No daemon or real user notes are involved.
The shared editor runs in a real DOM; unrelated backlinks/completion are disabled.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from emptyos.web.routes_vault import register_vault_file_routes

pytestmark = pytest.mark.interactive
ROOT = Path(__file__).resolve().parents[1]
ORIGINAL = "# Plan\n\n- original\n"
PEER = ORIGINAL + "- peer addition\n"


@pytest.fixture(scope="session")
def server_health():
    # This test_unit_ module is daemon-free. Disable the root conftest's live
    # daemon probe AND cleanup sweeps; every API call below uses TestClient.
    return False


@pytest.fixture(scope="session", autouse=True)
def cleanup_after_all():
    # Do not instantiate the root session cleanup with our offline health
    # override: that would suppress cleanup for later live tests in a mixed run.
    pass


class _Events:
    async def emit(self, *args, **kwargs):
        pass


@pytest.fixture
def editor(tmp_path):
    pw = pytest.importorskip("playwright.sync_api")
    note = tmp_path / "Plan.md"
    note.write_text(ORIGINAL, encoding="utf-8")
    kernel = SimpleNamespace(
        config=SimpleNamespace(notes_path=tmp_path), events=_Events(),
        vault_map=SimpleNamespace(all=lambda: {}, set=lambda *a: None, rescan=lambda: []),
        services=SimpleNamespace(get_optional=lambda _: None),
    )
    app = FastAPI()
    register_vault_file_routes(app, kernel)
    with TestClient(app) as backend, pw.sync_playwright() as playwright:
        if not Path(playwright.chromium.executable_path).is_file():
            pytest.skip("Chromium not installed; run python -m playwright install chromium")
        browser = playwright.chromium.launch(headless=True, timeout=10000)
        try:
            page = browser.new_page()
            page.set_default_timeout(5000)
            reads, writes = [], []
            hold_writes = []
            page.route("https://note-race.invalid/", lambda r: r.fulfill(
                content_type="text/html", body="<!doctype html><body></body>"))

            def read(route):
                path = parse_qs(urlsplit(route.request.url).query)["path"][0]
                reply = backend.get("/api/vault/read", params={"path": path})
                assert reply.status_code == 200 and "error" not in reply.json(), reply.text
                reads.append((route, reply.json()))

            def write(route):
                payload = json.loads(route.request.post_data)
                reply = backend.post("/api/vault/write", json=payload)
                writes.append((payload, reply))
                if hold_writes:
                    hold_writes.append((route, reply))
                else:
                    route.fulfill(status=reply.status_code, content_type="application/json", body=reply.text)

            page.route("**/api/vault/read?path=**", read)
            page.route("**/api/vault/write", write)
            page.goto("https://note-race.invalid/")
            page.add_script_tag(content="""
                window.EOS = {base: '', normPath: s => s,
                    fileName: s => s.split('/').pop(), apiFetch: (p, o) => fetch(p, o)};
                // Observe completion without replacing network responses or the
                // editor's callbacks. The next task runs after json's reactions.
                window.finishedReads = 0;
                const realFetch = window.fetch.bind(window);
                window.fetch = (...args) => realFetch(...args).then(response => {
                    if (String(args[0]).includes('/api/vault/read?')) {
                        const readJson = response.json.bind(response);
                        response.json = () => readJson().finally(() => {
                            setTimeout(() => ++window.finishedReads, 0);
                        });
                    }
                    return response;
                }, error => {
                    if (String(args[0]).includes('/api/vault/read?')) {
                        setTimeout(() => ++window.finishedReads, 0);
                    }
                    throw error;
                });
            """)
            page.add_script_tag(path=ROOT / "emptyos/web/static/eos-components.js")
            page.add_style_tag(path=ROOT / "emptyos/web/static/eos-components.css")
            page.evaluate("""() => {
                EOS_UI.backlinkBadges = () => {};
                EOS_UI.wikiLinkInput = () => {};
            }""")
            yield SimpleNamespace(page=page, backend=backend, note=note, reads=reads,
                                  writes=writes, hold_writes=hold_writes)
        finally:
            browser.close()


def _open(editor, count, path="Plan.md"):
    with editor.page.expect_request("**/api/vault/read?path=**"):
        editor.page.evaluate("path => EOS_UI.editNote(path)", path)
    # Pump the browser connection until the route handler has captured the body.
    editor.page.wait_for_timeout(0)
    assert len(editor.reads) == count


def _release(editor, index, completed, kind="ok"):
    route, body = editor.reads[index]
    if kind == "network_error":
        route.abort("failed")
    else:
        route.fulfill(content_type="application/json", body=json.dumps(
            {"error": "old read failed"} if kind == "json_error" else body))
    editor.page.wait_for_function("n => window.finishedReads === n", arg=completed)


def _peer_edit(editor):
    reply = editor.backend.post("/api/vault/write", json={
        "path": "Plan.md", "content": PEER,
        "base_sha256": hashlib.sha256(ORIGINAL.encode()).hexdigest(),
    })
    assert reply.status_code == 200 and reply.json().get("ok") is True, reply.text


@pytest.mark.parametrize("older_first", [True, False])
@pytest.mark.parametrize("close_between", [False, True])
def test_repeated_open_keeps_text_and_base_from_the_same_read(editor, older_first, close_between):
    _open(editor, 1)
    _peer_edit(editor)
    if close_between:
        editor.page.evaluate("EOS_UI.closeNote()")
    _open(editor, 2)
    if older_first:
        _release(editor, 0, 1)
        assert editor.page.evaluate("[EOS_UI._noteLoaded, EOS_UI._noteEditing, EOS_UI._noteBase]") == [False, False, None]
        _release(editor, 1, 2)
    else:
        _release(editor, 1, 1)
    editor.page.wait_for_function("EOS_UI._noteEditing")
    assert editor.page.locator("#eos-note-editor").input_value() == PEER
    mine = PEER + "- my edit\n"
    editor.page.locator("#eos-note-editor").fill(mine)
    if not older_first:
        _release(editor, 0, 2)
    assert editor.page.evaluate("EOS_UI._noteBase") == hashlib.sha256(PEER.encode()).hexdigest()
    assert editor.page.locator("#eos-note-editor").input_value() == mine
    editor.page.locator("#eos-note-footer button", has_text="Save").click()
    editor.page.wait_for_function("document.getElementById('eos-note-status').textContent === 'Saved'")
    assert len(editor.writes) == 1
    assert editor.writes[0][1].status_code == 200
    assert editor.note.read_text(encoding="utf-8") == mine


@pytest.mark.parametrize("kind", ["json_error", "network_error"])
def test_retired_read_errors_cannot_replace_the_current_view(editor, kind):
    _open(editor, 1)
    _peer_edit(editor)
    _open(editor, 2)
    _release(editor, 1, 1)
    before = editor.page.locator("#eos-note-view").inner_html()
    _release(editor, 0, 2, kind)
    assert editor.page.locator("#eos-note-view").inner_html() == before
    assert editor.page.locator("#eos-note-editor").input_value() == PEER


def test_close_retires_an_outstanding_read(editor):
    _open(editor, 1)
    editor.page.evaluate("EOS_UI.closeNote()")
    _release(editor, 0, 1)
    assert editor.page.evaluate("EOS_UI._noteLoaded") is False
    assert editor.page.locator("#eos-note-overlay").get_attribute("class") == "eos-note-overlay"


def test_save_reply_from_previous_open_cannot_rebase_the_current_editor(editor):
    _open(editor, 1)
    _release(editor, 0, 1)
    editor.hold_writes.append(True)
    editor.page.locator("#eos-note-editor").fill(ORIGINAL + "- saved earlier\n")
    with editor.page.expect_request("**/api/vault/write"):
        editor.page.evaluate("EOS_UI._saveNote()")
    editor.page.wait_for_timeout(0)
    assert len(editor.hold_writes) == 2
    route, reply = editor.hold_writes[1]
    saved_base = reply.json()["sha256"]
    peer = editor.backend.post("/api/vault/write", json={
        "path": "Plan.md", "content": PEER, "base_sha256": saved_base,
    })
    assert peer.status_code == 200 and peer.json().get("ok") is True, peer.text
    _open(editor, 2)
    _release(editor, 1, 2)
    mine = PEER + "- current draft\n"
    editor.page.locator("#eos-note-editor").fill(mine)
    route.fulfill(status=reply.status_code, content_type="application/json", body=reply.text)
    editor.page.wait_for_function("!EOS_UI._noteSaving['Plan.md']")
    assert editor.page.evaluate("EOS_UI._noteBase") == hashlib.sha256(PEER.encode()).hexdigest()
    assert editor.page.evaluate("EOS_UI._noteOriginal") == PEER
    assert editor.page.locator("#eos-note-editor").input_value() == mine
    assert editor.page.locator("#eos-note-status").inner_text() == ""


def test_pending_save_stays_per_path_when_opening_another_note(editor):
    seeded = editor.backend.post("/api/vault/write", json={"path": "Other.md", "content": "Other\n"})
    assert seeded.status_code == 200 and seeded.json().get("ok") is True, seeded.text
    _open(editor, 1)
    _release(editor, 0, 1)
    editor.hold_writes.append(True)
    editor.page.locator("#eos-note-editor").fill(ORIGINAL + "- first save\n")
    with editor.page.expect_request("**/api/vault/write"):
        editor.page.evaluate("EOS_UI._saveNote()")
    editor.page.wait_for_timeout(0)
    assert len(editor.hold_writes) == 2
    _open(editor, 2, "Other.md")
    _release(editor, 1, 2)
    editor.page.locator("#eos-note-editor").fill("Other edited\n")
    with editor.page.expect_request("**/api/vault/write"):
        editor.page.evaluate("EOS_UI._saveNote()")
    editor.page.wait_for_timeout(0)
    assert len(editor.hold_writes) == 3, "another note's save must remain independent"
    _open(editor, 3)
    _release(editor, 2, 3)
    current_base = editor.page.evaluate("EOS_UI._noteBase")
    mine = ORIGINAL + "- first save\n- current draft\n"
    editor.page.locator("#eos-note-editor").fill(mine)
    editor.page.evaluate("EOS_UI._saveNote()")
    assert editor.page.locator("#eos-note-status").inner_text().startswith("Still saving")
    assert len(editor.writes) == 2, "reopening must not bypass the pending save for Plan.md"
    for index, path in [(1, "Plan.md"), (2, "Other.md")]:
        route, reply = editor.hold_writes[index]
        route.fulfill(status=reply.status_code, content_type="application/json", body=reply.text)
        editor.page.wait_for_function("path => !EOS_UI._noteSaving[path]", arg=path)
    assert editor.page.evaluate("EOS_UI._noteBase") == current_base
    assert editor.page.locator("#eos-note-editor").input_value() == mine
    editor.hold_writes.clear()
    editor.page.locator("#eos-note-footer button", has_text="Save").click()
    editor.page.wait_for_function("document.getElementById('eos-note-status').textContent === 'Saved'")
    assert len(editor.writes) == 3 and editor.writes[-1][1].status_code == 200
    assert editor.note.read_text(encoding="utf-8") == mine
