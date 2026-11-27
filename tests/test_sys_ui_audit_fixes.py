"""Rendered regressions for the medium findings of the 2026-11-28 UI audit.

Each defect was valid markup or CSS that only showed on screen (a name cut to
three letters, an input with no label, a status told by colour alone, a page
wider than the phone), so each test measures the rendered page. Where a result
depends on content, the test supplies its own (a synthetic month grid, domain
list or long row), so it reads the same on any install. The Git tests are the
exception: they read this daemon's changed-file list and skip when it is empty.

Requires the daemon; the files under test are static, so no restart is needed.
"""
from __future__ import annotations

import pytest

PHONE = {"width": 375, "height": 812}


def _open(page, base_url, app, ready, viewport=None):
    if viewport:
        page.set_viewport_size(viewport)
    page.goto("about:blank")
    page.goto(f"{base_url}/{app}/")
    page.wait_for_selector(ready, state="attached", timeout=15000)
    page.wait_for_timeout(600)
    return page


@pytest.mark.interactive
class TestPhoneNavName:
    def test_an_eight_letter_app_name_is_not_cut(self, page, base_url):
        """At 375px the crumb had ~26px, so 'Calendar' showed as 'Cal…'."""
        _open(page, base_url, "calendar", ".nav-crumb-name", PHONE)
        fit = page.evaluate("""() => {
            const e = document.querySelector('.nav-crumb-name');
            e.textContent = 'Calendar';
            return [e.scrollWidth, e.clientWidth];
        }""")
        assert fit[1] > 0, "crumb name not rendered"
        assert fit[0] <= fit[1], f"'Calendar' is cut in the phone nav: {fit[0]}px of text in {fit[1]}px"

    def test_home_keeps_an_accessible_name_without_its_word(self, page, base_url):
        _open(page, base_url, "calendar", "a.nav-home", PHONE)
        home = page.evaluate("""() => {
            const a = document.querySelector('a.nav-home');
            const w = a.querySelector('.nav-home-label');
            return {label: a.getAttribute('aria-label'),
                    wordShown: !!w && getComputedStyle(w).display !== 'none'};
        }""")
        assert home["label"] == "Home"
        assert not home["wordShown"], "the word 'Home' still takes room on a phone"

    def test_desktop_still_shows_the_word_home(self, page, base_url):
        _open(page, base_url, "calendar", "a.nav-home", {"width": 1280, "height": 800})
        shown = page.evaluate("""() => { const w = document.querySelector('a.nav-home .nav-home-label');
            return !!w && getComputedStyle(w).display !== 'none' && w.getBoundingClientRect().width > 0; }""")
        assert shown, "the Home link lost its word on desktop"


@pytest.mark.interactive
class TestSettingsInputs:
    def test_every_text_input_has_a_label_and_reads_as_a_field(self, page, base_url):
        """Settings rows drew their label as a plain div, so no input had an
        accessible name, and an empty one was a bare underline."""
        _open(page, base_url, "settings", ".setting-row input.s-input")
        rows = page.evaluate("""() => Array.from(document.querySelectorAll('.setting-row input.s-input'))
            .map(i => ({id: i.id, labels: i.labels ? i.labels.length : 0,
                        labelText: i.labels && i.labels[0] ? i.labels[0].textContent.trim() : '',
                        empty: !i.value, placeholder: i.getAttribute('placeholder') || ''}))""")
        assert len(rows) >= 3, f"expected the settings inputs, found {len(rows)}"
        unlabeled = [r["id"] for r in rows if not r["labels"] or not r["labelText"]]
        assert not unlabeled, f"inputs with no <label for>: {unlabeled}"
        bare = [r["id"] for r in rows if r["empty"] and not r["placeholder"]]
        assert not bare, f"empty inputs with no placeholder: {bare}"

    def test_every_label_points_at_a_real_control(self, page, base_url):
        """A <label for> naming a div or a missing id is invalid and labels
        nothing; the theme picker and gallery rows had one (review 2026-11-28)."""
        _open(page, base_url, "settings", ".setting-row input.s-input")
        bad = page.evaluate("""() => Array.from(document.querySelectorAll('label.setting-label[for]'))
            .filter(l => !l.control).map(l => l.getAttribute('for'))""")
        n = page.evaluate("document.querySelectorAll('label.setting-label[for]').length")
        assert n >= 10, f"expected the settings rows' labels, found {n}"
        assert not bad, f"labels whose for= names no form control: {bad}"

    def test_a_stored_zero_is_shown_not_blank(self, page, base_url):
        """`val || ''` drew a number setting of 0 as an empty field."""
        _open(page, base_url, "settings", ".setting-row input.s-input")
        shown = page.evaluate("""() => {
            const s = {key: 'zz.test-zero', type: 'number', label: 'Zero'};
            currentValues['zz.test-zero'] = 0;
            const box = document.createElement('div'); box.innerHTML = renderControl(s);
            delete currentValues['zz.test-zero'];
            return box.querySelector('input').value;
        }""")
        assert shown == "0"


