"""Layout regressions found by the 2026-11-11 front-end review.

Each test measures rendered boxes, because every one of these defects was
valid CSS that only showed on screen: a nav tool under the account button, a
label wider than its button, a title crushed to one letter per line.

Where a defect depends on content (which apps are nav quick links, which
journal templates exist, which projects carry badges), the test puts its own
content on the page, so it reads the same on any install.

Requires the daemon (static files only, so no restart is needed after an edit).
"""

import pytest

PHONE = {"width": 390, "height": 844}
DESKTOP = {"width": 1280, "height": 800}

# Visible boxes for a selector, as plain dicts.
RECTS = """(sel) => [...document.querySelectorAll(sel)].map(el => {
  const r = el.getBoundingClientRect();
  return {t: (el.textContent || '').trim().slice(0, 16), cls: String(el.className), id: el.id,
          x: r.x, y: r.y, r: r.right, b: r.bottom};
}).filter(o => o.r - o.x > 0 && o.b - o.y > 0)"""


def _gallery_day(photos=0, videos=0, complete=True):
    """A /media-gallery/api/day answer, every field the live route sends."""
    return {"date": "2026-11-30", "photos": photos, "videos": videos, "complete": complete}


def _overlaps(rows):
    out = []
    for i, a in enumerate(rows):
        for c in rows[i + 1:]:
            if a["x"] < c["r"] - 1 and c["x"] < a["r"] - 1 and a["y"] < c["b"] - 1 and c["y"] < a["b"] - 1:
                out.append((a["cls"] or a["t"], c["cls"] or c["t"]))
    return out


def _open(page, base_url, app, viewport=None, ready="body > nav.nav .nav-more"):
    if viewport:
        page.set_viewport_size(viewport)
    # about:blank first: a same-document navigation would keep old CSS.
    page.goto("about:blank")
    page.goto(f"{base_url}/{app}/")
    page.wait_for_selector(ready, state="attached", timeout=15000)
    return page


@pytest.mark.interactive
class TestPhoneNav:
    def _nav(self, page, base_url):
        _open(page, base_url, "task", PHONE)
        # The crumb is drawn on the async /api/apps pass; let the nav settle.
        page.wait_for_selector(".nav-crumb-name", timeout=8000)
        page.wait_for_timeout(800)

    def test_nav_row_fits_and_names_the_app_once(self, page, base_url):
        self._nav(page, base_url)
        # A quick link for the current app, whether or not this install lists
        # one: on a phone the crumb names the app and the link must not show.
        page.evaluate(
            """() => { const nav = document.querySelector('body > nav.nav');
                const a = document.createElement('a'); a.href = '/task/'; a.className = 'current';
                a.id = 't-dup'; a.textContent = 'Tasks';
                nav.insertBefore(a, nav.querySelector('.nav-spacer')); }"""
        )
        rows = page.evaluate(RECTS, "body > nav.nav > *")
        classes = " ".join(r["cls"] for r in rows)
        for needed in ("nav-home", "nav-crumb", "nav-search-btn", "nav-more"):
            assert needed in classes, f"{needed} not visible in the phone nav: {classes}"
        assert not [r for r in rows if r["id"] == "t-dup"], "the current app's link shows beside its crumb"
        assert not _overlaps(rows), _overlaps(rows)
        assert all(r["x"] >= -1 and r["r"] <= PHONE["width"] + 1 for r in rows), rows

    def test_only_the_theme_button_gives_way_and_a_long_name_still_fits(self, page, base_url):
        """Presentation mode has no other entry point on a phone, so its button
        stays; the theme button (Settings lists the themes) is the one hidden.
        A long app name must shorten rather than push a tool off the row."""
        self._nav(page, base_url)
        assert page.evaluate("getComputedStyle(document.querySelector('.nav-theme')).display") == "none"
        page.evaluate(
            "document.querySelector('.nav-crumb-name').textContent = 'An app with a very long name indeed'"
        )
        rows = page.evaluate(RECTS, "body > nav.nav > *")
        classes = " ".join(r["cls"] for r in rows)
        for needed in ("nav-home", "nav-crumb", "nav-search-btn", "nav-presenting", "nav-more"):
            assert needed in classes, f"{needed} not visible in the phone nav: {classes}"
        assert not _overlaps(rows), _overlaps(rows)
        assert all(r["x"] >= -1 and r["r"] <= PHONE["width"] + 1 for r in rows), rows


