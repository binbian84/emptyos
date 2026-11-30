"""Quick's proofreading shows the IME's Chinese slip suggestions beside Harper's.

The page wiring in portal-ime.mjs, driven in a real browser: the desktop
shell's bridge is a stub on ``window.pywebview.api`` (only ``hide`` makes
``EOS.quickHost.bridge()`` answer), and Harper's worker is replaced by one
that finds nothing, so every suggestion on screen is a Chinese one and the
test needs neither the vendored Harper build nor the IME.
"""

from __future__ import annotations

import json

import pytest

TEXT = "结果：接地电阻的侧量结果正常。"
SLIP = {"start": 8, "end": 9, "original": "侧", "replacement": "测"}

# Answers each check with no English findings; `delay` holds the answer back.
WORKER = """
self.onmessage = ({ data }) => {
    setTimeout(() => self.postMessage({ id: data.id, findings: [] }), 50);
};
"""

BRIDGE = """(() => {
    const slip = %s;
    window.zh = { asked: [], marks: [], slow: false };
    let served = false;
    window.pywebview = { api: {
        hide: async () => ({ ok: true }),
        check_chinese: async text => {
            window.zh.asked.push(text);
            if (window.zh.slow) await new Promise(resolve => setTimeout(resolve, 2000));
            return text.includes('侧量') ? [slip] : [];
        },
        take_ime_selection: async () => window.zh.selection || null,
        apply_ime_selection: async () => ({ status: 'refused' }),
        start_live_ime_review: async () => ({ status: 'applied' }),
        stop_live_ime_review: async () => ({ ok: true }),
        next_live_ime_check: async () => {
            if (served) return { status: 'idle' };
            served = true;
            return { status: 'check', revision: 1, text: window.zh.selection.text };
        },
        answer_live_ime_check: async (generation, revision, marks) => {
            window.zh.marks.push({ revision, marks });
            return { ok: true };
        },
    } };
})();""" % json.dumps(SLIP, ensure_ascii=False)


@pytest.fixture
def quick(page, base_url):
    """The Quick page with the stub bridge and worker; spending POSTs aborted."""
    posts = []

    def abort_post(route):
        if route.request.method == "GET":
            return route.continue_()
        posts.append(route.request.url)
        return route.abort()

    page.route(f"{base_url}/**", abort_post)
    page.route("**/portal-ime-proofread-worker.mjs*",
               lambda route: route.fulfill(body=WORKER, content_type="text/javascript"))
    page.add_init_script(BRIDGE)
    page.goto(base_url + "/portal/?quick=1", wait_until="load", timeout=15000)
    page.wait_for_function("document.getElementById('ime-proofread-check') !== null")
    page.evaluate("window.dispatchEvent(new CustomEvent('eos:quick-shown', { detail: 1 }))")
    yield page
    assert posts == [], f"the page sent a request the test did not answer: {posts}"


def _open_proofread(page, selection: str = "no_selection"):
    detail = {"action": "proofread", "generation": 1, "selection": selection}
    page.evaluate("d => window.dispatchEvent(new CustomEvent('eos:ime-open', { detail: d }))", detail)


@pytest.mark.interactive
def test_a_chinese_slip_shows_in_the_review_panel(quick):
    _open_proofread(quick)
    quick.locator("#ime-proofread-input").fill(TEXT)
    quick.locator("#ime-proofread-check").click()
    reason = quick.locator("#ime-proofread-reason")
    reason.wait_for(state="visible", timeout=5000)
    assert "同音" in reason.inner_text()
    assert quick.locator("#ime-proofread-original").inner_text() == "侧"
    assert quick.locator("#ime-proofread-replacement").inner_text() == "测"
    assert quick.evaluate("window.zh.asked") == [TEXT]
    quick.locator("#ime-proofread-accept").click()
    quick.wait_for_function("document.getElementById('ime-proofread-preview').textContent.includes('测量')")


@pytest.mark.interactive
def test_an_answer_for_an_older_draft_is_not_shown_on_a_newer_one(quick):
    _open_proofread(quick)
    quick.evaluate("window.zh.slow = true")
    quick.locator("#ime-proofread-input").fill(TEXT)
    quick.locator("#ime-proofread-check").click()
    # Harper's answer for the first draft is in (its worker starts, then
    # answers in 50 ms); the Chinese one is still on its way (2 s). Edit now.
    quick.wait_for_timeout(1000)
    assert quick.evaluate("window.zh.asked.length") == 1
    quick.locator("#ime-proofread-edit").click()
    quick.evaluate("window.zh.slow = false")
    quick.locator("#ime-proofread-input").fill("结果：接地电阻的测量结果正常。")
    quick.locator("#ime-proofread-check").click()
    quick.wait_for_timeout(1800)   # past the slow answer
    assert quick.locator("#ime-proofread-finding").is_hidden(), "the old draft's slip leaked onto the new one"


@pytest.mark.interactive
def test_live_marks_carry_the_chinese_slip(quick):
    quick.evaluate(f"window.zh.selection = {{ text: {json.dumps(TEXT, ensure_ascii=False)},"
                   " can_apply: true, can_mark: true, can_live: true }")
    _open_proofread(quick, selection="")
    live = quick.locator("#ime-proofread-live")
    live.wait_for(state="visible", timeout=5000)
    quick.wait_for_function("!document.getElementById('ime-proofread-live').disabled", timeout=5000)
    live.click()
    quick.wait_for_function("window.zh.marks.length > 0", timeout=5000)
    assert quick.evaluate("window.zh.marks") == [{"revision": 1, "marks": [[8, 9]]}]