@pytest.mark.interactive
class TestMonthGridStatusWord:
    def test_default_cells_name_their_status(self, page, base_url):
        """monthGrid's default cell drew only coloured dots (list-card-density
        rule). Rendered on the calendar page with its own cells."""
        _open(page, base_url, "calendar", "#cal-grid")
        cells = page.evaluate("""() => {
            const m = document.createElement('div'); document.body.appendChild(m);
            EOS_UI.monthGrid({mount: m, month: '2026-03', cells: [
                {date: '2026-03-03', items: [{label: 'pay rent', tone: 'overdue'}, {label: 'x', tone: 'done'}]},
                {date: '2026-03-04', items: [{label: 'call', tone: 'today'}]},
                {date: '2026-03-05', items: [{label: 'a', tone: 'done'}, {label: 'b', tone: 'done'}]},
                {date: '2026-03-06', items: [{label: 'plain'}]},
                {date: '2026-03-09', items: [{label: 'shipped', tone: 'done'}, {label: 'open'}]},
                {date: '2026-03-10', items: [{label: 'a'}, {label: 'b'}, {label: 'c'}, {label: 'd'},
                                            {label: 'e', tone: 'overdue'}]},
            ]});
            const word = d => { const c = m.querySelector('[data-date="' + d + '"]');
                const w = c && c.querySelector('.eos-mg-tone-word'); return w ? w.textContent : null; };
            const tips = Array.from(m.querySelectorAll('[data-date="2026-03-03"] .eos-mg-dot')).map(d => d.getAttribute('title'));
            const out = {o: word('2026-03-03'), t: word('2026-03-04'), d: word('2026-03-05'),
                         p: word('2026-03-06'), mixed: word('2026-03-09'), fifth: word('2026-03-10'), tips,
                         found: !!m.querySelector('[data-date="2026-03-03"]')};
            m.remove(); return out;
        }""")
        assert cells["found"], "monthGrid cells carry no data-date to address"
        assert cells["o"] == "overdue"
        assert cells["t"] == "today"
        assert cells["d"] == "done"
        assert cells["p"] is None, "a cell with no tone must not invent a status"
        assert cells["mixed"] is None, "'done' is only true when every item is done"
        assert cells["fifth"] == "overdue", "an overdue item past the 4 drawn dots must still be named"
        assert cells["tips"] == ["pay rent", "x"]


@pytest.mark.interactive
class TestStoreHidesWellbeing:
    DIMENSIONS = {"physical", "social", "intellectual", "emotional", "spiritual",
                  "environmental", "financial", "occupational"}

    def test_no_card_shows_a_wellbeing_dimension(self, page, base_url):
        """CLAUDE.md rule 16: the wheel is a rubric, never shown."""
        _open(page, base_url, "store", ".store-cap")
        chips = page.evaluate("() => Array.from(document.querySelectorAll('.store-cap')).map(e => e.textContent.trim().toLowerCase())")
        assert len(chips) >= 10, f"expected the app cards' chips, found {len(chips)}"
        shown = sorted(set(chips) & self.DIMENSIONS)
        assert not shown, f"Store cards show wellbeing dimensions: {shown}"