@pytest.mark.interactive
class TestJournalControls:
    @pytest.mark.parametrize("viewport", [PHONE, DESKTOP])
    def test_today_label_fits_its_button(self, page, base_url, viewport):
        _open(page, base_url, "journal", viewport, ready=".btn-today")
        fit = page.evaluate(
            "() => { const e = document.querySelector('.btn-today');"
            " return [e.scrollWidth, e.clientWidth, e.textContent.trim()]; }"
        )
        assert fit[2] == "Today" and fit[0] <= fit[1], fit
        rows = page.evaluate(RECTS, ".date-nav button")
        assert len(rows) == 3 and not _overlaps(rows), rows

    def test_phone_footer_actions_sit_in_rows(self, page, base_url):
        # The page's own template fetch must land first, or it overwrites the
        # chips below. Waited on by URL: the page keeps other requests open.
        with page.expect_response(lambda r: "/journal/api/templates" in r.url, timeout=20000):
            _open(page, base_url, "journal", PHONE, ready="#submit-btn")
        page.wait_for_timeout(300)  # the handler that paints the fetched chips
        # The test's own chips, one with a name far wider than the screen.
        page.evaluate(
            """() => { const w = document.getElementById('tpl-chips'); w.innerHTML = '';
                ['Morning', 'Evening', 'Weekly', 'A very long template name '.repeat(4)].forEach(n => {
                    const c = document.createElement('button'); c.className = 'tpl-chip'; c.textContent = n;
                    w.appendChild(c); }); }"""
        )
        assert page.evaluate("document.documentElement.scrollWidth") <= PHONE["width"], "a long chip widened the page"
        rows = page.evaluate(RECTS, ".entry-footer button")
        assert len(rows) == 6, rows  # 4 chips + Log activity + Submit
        assert not _overlaps(rows), _overlaps(rows)
        assert all(r["x"] >= 0 and r["r"] <= PHONE["width"] + 1 for r in rows), rows
        chips = page.evaluate(RECTS, "#tpl-chips .tpl-chip")
        short = [c for c in chips if c["t"] in ("Morning", "Evening", "Weekly")]
        assert len(short) == 3 and len({round(c["y"]) for c in short}) == 1, f"short chips not side by side: {short}"
        # Submit at the footer's right edge.
        foot = page.evaluate(RECTS, ".entry-footer")[0]
        submit = page.evaluate(RECTS, "#submit-btn")[0]
        assert abs(foot["r"] - submit["r"]) <= 2, (foot, submit)

    def test_phone_composer_comes_before_the_history(self, page, base_url):
        """Review item 8 (2026-11-30): the write box started two-thirds down a
        phone screen, under the day's gallery and a 10-row heatmap."""
        page.route("**/media-gallery/api/day*", lambda r: r.fulfill(json=_gallery_day(photos=3, videos=1)))
        page.route("**/media-gallery/api/references*", lambda r: r.fulfill(json={"items": []}))
        _open(page, base_url, "journal", PHONE, ready="#heatmap")
        page.wait_for_selector("#gallery-day:not([hidden])", timeout=15000)
        submit = page.evaluate(RECTS, "#submit-btn")[0]
        # Tappable, not just on screen: nothing fixed (the FAB stack) sits on it.
        hit = page.evaluate(
            "([x, y]) => { const e = document.elementFromPoint(x, y); return e && e.closest('#submit-btn') !== null; }",
            [(submit["x"] + submit["r"]) / 2, (submit["y"] + submit["b"]) / 2])
        assert hit, f"Submit is covered or off the first screen: {submit}"
        for later in ("#gallery-day", ".heatmap-wrap"):
            box = page.evaluate(RECTS, later)[0]
            assert box["y"] > submit["b"], (later, box, submit)

    # Shapes copied from live /media-gallery/api/day and /api/references answers.
    @pytest.mark.parametrize("day,refs,shown", [
        (_gallery_day(), [], False),
        (_gallery_day(photos=2), [], True),
        (_gallery_day(), [{"media_id": "m1", "status": "ok", "item": {"filename": "a.jpg"}}], True),
        (_gallery_day(complete=False), [], True),  # still indexing: 0 may not be final
    ], ids=["empty", "photos", "linked-only", "indexing"])
    def test_gallery_card_only_when_the_day_has_media(self, page, base_url, day, refs, shown):
        page.route("**/media-gallery/api/day*", lambda r: r.fulfill(json=day))
        page.route("**/media-gallery/api/references*", lambda r: r.fulfill(json={"items": refs}))
        _open(page, base_url, "journal", PHONE, ready="#entry-text")
        # The card's markup is written before its hidden flag is decided, so
        # this waits for the decision itself, in both directions.
        page.wait_for_function("document.getElementById('gallery-day').innerHTML !== ''", timeout=20000)
        assert page.locator("#gallery-day").is_visible() is shown
        if day["photos"]:
            assert "2 photos" in page.locator("#gallery-day").inner_text()


