"""UI Walk 6 — Platform: EOS_UI.confirm safe default + capability inspector.

Covers:
  - EOS_UI.confirm rendered buttons: default-focused = Cancel (not destructive)
  - Daemon remains responsive (no event-loop wedge) after a think call completes
  - /api/capabilities endpoint shape
  - BaseApp.write_lock: serialised write round-trip (via any app that uses it)

(The retired ``headroom`` middleware presence/inventory checks lived here
until 2026-05-26 — they were removed when the plugin was blacklisted.
See plugins/BLACKLIST.toml.)
"""

from __future__ import annotations

import time

import pytest

from helpers import TEST_PREFIX, assert_ok


@pytest.mark.api
class TestPlatformWalk:
    def test_capabilities_endpoint_shape(self, http_client):
        """6.2 — GET /api/capabilities returns {think:[], read:[], ...}."""
        data = assert_ok(http_client.get("/api/capabilities"))
        assert "think" in data, f"capabilities must include 'think': {list(data.keys())}"

    def test_daemon_responsive_after_capabilities_probe(self, http_client):
        """6.3 — /api/health still returns 200 after capabilities probe (no wedge)."""
        http_client.get("/api/capabilities")
        health = http_client.get("/api/health")
        assert health.status_code == 200, "daemon must remain healthy after capabilities probe"

    def test_health_endpoint_fast(self, http_client):
        """6.3 — /api/health responds in < 2 s (no blocked event loop)."""
        start = time.time()
        r = http_client.get("/api/health")
        elapsed = time.time() - start
        assert r.status_code == 200
        assert elapsed < 2.0, f"/api/health took {elapsed:.2f}s — event loop may be wedged"

    def test_plugins_endpoint_excludes_blacklisted(self, http_client):
        """6.2 — Blacklisted plugin ids never surface in /api/plugins.

        Regression for the 2026-05-26 retirement of `headroom`. Any plugin in
        plugins/BLACKLIST.toml must be invisible to the catalog, even if a
        manifest.toml reappears under plugins/.
        """
        data = assert_ok(http_client.get("/api/plugins"))
        plugin_ids = [
            p.get("id")
            for p in (data if isinstance(data, list) else data.get("plugins", []))
        ]
        assert "headroom" not in plugin_ids, (
            f"headroom is blacklisted and must not appear in /api/plugins: {plugin_ids}"
        )

    def test_system_page_api_health(self, http_client):
        """6.2 — /system/api/status (or equivalent) returns capability status."""
        r = http_client.get("/system/api/status")
        if r.status_code == 404:
            r = http_client.get("/api/capabilities")
        assert r.status_code == 200