@pytest.mark.interactive
class TestGitSelectsNothing:
    def test_changed_files_start_unticked(self, page, base_url):
        """An untouched Commit used to be `git add -A` over a shared tree.
        Read-only: the test never commits."""
        _open(page, base_url, "git", "#status-file-list")
        page.wait_for_timeout(1500)
        state = page.evaluate("""() => ({
            boxes: Array.from(document.querySelectorAll('.status-file-check')).map(b => b.checked),
            all: document.getElementById('status-select-all').checked})""")
        if not state["boxes"]:
            pytest.skip("this daemon's repo has no changed files to list")
        assert not any(state["boxes"]), f"{sum(state['boxes'])} file(s) pre-ticked"
        assert state["all"] is False

    def test_commit_sends_only_the_ticked_paths(self, page, base_url):
        """The save route stages everything when it gets no paths, so Commit
        must refuse an empty selection and otherwise name its files. The save
        is intercepted, and every other POST under /git/api/ aborted, so the
        test can never commit."""
        sent, stray = [], []

        def _abort(route):
            stray.append(route.request.url)
            route.abort()

        def _save(route):
            sent.append(route.request.post_data_json)
            route.fulfill(status=200, content_type="application/json", body='{"result": "ok"}')

        page.route(lambda u: "/git/api/" in u, lambda r: _abort(r) if r.request.method == "POST" else r.continue_())
        page.route("**/git/api/save", _save)  # registered last, so tried first
        _open(page, base_url, "git", "#status-file-list")
        page.wait_for_timeout(1500)
        paths = page.evaluate("statusFiles.map(f => f.path)")
        if not paths:
            pytest.skip("this daemon's repo has no changed files to list")
        page.fill("#commit-msg", "PLAYWRIGHT-TEST- never sent")
        page.click("#btn-commit")
        page.wait_for_timeout(400)
        assert sent == [], f"Commit with nothing ticked sent a save: {sent}"
        page.locator(".status-file-check").first.check()
        page.click("#btn-commit")
        page.wait_for_timeout(600)
        assert len(sent) == 1, f"expected one save, got {sent}"
        assert sent[0].get("paths") == [paths[0]], sent[0]
        assert not stray, f"unexpected POSTs: {stray}"


@pytest.mark.interactive
class TestKbDomainCollapse:
    def test_only_the_largest_domains_show_until_expanded(self, page, base_url):
        """100+ chips pushed the note list below the fold on a real vault."""
        _open(page, base_url, "kb", "#domain-grid")
        r = page.evaluate("""() => {
            const doms = Array.from({length: 20}, (_, i) => ({domain: 'd' + String(i).padStart(2, '0'), total: i + 1}));
            const shown = kbVisibleDomains(doms, '', false).map(d => d.domain);
            const withActive = kbVisibleDomains(doms, 'd00', false).map(d => d.domain);
            const all = kbVisibleDomains(doms, '', true).length;
            return {limit: KB_DOMAIN_CHIP_LIMIT, shown, withActive, all};
        }""")
        assert len(r["shown"]) == r["limit"] == 12
        assert r["shown"] == sorted(r["shown"]), "collapsed chips must keep alphabetical order"
        assert "d19" in r["shown"] and "d00" not in r["shown"], "collapsed set must be the largest domains"
        assert "d00" in r["withActive"], "the active filter must stay visible when collapsed"
        assert r["all"] == 20

    def test_the_rendered_row_collapses_and_expands(self, page, base_url):
        """The helper above proves nothing unless the chip row uses it."""
        _open(page, base_url, "kb", "#domain-grid")
        r = page.evaluate("""() => {
            const saved = STATE.domains, savedF = STATE.filter.domain, savedX = STATE.domainsExpanded;
            STATE.domains = Array.from({length: 20}, (_, i) => ({domain: 'd' + String(i).padStart(2, '0'), total: i + 1}));
            STATE.filter.domain = ''; STATE.domainsExpanded = false;
            renderDomainChips();
            const g = document.getElementById('domain-grid');
            const count = () => g.querySelectorAll('.kb-domain-chip[data-domain]').length;
            const more = () => { const b = g.querySelector('.kb-domain-more'); return b ? b.textContent.trim() : null; };
            const collapsed = {n: count(), more: more()};
            g.querySelector('.kb-domain-more').click();
            const expanded = {n: count(), more: more()};
            g.querySelector('.kb-domain-more').click();
            const again = {n: count()};
            STATE.domains = saved; STATE.filter.domain = savedF; STATE.domainsExpanded = savedX;
            renderDomainChips();
            return {collapsed, expanded, again};
        }""")
        assert r["collapsed"] == {"n": 12, "more": "+8 more"}, r
        assert r["expanded"] == {"n": 20, "more": "Show fewer"}, r
        assert r["again"]["n"] == 12, r