@pytest.mark.interactive
class TestPortalPhoneComposer:
    def test_modes_sit_on_one_row_and_send_is_right_aligned(self, page, base_url):
        # Send drops under the mode row only when the row is too wide (the CSS
        # is flex-wrap), and how wide depends on which modes this install
        # shows. So the pin is what must hold either way: nothing overlaps,
        # nothing leaves the screen, the modes share a row, Send is at the
        # right edge.
        _open(page, base_url, "portal", PHONE, ready="#hero-send")
        page.wait_for_timeout(800)
        rows = page.evaluate(RECTS, ".portal-composer-actions button")
        modes = [r for r in rows if "portal-bk" in r["cls"]]
        send = [r for r in rows if r["id"] == "hero-send"]
        assert len(modes) >= 2 and len(send) == 1, rows
        assert not _overlaps(rows), _overlaps(rows)
        assert all(r["x"] >= 0 and r["r"] <= PHONE["width"] + 1 for r in rows), rows
        assert len({round(m["y"]) for m in modes}) == 1, f"mode switch wrapped: {modes}"
        box = page.evaluate(RECTS, ".portal-composer-actions")[0]
        assert abs(box["r"] - send[0]["r"]) <= 2, (box, send)

    def test_sidebar_toggle_clears_the_nav(self, page, base_url):
        _open(page, base_url, "portal", PHONE, ready="#hero-send")
        page.wait_for_timeout(800)
        both = page.evaluate(RECTS, "#portal-sidebar-toggle, body > nav.nav")
        assert len(both) == 2 and not _overlaps(both), both


@pytest.mark.interactive
class TestHubTourButton:
    def test_phone_tour_button_is_a_small_named_icon(self, page, base_url):
        _open(page, base_url, "hub", PHONE, ready="#hub-tour-btn")
        # hub.js hides the button for a returning user; show it to measure it.
        got = page.evaluate(
            """() => { const b = document.getElementById('hub-tour-btn'); b.style.display = 'flex';
                const r = b.getBoundingClientRect();
                const l = b.querySelector('.hub-tour-label').getBoundingClientRect();
                return [r.width, r.height, l.width, l.height]; }"""
        )
        assert got[0] == 44 and got[1] == 44, got  # the phone tap-target floor, no wider
        assert got[2] <= 1 and got[3] <= 1, got
        assert page.get_by_role("button", name="Take the tour", exact=True).count() == 1