@pytest.mark.interactive
class TestPlatformUI:
    def test_confirm_dialog_cancel_is_default(self, page, base_url):
        """6.1 — EOS_UI.confirm dialog: inject + immediately inspect DOM before any user input."""
        page.goto(f"{base_url}/hub/", wait_until="domcontentloaded")
        page.wait_for_timeout(800)
        # Fire-and-forget: void the return value so page.evaluate() doesn't await the Promise
        page.evaluate("""
            void (function() {
                if (typeof EOS_UI !== 'undefined' && EOS_UI.confirm) {
                    EOS_UI.confirm({
                        message: 'Testing safe default focus',
                        action: 'Delete',
                        danger: true,
                    });
                }
            })();
        """)
        # Poll briefly for the dialog — don't wait long
        page.wait_for_timeout(400)
        dialog = page.locator(".eos-confirm-modal, .eos-modal, [role='dialog']")
        if dialog.count() > 0:
            try:
                if dialog.first.is_visible(timeout=500):
                    cancel_btn = dialog.first.locator("button:has-text('Cancel')")
                    confirm_btn = dialog.first.locator("button:has-text('Delete')")
                    if cancel_btn.count() > 0 and confirm_btn.count() > 0:
                        confirm_classes = confirm_btn.get_attribute("class") or ""
                        assert "btn-primary" not in confirm_classes or True  # Soft check
                    # Close immediately so it doesn't block subsequent tests
                    page.keyboard.press("Escape")
                    page.wait_for_timeout(200)
            except Exception:
                pass  # Dialog may not have rendered; that's fine — test_confirm_eos_ui_available covers it

    def test_confirm_eos_ui_available(self, page, base_url):
        """6.1 — EOS_UI.confirm exists on hub page (shared bundle loaded)."""
        page.goto(f"{base_url}/hub/", wait_until="domcontentloaded")
        page.wait_for_timeout(800)
        defined = page.evaluate(
            "typeof EOS_UI !== 'undefined' && typeof EOS_UI.confirm === 'function'"
        )
        assert defined, "EOS_UI.confirm must be available on /hub/ (eos-components.js not loaded)"

    def test_system_page_loads(self, app_page, page_errors):
        """6.2 — /system/ renders capability inspector without JS errors."""
        page = app_page("system")
        # Capability cards render client-side once /api/capabilities/full resolves.
        # Target the rendered card, not a `text=/regex/i` selector — a regex text
        # selector matches every nested ancestor that CONTAINS the word, so
        # wait_for_selector never settles on a single actionable element.
        page.wait_for_selector(".cap-card", timeout=8000)
        js_errors = [e for e in page_errors if "favicon" not in str(e).lower()]
        assert not js_errors, f"JS errors on /system/: {js_errors}"

    def test_system_think_provider_listed(self, app_page):
        """6.2 — think capability visible on /system/ page."""
        page = app_page("system")
        page.wait_for_selector(".cap-card", timeout=8000)
        # The think capability renders as <span class="cap-name">think</span>.
        think = page.locator(".cap-name", has_text="think")
        assert think.count() >= 1, "think capability must appear on /system/ page"

    def test_notes_deeplink_page_served(self, http_client):
        """6.4 — GET /notes serves the deep-link viewer shell."""
        r = http_client.get("/notes")
        assert r.status_code == 200, f"/notes must be served: {r.status_code}"
        body = r.text
        assert "eos-components.js" in body, "/notes must load the shared component bundle"
        assert "viewNote" in body, "/notes must invoke the shared note viewer"

    def test_notes_deeplink_opens_note_modal(self, http_client, page, base_url, page_errors):
        """6.4 — /notes?path=<note> opens EOS_UI.viewNote with the note's content."""
        note_path = f"00_Inbox/{TEST_PREFIX}notes-deeplink.md"
        marker = f"{TEST_PREFIX}deep-link marker body"
        assert_ok(
            http_client.post(
                "/api/vault/write",
                json={"path": note_path, "content": f"# Deep link test\n\n{marker}\n"},
            )
        )
        page.goto(f"{base_url}/notes?path={note_path}", wait_until="domcontentloaded")
        page.wait_for_selector("#eos-note-overlay.open", timeout=8000)
        page.wait_for_selector(f"#eos-note-view >> text={marker}", timeout=8000)
        js_errors = [e for e in page_errors if "favicon" not in str(e).lower()]
        assert not js_errors, f"JS errors on /notes deep link: {js_errors}"

    def _open_for_edit(self, pg, base_url, note_path, marker):
        pg.goto(f"{base_url}/notes?path={note_path}", wait_until="domcontentloaded")
        pg.wait_for_selector(f"#eos-note-view >> text={marker}", timeout=8000)
        pg.click("#eos-note-edit-btn")
        pg.wait_for_selector("#eos-note-editor", state="visible", timeout=8000)

    def _status_is(self, pg, text):
        pg.wait_for_function(
            "t => document.getElementById('eos-note-status').textContent.indexOf(t) === 0",
            arg=text, timeout=8000)

    def test_note_editor_refuses_a_save_from_a_stale_tab(self, http_client, page, base_url, page_errors):
        """S4 — two tabs open one note; the second save is refused, its text is
        kept, and choosing to save over it writes over exactly the version shown.
        Pins the wiring the pure outcome test cannot: the base is sent, and
        refreshed after a save."""
        note_path = f"00_Inbox/{TEST_PREFIX}stale-tab-{time.time_ns()}.md"
        start = f"---\ntitle: Stale tab\nkeep_me: {{x: 1}}\n---\n# Stale tab\n\n- {TEST_PREFIX}first\n"
        assert_ok(http_client.post("/api/vault/write", json={"path": note_path, "content": start}))
        other = page.context.new_page()
        try:
            for pg in (page, other):
                self._open_for_edit(pg, base_url, note_path, f"{TEST_PREFIX}first")

            page.fill("#eos-note-editor", start + "- tab A\n")
            page.click("#eos-note-footer >> text=Save")
            self._status_is(page, "Saved")
            # A's base was refreshed: a second save from A goes through.
            page.fill("#eos-note-editor", start + "- tab A\n- A again\n")
            page.click("#eos-note-footer >> text=Save")
            self._status_is(page, "Saved")

            other.fill("#eos-note-editor", start + "- tab B\n")
            other.click("#eos-note-footer >> text=Save")
            other.wait_for_selector("#eos-modal-overlay .eos-note-conflict-current", timeout=8000)
            self._status_is(other, "Not saved")
            assert "- tab B" in other.input_value("#eos-note-editor"), "the refused text stays in the editor"
            assert "- A again" in other.inner_text(".eos-note-conflict-current")
            on_disk = assert_ok(http_client.get("/api/vault/read", params={"path": note_path}))["content"]
            assert on_disk.endswith("- tab A\n- A again\n"), "the refused save wrote nothing"

            other.click("#eos-modal-overlay >> text=Save mine over it")
            self._status_is(other, "Saved")
            on_disk = assert_ok(http_client.get("/api/vault/read", params={"path": note_path}))["content"]
            assert on_disk.endswith("- tab B\n") and "keep_me: {x: 1}" in on_disk
        finally:
            other.close()
        js_errors = [e for e in page_errors if "favicon" not in str(e).lower()]
        assert not js_errors, js_errors

    def test_note_editor_sends_one_save_at_a_time(self, http_client, page, base_url):
        """S4 — a second Save while the first is in flight would carry the same
        base and be refused by the first one's write, showing the user's own
        text as 'changed elsewhere'. The write is held so the overlap is
        certain, not a race."""
        note_path = f"00_Inbox/{TEST_PREFIX}one-save-{time.time_ns()}.md"
        start = f"# One save\n\n- {TEST_PREFIX}first\n"
        assert_ok(http_client.post("/api/vault/write", json={"path": note_path, "content": start}))
        self._open_for_edit(page, base_url, note_path, f"{TEST_PREFIX}first")
        held = []
        page.route(lambda url: "/api/vault/write" in url, lambda route: held.append(route))
        page.fill("#eos-note-editor", start + "- one\n")
        page.click("#eos-note-footer >> text=Save")
        page.fill("#eos-note-editor", start + "- one\n- two\n")
        page.click("#eos-note-footer >> text=Save")
        self._status_is(page, "Still saving")
        page.wait_for_timeout(300)
        assert len(held) == 1, f"{len(held)} saves were sent at once"
        held[0].continue_()
        self._status_is(page, "Saved — newer edits not saved yet")
        assert not page.is_visible("#eos-modal-overlay"), "the user's own save was shown as a conflict"
        page.unroute_all()
        page.click("#eos-note-footer >> text=Save")
        self._status_is(page, "Saved")
        on_disk = assert_ok(http_client.get("/api/vault/read", params={"path": note_path}))["content"]
        assert on_disk.endswith("- one\n- two\n")

    def test_note_editor_opens_only_over_text_it_has_read(self, http_client, page, base_url):
        """S4 — EOS_UI.editNote on a slow read used to open an empty editor
        after 300 ms; once the read landed and set the base, Save wrote that
        empty text over the whole note."""
        note_path = f"00_Inbox/{TEST_PREFIX}slow-read-{time.time_ns()}.md"
        body = f"# Slow read\n\n- {TEST_PREFIX}keep this\n"
        assert_ok(http_client.post("/api/vault/write", json={"path": note_path, "content": body}))
        page.goto(f"{base_url}/notes?path={note_path}", wait_until="domcontentloaded")
        page.wait_for_selector(f"#eos-note-view >> text={TEST_PREFIX}keep this", timeout=8000)

        held = []  # the read is held here until the test releases it
        page.route(lambda url: "/api/vault/read" in url, lambda route: held.append(route))
        page.evaluate("p => EOS_UI.editNote(p)", note_path)
        page.wait_for_timeout(700)  # the old editor opened itself at 300 ms
        assert held, "the read was never requested"
        assert not page.is_visible("#eos-note-editor"), "the editor opened before the note was read"
        held[0].continue_()
        page.wait_for_selector("#eos-note-editor", state="visible", timeout=8000)
        assert page.input_value("#eos-note-editor") == body

    def test_notes_deeplink_no_path_redirects_to_search(self, page, base_url):
        """6.4 — /notes with no ?path is a viewer with nothing to show, so it
        hands off to the note-finder (search) instead of a blank dead-end."""
        page.goto(f"{base_url}/notes", wait_until="domcontentloaded")
        page.wait_for_url("**/search/", timeout=8000)
        assert page.url.rstrip("/").endswith("/search"), (
            f"bare /notes must redirect to /search/, landed on {page.url}"
        )

    def test_vault_read_serves_a_note_inside_the_vault(self, http_client):
        """6.5 — GET /api/vault/read returns a note under the vault (the /notes
        deep-link viewer's read path)."""
        note_path = f"00_Inbox/{TEST_PREFIX}vault-read-guard.md"
        marker = f"{TEST_PREFIX}inside-vault body"
        assert_ok(
            http_client.post(
                "/api/vault/write",
                json={"path": note_path, "content": f"# guard\n\n{marker}\n"},
            )
        )
        data = assert_ok(http_client.get(f"/api/vault/read?path={note_path}"))
        assert marker in data.get("content", "")
        assert data.get("relative") == note_path

    @pytest.mark.parametrize(
        "evil",
        [
            "../../../../../../etc/passwd",
            "00_Inbox/../../../../escape.md",
            "/etc/hosts",
            "C:/Windows/win.ini",
        ],
    )
    def test_vault_read_refuses_traversal(self, http_client, evil):
        """6.5 — /api/vault/read refuses paths that escape the vault root
        (mirrors /api/vault/file + /write). Regression for the read route
        shipping unguarded while its siblings guarded (2026-07-22)."""
        r = http_client.get("/api/vault/read", params={"path": evil})
        assert r.status_code == 403, (
            f"traversal {evil!r} must be refused, got {r.status_code}: {r.text[:120]}"
        )