LONG = "https://example.invalid/" + "x" * 160 + " " + "a-nudge-with-a-long-unbroken-word-" * 4

# Each page gets its own worst-case row, in the markup its renderer emits, so
# the test measures the CSS rather than whatever this install happens to hold.
OVERFLOW_ROWS = {
    "proactive": ("#log", '<div class="pro-log-row"><span class="when">Today 09:00</span>'
                          '<span class="txt">{t} <span class="reason">· deadline</span></span>'
                          '<span class="eos-badge eos-badge-neutral">daily-cap</span></div>'),
    "worklog-capture": ("body", '<div class="wc-chips"><span class="wc-chip">{t}</span></div>'),
}


@pytest.mark.interactive
class TestPhoneOverflow:
    @pytest.mark.parametrize("app", sorted(OVERFLOW_ROWS))
    def test_a_long_row_fits_a_phone(self, page, base_url, app):
        """proactive's history badges sat 38px past 375; worklog-capture's
        evidence chips (a long URL) 100px."""
        _open(page, base_url, app, "body > nav.nav", PHONE)
        page.wait_for_timeout(1200)
        host, row = OVERFLOW_ROWS[app]
        over = page.evaluate("""([host, html]) => {
            const h = document.querySelector(host); if (!h) return null;
            h.insertAdjacentHTML('afterbegin', html);
            return document.documentElement.scrollWidth - document.documentElement.clientWidth; }""",
                             [host, row.format(t=LONG)])
        assert over is not None, f"{host} not found on {app}"
        assert over <= 1, f"{app} scrolls sideways by {over}px at 375px with a long row"


# ── Low findings (same audit) ──────────────────────────────────────────────────