@pytest.mark.interactive
class TestPhoneStatStrip:
    """On a list page the stat tiles are one side-scrolling row on a phone
    rather than a grid several rows tall."""

    BUILD = """() => {
        const host = document.createElement('div');
        host.id = 't-strip'; host.className = 'eos-stat-cards--strip';
        document.body.appendChild(host);
        EOS_UI.statCards('t-strip', ['Projects', 'Active', 'Overdue', 'Stale 30d+', 'No tasks', 'Health']
            .map((l, i) => ({label: l, value: 10 + i})));
        const cards = [...host.querySelectorAll('.eos-stat-card')].map(c => c.getBoundingClientRect());
        const out = {display: getComputedStyle(host).display, n: cards.length,
                     rows: new Set(cards.map(c => Math.round(c.top))).size,
                     minH: Math.min(...cards.map(c => c.height)), hostH: host.getBoundingClientRect().height,
                     scrolls: host.scrollWidth > host.clientWidth,
                     docW: document.documentElement.scrollWidth};
        host.remove();
        return out;
    }"""

    def test_strip_is_one_row_on_phone_and_a_grid_on_desktop(self, page, base_url):
        _open(page, base_url, "task", PHONE)
        page.wait_for_function("() => window.EOS_UI && !!EOS_UI.statCards", timeout=8000)
        phone = page.evaluate(self.BUILD)
        assert phone["n"] == 6 and phone["display"] == "flex" and phone["rows"] == 1, phone
        assert phone["scrolls"] and phone["docW"] <= PHONE["width"], phone  # scrolls inside, not the page
        assert phone["minH"] >= 44 and phone["hostH"] <= 72, phone  # tap floor; one compact row
        page.set_viewport_size(DESKTOP)
        desk = page.evaluate(self.BUILD)
        assert desk["display"] == "grid" and not desk["scrolls"], desk

    @pytest.mark.parametrize("app,sel", [("task", "#stats"), ("projects", "#stats-row")])
    def test_list_pages_use_the_strip(self, page, base_url, app, sel):
        _open(page, base_url, app, PHONE, ready=f"{sel} .eos-stat-card")
        got = page.evaluate(
            "(sel) => { const e = document.querySelector(sel); const r = e.getBoundingClientRect();"
            " return [getComputedStyle(e).display, r.height, e.querySelectorAll('.eos-stat-card').length]; }",
            sel,
        )
        assert got[0] == "flex" and got[2] >= 2 and got[1] <= 80, got

    @pytest.mark.parametrize("bar_id", ["area-bar", "category-bar"])
    def test_projects_filter_bar_is_one_row(self, page, base_url, bar_id):
        _open(page, base_url, "projects", PHONE, ready=f"#{bar_id}")
        # After the page's own render (the board or its empty state is in
        # #main-view), which hides an empty bar and would replace these chips;
        # then shown and filled by the test.
        page.wait_for_function("document.querySelector('#main-view').children.length > 0", timeout=20000)
        got = page.evaluate(
            """(id) => { const bar = document.getElementById(id); bar.innerHTML = '';
                bar.style.display = 'flex';
                for (let i = 0; i < 20; i++) { const c = document.createElement('button');
                    c.className = 'pj-chip'; c.textContent = 'category ' + i; bar.appendChild(c); }
                const tops = new Set([...bar.children].map(c => Math.round(c.getBoundingClientRect().top)));
                const clipped = [...bar.children].filter(c => c.scrollWidth > c.clientWidth + 1).length;
                return {rows: tops.size, scrolls: bar.scrollWidth > bar.clientWidth, clipped,
                        docW: document.documentElement.scrollWidth}; }""",
            bar_id,
        )
        # One row that scrolls inside itself; no chip squeezed below its label.
        assert got["rows"] == 1 and got["scrolls"] and got["clipped"] == 0, got
        assert got["docW"] <= PHONE["width"], got


@pytest.mark.interactive
class TestEntityCardHead:
    CARD = """(o) => {
        const host = document.createElement('div');
        host.style.cssText = 'position:absolute;left:0;top:0;width:' + o.w + 'px';
        host.innerHTML = EOS_UI.entityCard({title: o.title, subtitle: o.subtitle || '',
                                            badges: o.badges.map(l => ({label: l}))});
        document.body.appendChild(host);
        const head = host.querySelector('.eec-head').getBoundingClientRect();
        const t = host.querySelector('.eec-title').getBoundingClientRect();
        const b = host.querySelector('.eec-badges').getBoundingClientRect();
        const out = {headW: head.width, titleW: t.width, badgesBelow: b.top >= t.bottom - 1,
                     badgesLeft: b.left - head.left, badgesRightGap: head.right - b.right,
                     n: host.querySelectorAll('.eos-badge').length};
        host.remove();
        return out;
    }"""

    def _card(self, page, **o):
        return page.evaluate(self.CARD, o)

    def test_badges_never_crush_the_title(self, page, base_url):
        """Two badges on a 194px card left the title 5px wide. Built here, so
        it does not depend on which projects exist."""
        _open(page, base_url, "projects", DESKTOP)
        page.wait_for_function("() => window.EOS_UI && !!EOS_UI.entityCard", timeout=8000)
        long_title = dict(title="emptyos development", badges=["area home", "development"])
        narrow = self._card(page, w=194, **long_title)
        assert narrow["n"] == 2, narrow
        # Badges on their own row, starting at the left; the title has the full row.
        assert narrow["badgesBelow"] and narrow["badgesLeft"] <= 1, narrow
        assert narrow["titleW"] >= narrow["headW"] - 1, narrow
        # Room for both: badges stay beside the title, at the right.
        wide = self._card(page, w=600, **long_title)
        assert not wide["badgesBelow"] and wide["badgesRightGap"] <= 1, wide
        # Where the badges leave the title its floor, nothing wraps, whatever
        # the title's or subtitle's length (a content-sized basis wrapped these).
        for case in (
            dict(w=260, title="CV", badges=["high"]),
            dict(w=260, title="CV", subtitle="a subtitle well past the card's width, as a path is", badges=["high"]),
            dict(w=358, title="a title long enough to need two lines on any phone-width card", badges=["high"]),
        ):
            got = self._card(page, **case)
            assert not got["badgesBelow"] and got["badgesRightGap"] <= 1, (case, got)