@pytest.mark.interactive
class TestTranslationUnavailable:
    def _zh(self, page, batch):
        langs = []
        def lang(route):
            langs.append(1)
            route.fulfill(json={"lang": "zh", "rtl": False, "languages": {}})
        page.route("**/api/i18n/lang", lang)
        page.route("**/api/i18n/batch", batch)
        return langs

    def test_a_failed_batch_says_the_english_is_a_fallback(self, page, base_url):
        langs = self._zh(page, lambda r: r.fulfill(json={"translations": {}, "unavailable": True}))
        _open(page, base_url, "task", "body > nav.nav", PHONE)
        notice = page.locator(".eos-i18n-notice")
        notice.first.wait_for(timeout=8000)
        assert notice.count() == 1, "one notice, not one per copy of the script"
        assert "翻译" in notice.inner_text()
        assert len(langs) == 1, f"the i18n script ran {len(langs)} times on one page"
        over = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
        assert over <= 1, f"the notice widens the phone page by {over}px"
        notice.get_by_role("button").click()
        assert page.locator(".eos-i18n-notice").count() == 0

    def test_a_network_failure_says_so_too(self, page, base_url):
        self._zh(page, lambda r: r.abort())
        _open(page, base_url, "task", "body > nav.nav")
        page.locator(".eos-i18n-notice").first.wait_for(timeout=8000)

    def test_a_working_batch_shows_no_notice(self, page, base_url):
        def ok(route):
            strings = route.request.post_data_json.get("strings", [])
            route.fulfill(json={"translations": {s: "译" + s for s in strings}, "unavailable": False})
        self._zh(page, ok)
        _open(page, base_url, "task", "body > nav.nav")
        page.wait_for_timeout(2500)
        assert page.locator(".eos-i18n-notice").count() == 0

    def test_a_refused_request_is_not_called_a_translation_failure(self, page, base_url):
        """A 4xx (a lapsed session, a refused body) is not the translator failing."""
        self._zh(page, lambda r: r.fulfill(status=401, json={"error": "unauthorized"}))
        _open(page, base_url, "task", "body > nav.nav")
        page.wait_for_timeout(2500)
        assert page.locator(".eos-i18n-notice").count() == 0

    def test_the_notice_goes_once_the_translator_is_back(self, page, base_url):
        state = {"up": False}
        def batch(route):
            strings = route.request.post_data_json.get("strings", [])
            if state["up"]:
                route.fulfill(json={"translations": {s: "译" + s for s in strings}, "unavailable": False})
            else:
                route.fulfill(json={"translations": {s: s for s in strings}, "unavailable": True})
        self._zh(page, batch)
        _open(page, base_url, "task", "body > nav.nav")
        page.locator(".eos-i18n-notice").first.wait_for(timeout=8000)
        state["up"] = True
        page.evaluate("document.body.insertAdjacentHTML('beforeend', '<p>Fresh text to translate</p>')")
        page.locator(".eos-i18n-notice").wait_for(state="detached", timeout=8000)


HUB_DIGEST = {
    "greeting": "Good evening",
    "next_move": {"title": "Call the plumber about the leak", "why": "it is overdue",
                  "action_href": "/task/", "action_label": "Open"},
    "now": [{"time": "18:00", "title": "Dinner with Sam"}],
    "today": {"overdue": 1, "due_today": 2, "journaled": False, "streak": 3,
              "tasks": ["Renew passport", "Pay rent"]},
}


# Same shape as /app-analytics/api/vault/recent (a bare list), with a made-up note.
RECENT_NOTES = [{"path": "10_Projects/garden-shed/garden-shed.md", "modified": 1795800000.0, "size": 512}]


@pytest.mark.interactive
class TestHubLanesRedact:
    def test_lane_titles_blur_and_counts_stay(self, page, base_url):
        posted = []
        # Registered first, so tried last: any other POST under these apps is
        # aborted and recorded rather than spending on a real model call.
        def refuse(route):
            if route.request.method == "POST":
                posted.append(route.request.url)
                return route.abort()
            return route.fallback()
        page.route("**/hub/api/**", refuse)
        page.route("**/app-analytics/api/**", refuse)
        page.route("**/hub/api/digest", lambda r: r.fulfill(json=HUB_DIGEST))
        page.route("**/hub/api/next-move", lambda r: r.fulfill(json={}))
        page.route("**/hub/api/panels", lambda r: r.fulfill(json={"blocks": []}))
        page.route("**/app-analytics/api/vault/recent*", lambda r: r.fulfill(json=RECENT_NOTES))
        page.goto("about:blank")
        page.goto(f"{base_url}/hub/?redact=1")
        page.wait_for_selector(".hub-today-task", timeout=15000)
        page.wait_for_selector(".hub-cont-name", timeout=15000)
        seen = page.evaluate("""() => {
            const look = e => { if (!e) return null; const c = getComputedStyle(e);
                const blur = (c.textShadow.match(/(\\d+(?:\\.\\d+)?)px\\s*$/) || [])[1];
                return {text: e.textContent, color: c.color, shadow: c.textShadow, blur: blur ? +blur : 0}; };
            const q = s => document.querySelector(s);
            return {redact: document.documentElement.classList.contains('eos-redact'),
                    next: look(q('.hub-next-title')), why: look(q('.hub-next-why .eos-redact-text')),
                    go: look(q('.hub-next-go')),
                    now: look(q('.hub-now-title')), task: look(q('.hub-today-task')),
                    cont: look(q('.hub-cont-name')),
                    contLinks: [...document.querySelectorAll('.hub-cont-item a')].map(look),
                    chip: look(q('.hub-chip-stat'))}; }""")
        assert seen["redact"]
        lanes = [("next", "Call the plumber"), ("why", "it is overdue"), ("go", "Open"),
                 ("now", "Dinner with Sam"), ("task", "Renew passport"), ("cont", "garden-shed")]
        lanes += [(f"cont-link-{i}", "") for i in range(len(seen["contLinks"]))]
        seen.update({f"cont-link-{i}": v for i, v in enumerate(seen["contLinks"])})
        # noteActions shows the name with its hyphens as spaces.
        assert any("garden shed" in (v or {}).get("text", "") for v in seen["contLinks"]), \
            f"the note actions did not render the name: {seen['contLinks']}"
        for key, text in lanes:
            got = seen[key]
            assert got and text in got["text"], f"{key} lane not rendered: {got}"
            assert got["color"] == "rgba(0, 0, 0, 0)", f"{key} is readable in presentation mode"
            assert "rgba(0, 0, 0, 0)" not in got["shadow"] and got["blur"] >= 4, \
                f"{key} is not blurred (a sharp or empty shadow): {got['shadow']}"
        assert seen["chip"]["color"] != "rgba(0, 0, 0, 0)", "counts stay readable"
        assert posted == [], f"unexpected POSTs: {posted}"


@pytest.mark.interactive
class TestAiOfflineBannerOnAPhone:
    TEXT = "no think provider is currently available"

    def _open(self, page, base_url, viewport):
        page.route("**/api/think-status", lambda r: r.fulfill(json={"available": False, "reason": self.TEXT}))
        _open(page, base_url, "task", "#eos-think-banner", viewport)
        return page.evaluate("""() => { const b = document.getElementById('eos-think-banner');
            const t = b.querySelector('.eos-think-banner-text'), lh = parseFloat(getComputedStyle(t).lineHeight);
            return {h: t.getBoundingClientRect().height, lh, clipped: t.scrollHeight > t.clientHeight + 1,
                    title: b.title, text: t.textContent}; }""")

    def test_two_lines_at_most_with_the_whole_text_in_its_title(self, page, base_url):
        b = self._open(page, base_url, PHONE)
        assert b["lh"] * 0.9 <= b["h"] <= 2 * b["lh"] + 1, f"banner text is {b['h']}px tall at {b['lh']}px a line"
        assert self.TEXT in b["title"] and b["title"] == b["text"]

    def test_desktop_shows_it_whole(self, page, base_url):
        b = self._open(page, base_url, {"width": 1280, "height": 800})
        assert not b["clipped"]


@pytest.mark.interactive
class TestMonthGridOnAPhone:
    @pytest.mark.parametrize("width", [375, 360])
    def test_the_calendar_month_fits(self, page, base_url, width):
        """The status word added to each cell pushed the grid 37px past a 375px phone."""
        _open(page, base_url, "calendar", ".eos-mg-grid", {"width": width, "height": 800})
        filled = page.evaluate("""() => { let n = 0; document.querySelectorAll('.eos-mg-cell').forEach((c, i) => {
            if (i % 3 === 0) { c.insertAdjacentHTML('beforeend',
                '<span class="eos-mg-tone-word tone-overdue">overdue</span>'); n++; } }); return n; }""")
        assert filled >= 10, f"only {filled} month cells to fill"
        over = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
        assert over <= 1, f"the month grid scrolls sideways by {over}px at {width}px"
