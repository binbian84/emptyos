"""Reviewing a generated page by opening it (emptyos.sdk.media.html_review).

No browser and no daemon: a fake of the playwright plugin's public surface
answers navigate / eval / screenshot / page_errors, and each test says what the
page "showed". The real browser path is exercised against a sandbox daemon.

Why this exists: on 2026-11-22, 6 of the 68 stored viz artifacts opened blank
or threw, and every one had passed the source-level checks.
"""

from __future__ import annotations

import asyncio
import inspect
import time

import pytest

from emptyos.sdk.media import html_review
from emptyos.sdk.media.html_review import judge_html, review_html
from plugins.playwright import plugin as plugin_mod
from plugins.playwright.plugin import (
    CONFINED_CSP,
    CONFINED_INIT_SCRIPT,
    PAGE_EVENT_LIMIT,
    PlaywrightPlugin,
    is_local_file_url,
    note_navigation,
    record_page_event,
    same_document,
    still_the_page,
)

# ───────────────────────────── judge_html (pure) ─────────────────────────────


def test_a_clean_page_passes_with_no_findings():
    v = judge_html(frame_colours=[64, 64, 64])
    assert v.ok and v.hard == () and v.soft == ()
    assert v.metrics["reviewed"] is True and v.metrics["frames"] == 3


def test_an_uncaught_error_is_a_hard_finding_and_names_the_error():
    v = judge_html(page_errors=["TypeError: x is undefined"], frame_colours=[64])
    assert not v.ok
    assert v.hard == ("uncaught error: TypeError: x is undefined",)


def test_a_console_error_alone_does_not_fail_the_page():
    v = judge_html(console_errors=["Font not found: Archivo"], frame_colours=[64])
    assert v.ok and v.hard == ()
    assert v.soft == ("console error: Font not found: Archivo",)


def test_every_frame_flat_is_a_blank_page():
    v = judge_html(frame_colours=[1, 1, 1])
    assert not v.ok and "blank" in v.hard[0] and "all 3" in v.hard[0]


def test_two_colours_is_a_drawing_not_a_blank_page():
    """Text on a background. The boundary the threshold must not drift past."""
    assert judge_html(frame_colours=[2]).ok
    assert judge_html(frame_colours=[2, 2, 2]).ok


def test_an_animation_may_open_on_an_empty_stage():
    """Flat first frame, drawn later: not blank."""
    assert judge_html(frame_colours=[1, 40, 64]).ok


def test_one_flat_frame_from_a_static_page_is_blank():
    assert not judge_html(frame_colours=[1]).ok


def test_an_unmeasured_frame_skips_the_blank_check_and_says_so():
    """None means "could not measure" (no Pillow). It must not read as blank,
    and it must not read as checked either. The page was still opened."""
    v = judge_html(frame_colours=[None, None])
    assert v.ok and any("blank check skipped" in s for s in v.soft)
    assert v.metrics["reviewed"] is True


def test_a_flat_frame_beside_an_unmeasured_one_is_not_called_blank():
    v = judge_html(frame_colours=[1, None])
    assert v.ok and any("blank check skipped" in s for s in v.soft)


def test_no_frames_at_all_skips_the_blank_check():
    v = judge_html(frame_colours=[])
    assert v.ok and any("blank check skipped" in s for s in v.soft)


def test_a_load_failure_is_the_only_finding():
    v = judge_html(load_error="net::ERR_FILE_NOT_FOUND", page_errors=["ignored"])
    assert not v.ok and v.hard == ("the page did not load: net::ERR_FILE_NOT_FOUND",)


def test_unwatched_errors_are_flagged_not_trusted():
    v = judge_html(frame_colours=[64], watched=False)
    assert v.ok and any("not recorded" in s for s in v.soft)


def test_many_errors_are_capped_and_the_rest_counted():
    v = judge_html(page_errors=[f"e{i}" for i in range(9)], frame_colours=[64])
    assert len(v.hard) == html_review.FINDING_LIMIT + 1
    assert v.hard[-1] == "uncaught error: 4 more not shown"
    assert v.metrics["page_errors"] == 9


# ───────────────────────────── count_colours ─────────────────────────────────

GROUND = (13, 17, 23)


def _png(tmp_path, name, draw=None):
    Image = pytest.importorskip("PIL.Image")
    im = Image.new("RGB", (1280, 720), GROUND)
    if draw:
        draw(im)
    path = tmp_path / name
    im.save(path)
    return path


def test_a_flat_screenshot_has_one_colour(tmp_path):
    assert html_review.count_colours(_png(tmp_path, "flat.png")) == 1


def test_two_colours_are_counted_as_two(tmp_path):
    path = _png(tmp_path, "two.png", lambda im: im.paste((240, 240, 240), (100, 100, 600, 400)))
    assert html_review.count_colours(path) == 2


@pytest.mark.parametrize("name, draw", [
    # One pixel wide, every 40 px: a reduced copy that reads one pixel in 64
    # sees none of it. These are the pages most like a blank one.
    ("grid", lambda im: [im.paste((255, 255, 255), (x, 0, x + 1, 720)) for x in range(0, 1280, 40)]),
    ("axes", lambda im: (im.paste((255, 255, 255), (60, 40, 61, 680)),
                         im.paste((255, 255, 255), (60, 679, 1240, 680)))),
    ("dot", lambda im: im.paste((255, 255, 255), (637, 357, 641, 361))),
])
def test_a_hairline_drawing_is_not_flat(tmp_path, name, draw):
    assert html_review.count_colours(_png(tmp_path, f"{name}.png", draw)) == 2


def test_a_rich_screenshot_stops_counting_at_the_cap(tmp_path):
    def draw(im):
        for i in range(200):           # 200 distinct colours, well past the cap
            im.paste((i, 255 - i, 200), (i * 6, 100, i * 6 + 6, 600))
    assert html_review.count_colours(_png(tmp_path, "rich.png", draw)) == html_review.COLOUR_CAP


def test_count_colours_answers_none_for_a_file_it_cannot_read(tmp_path):
    pytest.importorskip("PIL.Image")
    bad = tmp_path / "bad.png"
    bad.write_bytes(b"not a png")
    assert html_review.count_colours(bad) is None


# ───────────────────────────── review_html (fake plugin) ─────────────────────


class FakePlugin:
    """The playwright plugin's public surface, answering from a script.

    Signatures are the real plugin's, keyword for keyword: a call the real
    plugin would reject with a TypeError must fail here too (the last test in
    this section holds the two together).
    """

    def __init__(self, *, available=True, duration_s=0.0, play=None, errors=(), console=(),
                 watched=True, errors_after_play=(), browser_error=None, page_error=None,
                 seek_error=None, hang_on_play=False, paint=None, blocked=(), confine_error=None, elsewhere=""):
        self._available = available
        self._duration_s = duration_s
        self._play = play
        self._errors = list(errors)
        self._errors_after_play = list(errors_after_play)
        self._console = list(console)
        self._watched = watched
        self._browser_error = browser_error
        self._page_error = page_error
        self._seek_error = seek_error
        self._hang_on_play = hang_on_play
        self._paint = paint
        self._blocked = list(blocked)
        self._confine_error = confine_error
        self._elsewhere = elsewhere
        self.log: list = []          # every call, in order
        self.closed: list = []

    @property
    def navigated(self):
        return [entry[1:] for entry in self.log if entry[0] == "navigate"]

    @property
    def shots(self):
        return [entry[1] for entry in self.log if entry[0] == "screenshot"]

    @property
    def seeks(self):
        return [entry[1] for entry in self.log if entry[0] == "seek"]

    async def available(self):
        if isinstance(self._available, Exception):
            raise self._available
        return self._available

    async def navigate(self, url, *, wait="load", context_id=None, timeout_s=None, viewport=None):
        self.log.append(("navigate", url, context_id, viewport))
        if url == "about:blank":
            if self._browser_error:
                raise self._browser_error
        elif self._page_error:
            raise self._page_error
        return {"url": url}

    async def confine_page(self, document_url, *, context_id=None):
        self.log.append(("confine", document_url, context_id))
        if self._confine_error:
            raise self._confine_error
        return {"ok": True}

    async def eval(self, expression, *, context_id=None):
        if "currentTime" in expression:
            if self._seek_error:
                raise self._seek_error
            self.log.append(("seek", expression))
            return {"value": None}
        if "SCENE_DURATION_MS" in expression:
            return {"value": 0}
        if expression == html_review._START_PLAYBACK_EXPR:
            self.log.append(("play",))
            if self._hang_on_play:
                await asyncio.Event().wait()
            self._errors += self._errors_after_play
            return {"value": self._play}
        return {"value": self._duration_s}

    async def screenshot(self, *, selector=None, full_page=False, context_id=None, path=None):
        self.log.append(("screenshot", path))
        if self._paint:
            self._paint(path, len(self.shots) - 1)
        return {"path": path}

    async def page_errors(self, *, context_id=None):
        self.log.append(("page_errors",))
        return {"watched": self._watched, "errors": list(self._errors), "console": list(self._console),
                "blocked": list(self._blocked), "elsewhere": self._elsewhere}

    async def close_context(self, context_id=None):
        self.closed.append(context_id)
        return {"ok": True}


@pytest.fixture
def colours(monkeypatch):
    """Script what each successive screenshot "contains"."""
    def script(values):
        queue = list(values)
        monkeypatch.setattr(html_review, "count_colours", lambda _path: queue.pop(0))
    return script


@pytest.fixture
def naps(monkeypatch):
    """Record every wait the reviewer asks for, without waiting."""
    asked: list = []
    real_sleep = asyncio.sleep

    async def fake_sleep(seconds):
        asked.append(seconds)
        await real_sleep(0)
    monkeypatch.setattr(html_review.asyncio, "sleep", fake_sleep)
    return asked


def _review(plugin, tmp_path, **kw):
    page = tmp_path / "scene.html"
    page.write_text("<!doctype html><html></html>", encoding="utf-8")
    kw.setdefault("settle_ms", 0)
    kw.setdefault("after_play_ms", 0)
    return asyncio.run(review_html(plugin, page, context_id="t", **kw))


def test_a_static_page_is_looked_at_once_at_the_stated_size(tmp_path, colours):
    colours([64])
    plugin = FakePlugin()
    v = _review(plugin, tmp_path)
    assert v.ok and len(plugin.shots) == 1 and plugin.seeks == []
    (blank, cid, viewport), (page, cid2, viewport2) = plugin.navigated
    assert blank == "about:blank" and viewport == "1280x720"
    assert page.startswith("file:") and page.endswith("scene.html") and viewport2 is None
    assert cid == cid2 and cid.startswith("t-") and plugin.closed == [cid]


def test_each_review_gets_its_own_browser_context(tmp_path, colours):
    """Two saves of one artifact must not share a page or each other's errors."""
    colours([64, 64])
    first, second = FakePlugin(), FakePlugin()
    _review(first, tmp_path)
    _review(second, tmp_path)
    assert first.closed[0] != second.closed[0]


def test_the_page_is_given_time_to_draw_before_the_first_look(tmp_path, colours, naps):
    colours([64])
    plugin = FakePlugin()
    _review(plugin, tmp_path, settle_ms=2500)
    assert naps == [2.5]
    kinds = [entry[0] for entry in plugin.log]
    assert kinds.index("screenshot") < kinds.index("play"), "the settled page is looked at before anything is clicked"


def test_an_animated_page_is_looked_at_in_its_middle_and_at_its_end(tmp_path, colours, naps):
    colours([1, 30, 64])
    plugin = FakePlugin(duration_s=4.0)
    v = _review(plugin, tmp_path, after_play_ms=1000)
    assert v.ok and len(plugin.shots) == 3 and naps == [0.0, 1.0]
    assert ["currentTime=2000.0" in s for s in plugin.seeks] == [True, False]
    assert "currentTime=4000.0" in plugin.seeks[1]


def test_a_very_long_animation_is_sampled_within_the_cap(tmp_path, colours):
    colours([64, 64, 64])
    plugin = FakePlugin(duration_s=600.0)
    _review(plugin, tmp_path, max_duration_s=30.0)
    assert "currentTime=15000.0" in plugin.seeks[0] and "currentTime=30000.0" in plugin.seeks[1]


def test_a_played_page_of_unknown_length_is_looked_at_again_after_a_wait(tmp_path, colours, naps):
    """A script-driven timeline: nothing to seek, so only time shows progress.
    Looking twice in the same instant would call a page that clears its stage
    on play blank."""
    colours([1, 64])
    plugin = FakePlugin(play="#play")
    v = _review(plugin, tmp_path, after_play_ms=1000)
    assert v.ok and len(plugin.shots) == 2 and plugin.seeks == [] and naps == [0.0, 1.0]
    kinds = [entry[0] for entry in plugin.log]
    assert kinds.index("play") < len(kinds) - 1 - kinds[::-1].index("screenshot")


def test_a_page_blank_every_time_it_is_looked_at_fails(tmp_path, colours):
    colours([1, 1, 1])
    v = _review(FakePlugin(duration_s=4.0), tmp_path)
    assert not v.ok and "blank" in v.hard[0] and "all 3" in v.hard[0]


def test_what_the_page_threw_reaches_the_verdict(tmp_path, colours):
    colours([64])
    v = _review(FakePlugin(errors=["Unexpected token 'var'"]), tmp_path)
    assert not v.ok and v.hard == ("uncaught error: Unexpected token 'var'",)


def test_an_error_thrown_when_the_page_is_played_is_caught_too(tmp_path, colours):
    colours([64, 64])
    plugin = FakePlugin(play="#play", errors_after_play=["play() blew up"])
    v = _review(plugin, tmp_path)
    assert not v.ok and v.hard == ("uncaught error: play() blew up",)
    assert plugin.log[-1] == ("page_errors",), "errors are read last"


def test_a_page_that_will_not_open_is_a_hard_finding_and_still_closes(tmp_path, colours):
    colours([])
    plugin = FakePlugin(page_error=RuntimeError("net::ERR_ABORTED " + "x" * 600))
    v = _review(plugin, tmp_path)
    assert not v.ok and v.metrics["reviewed"] is True
    assert v.hard[0].startswith("the page did not load: net::ERR_ABORTED")
    assert len(v.hard[0]) == len("the page did not load: ") + html_review.LOAD_ERROR_CHARS
    assert len(plugin.closed) == 1


def test_a_browser_that_will_not_start_is_not_blamed_on_the_page(tmp_path, colours):
    """The real plugin's available() is True whenever the package imports; a
    missing browser binary only shows when the first page is opened. That must
    not write "broken" on every artifact saved on such a machine."""
    colours([])
    plugin = FakePlugin(browser_error=RuntimeError("Executable doesn't exist at chrome.exe"))
    v = _review(plugin, tmp_path)
    assert v.ok and v.metrics == {"reviewed": False}
    assert "Executable doesn't exist" in v.soft[0]
    assert [n[0] for n in plugin.navigated] == ["about:blank"], "the page itself was never tried"


def test_no_plugin_is_a_pass_that_says_it_did_not_look(tmp_path):
    v = _review(None, tmp_path)
    assert v.ok and v.metrics == {"reviewed": False}
    # The reason must name the missing plugin, not a crash inside the probe.
    assert v.soft == ("not reviewed: the playwright plugin is not installed",)


def test_no_browser_is_a_pass_that_says_it_did_not_look(tmp_path):
    plugin = FakePlugin(available=False)
    v = _review(plugin, tmp_path)
    assert v.ok and v.metrics["reviewed"] is False and plugin.navigated == []


def test_a_probe_that_throws_is_not_reviewed_rather_than_an_exception(tmp_path):
    v = _review(FakePlugin(available=RuntimeError("no chromium")), tmp_path)
    assert v.ok and v.metrics["reviewed"] is False and "no chromium" in v.soft[0]


def test_a_review_that_breaks_midway_blames_itself_not_the_page(tmp_path, colours):
    """The seek failing is the reviewer's fault; calling the page broken for it
    would send a healthy artifact back to be regenerated."""
    colours([64])
    plugin = FakePlugin(duration_s=4.0, seek_error=RuntimeError("target closed"))
    v = _review(plugin, tmp_path)
    assert v.ok and v.metrics["reviewed"] is False
    assert "the review failed" in v.soft[0] and len(plugin.closed) == 1


def test_a_page_that_never_answers_ends_at_the_deadline_and_still_closes(tmp_path, colours):
    """A page stuck in a loop would otherwise hold the save that awaits it."""
    colours([64])
    plugin = FakePlugin(hang_on_play=True)
    started = time.monotonic()
    v = _review(plugin, tmp_path, deadline_s=0.2)
    assert time.monotonic() - started < 2, "the deadline passed in is the one that applies"
    assert v.ok and v.metrics == {"reviewed": False}
    assert v.soft == ("not reviewed: the review ran out of time after 0.2 s",)
    assert len(plugin.closed) == 1


def test_a_timeout_of_the_browsers_own_is_not_called_the_deadline(tmp_path, colours):
    colours([64])
    plugin = FakePlugin(duration_s=4.0, seek_error=TimeoutError("Timeout 30000ms exceeded"))
    v = _review(plugin, tmp_path, deadline_s=30)
    assert "the review failed: Timeout 30000ms exceeded" in v.soft[0]


def test_the_screenshots_are_removed_afterwards(tmp_path, colours, monkeypatch):
    colours([64])
    shots = tmp_path / "shots"
    shots.mkdir()
    monkeypatch.setattr(html_review.tempfile, "mkdtemp", lambda prefix="": str(shots))
    _review(FakePlugin(), tmp_path)
    assert not shots.exists()


def test_the_file_the_browser_wrote_is_the_file_that_is_measured(tmp_path):
    """Nothing scripted here: the fake paints real PNGs and the real counter
    reads them, so a path mismatch between the two shows as a missing frame."""
    Image = pytest.importorskip("PIL.Image")

    def paint(path, index):
        im = Image.new("RGB", (64, 36), GROUND)
        if index:                      # blank at first, drawn once played
            im.paste((255, 255, 255), (10, 10, 30, 20))
        im.save(path)

    v = _review(FakePlugin(duration_s=2.0, paint=paint), tmp_path)
    assert v.ok and v.metrics["frame_colours"] == [1, 2, 2]


def test_the_fake_accepts_only_what_the_real_plugin_accepts():
    for name in ("navigate", "confine_page", "eval", "screenshot", "page_errors", "close_context", "available"):
        real = inspect.signature(getattr(PlaywrightPlugin, name))
        fake = inspect.signature(getattr(FakePlugin, name))
        assert list(fake.parameters) == list(real.parameters), name


# ───────────────────────────── the plugin's page log ─────────────────────────


def test_page_events_are_kept_apart_by_kind_and_bounded():
    log: dict = {}
    for i in range(PAGE_EVENT_LIMIT + 10):
        record_page_event(log, "errors", f"boom {i}")
    record_page_event(log, "console", "x" * 900)
    assert len(log["errors"]) == PAGE_EVENT_LIMIT and log["errors"][0] == "boom 0"
    assert len(log["console"]) == 1 and len(log["console"][0]) == 500


class _FakePage:
    def __init__(self):
        self.handlers: dict = {}
        self.closed = False
        self.url = "about:blank"

    def on(self, event, handler):
        self.handlers[event] = handler

    def is_closed(self):
        return self.closed

    async def close(self):
        self.closed = True


class _FakeContext:
    def __init__(self):
        self.pages: list = []

    def set_default_timeout(self, ms):
        pass

    async def new_page(self):
        self.pages.append(_FakePage())
        return self.pages[-1]

    async def close(self):
        pass


class _FakeBrowser:
    async def new_context(self, **kwargs):
        return _FakeContext()

    async def close(self):
        pass


class _Msg:
    def __init__(self, type_, text):
        self.type, self.text = type_, text


def _plugin():
    """The real plugin class over a fake browser: no kernel, no Chromium."""
    plugin = PlaywrightPlugin(None, {})
    plugin._browser = _FakeBrowser()
    return plugin


def test_a_page_the_plugin_opens_is_watched_from_the_start():
    """Through _get_page, the way every caller reaches a page: the listeners
    must be on before the first navigation, or a load error is never seen."""
    async def run():
        plugin = _plugin()
        page = await plugin._get_page("c1")
        page.handlers["pageerror"](ValueError("bad thing"))
        page.handlers["console"](_Msg("error", "red line"))
        page.handlers["console"](_Msg("log", "chatter"))
        return await plugin.page_errors(context_id="c1")
    assert asyncio.run(run()) == {
        "watched": True, "errors": ["bad thing"], "console": ["red line"], "blocked": [], "elsewhere": ""}


def test_a_context_that_never_opened_a_page_is_not_watched():
    seen = asyncio.run(_plugin().page_errors(context_id="never"))
    assert seen == {"watched": False, "errors": [], "console": [], "blocked": [], "elsewhere": ""}


def test_closing_a_context_drops_its_log():
    async def run():
        plugin = _plugin()
        page = await plugin._get_page("c1")
        page.handlers["pageerror"](ValueError("old"))
        await plugin.close_context("c1")
        return plugin._page_events, await plugin.page_errors(context_id="c1")
    events, seen = asyncio.run(run())
    assert events == {} and seen["watched"] is False


def test_disconnecting_drops_every_log():
    async def run():
        plugin = _plugin()
        await plugin._get_page("c1")
        await plugin._get_page("c2")
        await plugin.disconnect()
        return plugin._page_events
    assert asyncio.run(run()) == {}


def test_a_reopened_context_starts_a_fresh_log():
    async def run():
        plugin = _plugin()
        first = await plugin._get_page("c1")
        first.handlers["pageerror"](ValueError("old"))
        first.closed = True
        await plugin._get_page("c1")
        return await plugin.page_errors(context_id="c1")
    assert asyncio.run(run())["errors"] == []


# ───────────────────────────── the page runs confined ────────────────────────
#
# The page under review is code nobody has read. These pin how the review and
# the plugin set confinement up. Whether a confined browser can in fact reach
# this machine is a question only a real browser answers
# (tests/test_unit_browser_confinement.py); the proxy that refuses is tested
# in tests/test_unit_confine_proxy.py.


def test_the_context_is_confined_before_anything_is_opened(tmp_path, colours):
    colours([64])
    plugin = FakePlugin()
    _review(plugin, tmp_path)
    steps = [entry for entry in plugin.log if entry[0] in ("navigate", "confine")]
    assert [s[0] for s in steps] == ["confine", "navigate", "navigate"]
    (_, document, confined_cid), (_, blank, cid, _), (_, page, page_cid, _) = steps
    assert blank == "about:blank" and document == page and confined_cid == cid == page_cid


def test_a_browser_that_cannot_be_confined_opens_nothing(tmp_path, colours):
    colours([])
    plugin = FakePlugin(confine_error=RuntimeError("no proxy for you"))
    v = _review(plugin, tmp_path)
    assert v.ok and v.metrics == {"reviewed": False} and "no proxy for you" in v.soft[0]
    assert plugin.navigated == [] and len(plugin.closed) == 1


def test_a_refused_request_is_reported_and_does_not_fail_the_page(tmp_path, colours):
    colours([64])
    v = _review(FakePlugin(blocked=["not a public web address: 127.0.0.1:9000"]), tmp_path)
    assert v.ok and v.metrics["blocked_requests"] == 1
    assert v.soft == ("blocked request: not a public web address: 127.0.0.1:9000",)


DOC = "file:///C:/vault/viz/a1/scene.html"


def test_the_page_is_itself_however_the_browser_spells_its_path():
    typed = "file:///D:/My%20Notes/viz/%E5%9B%BE/scene.html"
    assert same_document("file:///d:/My Notes/viz/图/scene.html#top", typed)
    assert not same_document("file:///D:/My%20Notes/viz/%E5%9B%BE/other.html", typed)
    assert not same_document("https://cdn.example/A.html", "https://cdn.example/a.html"), "only file paths ignore case"
    assert same_document("https://cdn.example/a.html#part-2", "https://cdn.example/a.html")


def test_the_same_path_on_another_machine_or_with_a_query_is_not_the_page():
    assert not same_document("file://evil.example/C:/vault/viz/a1/scene.html", DOC)
    assert not same_document(DOC + "?x=1", DOC)
    assert same_document("file://NAS/share/scene.html", "file://nas/share/Scene.html")


@pytest.mark.parametrize(("url", "local"), [
    ("file:///C:/x.html", True), ("FILE:///C:/x.html", True), ("file://nas/share/x", True),
    ("http://cdn.example/file:", False), ("blob:null/1", False), ("data:text/html,file:", False), ("", False),
])
def test_which_addresses_are_read_from_this_machines_disk(url, local):
    assert is_local_file_url(url) is local


class _Request:
    def __init__(self, url):
        self.url = url


class _Route:
    """Records what was done with one request."""

    def __init__(self, url, *, fulfil_error=None):
        self.request = _Request(url)
        self._fulfil_error = fulfil_error
        self.done: list = []

    async def fulfill(self, **kwargs):
        if self._fulfil_error:
            raise self._fulfil_error
        self.done.append(("fulfill", kwargs))

    async def continue_(self):
        self.done.append(("continue",))

    async def abort(self, code):
        self.done.append(("abort", code))


class _ConfinableContext(_FakeContext):
    def __init__(self, steps):
        super().__init__()
        self.steps = steps
        self.init_scripts: list = []
        self.routes: list = []
        self.closed = False

    async def add_init_script(self, script):
        self.steps.append("init script")
        self.init_scripts.append(script)

    async def route(self, matcher, handler):
        self.steps.append("file route")
        self.routes.append((matcher, handler))

    async def new_page(self):
        self.steps.append("page")
        return await super().new_page()

    async def close(self):
        self.closed = True


class _ConfinableBrowser:
    def __init__(self, *, context_error=None):
        self.steps: list = []
        self.options: list = []
        self.contexts: list = []
        self._context_error = context_error

    async def new_context(self, **kwargs):
        self.options.append(kwargs)
        if self._context_error:
            raise self._context_error
        self.contexts.append(_ConfinableContext(self.steps))
        return self.contexts[-1]

    async def close(self):
        pass


class _FakeProxy:
    made: list = []

    def __init__(self, *, on_refuse=None):
        self.on_refuse, self.closed, self.port = on_refuse, False, 0
        _FakeProxy.made.append(self)

    async def start(self):
        self.port = 40000 + len(_FakeProxy.made)
        return self.port

    async def close(self):
        self.closed = True


@pytest.fixture
def proxies(monkeypatch):
    _FakeProxy.made = []
    monkeypatch.setattr(plugin_mod, "ConfineProxy", _FakeProxy)
    return _FakeProxy.made


def _confining_plugin(browser):
    plugin = _plugin()
    plugin._browser = browser
    plugin._viewport = lambda: None
    return plugin


def _confined(tmp_path, proxies, body=b"<!doctype html><title>x</title>"):
    """A plugin with one confined context, its fake browser, and the page file."""
    page = tmp_path / "vault 图" / "scene.html"
    page.parent.mkdir(exist_ok=True)
    page.write_bytes(body)
    browser = _ConfinableBrowser()
    plugin = _confining_plugin(browser)
    asyncio.run(plugin.confine_page(page.as_uri(), context_id="c1"))
    return plugin, browser, page


def test_a_confined_context_is_born_behind_its_own_proxy_and_shaped_before_it_has_a_page(tmp_path, proxies):
    plugin, browser, _page = _confined(tmp_path, proxies)
    (proxy,) = proxies
    # The bypass value is what stops Chromium sending loopback past the proxy.
    assert browser.options == [{"proxy": {"server": f"http://127.0.0.1:{proxy.port}", "bypass": "<-loopback>"}}]
    assert browser.steps == ["init script", "file route", "page"]
    (context,) = browser.contexts
    assert context.init_scripts == [CONFINED_INIT_SCRIPT]
    for name in ("RTCPeerConnection", "webkitRTCPeerConnection", "WebTransport"):
        assert f"'{name}'" in CONFINED_INIT_SCRIPT
    (matcher, _handler), = context.routes
    assert matcher is is_local_file_url
    assert plugin._proxies == {"c1": proxy} and not proxy.closed
    assert plugin._confined == {"c1": {"document": _page.as_uri(), "arrived": False, "left_for": ""}}
    assert "framenavigated" in plugin._pages["c1"].handlers


def test_what_the_proxy_refuses_is_listed_for_the_context(tmp_path, proxies):
    plugin, _browser, _page = _confined(tmp_path, proxies)
    proxies[0].on_refuse("not a public web address", "127.0.0.1:9000")
    assert asyncio.run(plugin.page_errors(context_id="c1"))["blocked"] == ["not a public web address: 127.0.0.1:9000"]


def test_the_page_is_read_from_disk_and_delivered_in_the_apps_sandbox(tmp_path, proxies):
    _plugin_, browser, page = _confined(tmp_path, proxies, b"<!doctype html><title>mine</title>")
    (_matcher, on_file), = browser.contexts[0].routes
    # The browser's own spelling of the address: lower-case drive, a fragment.
    spelt = page.as_uri().replace("file:///C:", "file:///c:") + "#top"
    route = _Route(spelt)
    asyncio.run(on_file(route))
    assert CONFINED_CSP == "sandbox allow-scripts"
    assert route.done == [("fulfill", {
        "status": 200,
        "headers": {"content-type": "text/html", "content-security-policy": "sandbox allow-scripts"},
        "body": b"<!doctype html><title>mine</title>",
    })]


def test_no_other_local_file_is_served_and_the_refusal_is_listed(tmp_path, proxies):
    plugin, browser, page = _confined(tmp_path, proxies)
    (_matcher, on_file), = browser.contexts[0].routes
    other = (page.parent / "secret.txt").as_uri()
    elsewhere = "file://evil.example" + page.as_uri()[len("file://"):]
    for url in (other, elsewhere, page.as_uri() + "?x=1"):
        route = _Route(url)
        asyncio.run(on_file(route))
        assert route.done == [("abort", "blockedbyclient")], url
    assert asyncio.run(plugin.page_errors(context_id="c1"))["blocked"] == [
        f"another local file: {other}", f"another local file: {elsewhere}",
        f"another local file: {page.as_uri()}?x=1"]


def test_a_page_that_cannot_be_delivered_with_its_policy_is_not_delivered(tmp_path, proxies):
    plugin, browser, page = _confined(tmp_path, proxies)
    (_matcher, on_file), = browser.contexts[0].routes
    page.unlink()
    gone = _Route(page.as_uri())
    asyncio.run(on_file(gone))
    broken = _Route(page.as_uri(), fulfil_error=RuntimeError("route is gone"))
    asyncio.run(on_file(broken))
    assert gone.done == [("abort", "failed")] and broken.done == [("abort", "failed")]
    assert asyncio.run(plugin.page_errors(context_id="c1"))["blocked"] == []


@pytest.mark.parametrize("url", ["https://cdn.example/scene.html", "about:blank", "data:text/html,<p>x", "scene.html"])
def test_only_a_local_file_can_be_confined(proxies, url):
    browser = _ConfinableBrowser()
    with pytest.raises(ValueError, match="local file"):
        asyncio.run(_confining_plugin(browser).confine_page(url, context_id="c1"))
    assert browser.options == [] and proxies == []


def test_a_context_that_already_exists_cannot_be_confined_afterwards(tmp_path, proxies):
    """A page may already have run in it, behind no proxy."""
    async def run():
        browser = _ConfinableBrowser()
        plugin = _confining_plugin(browser)
        await plugin._get_page("c1")
        with pytest.raises(RuntimeError, match="already exists"):
            await plugin.confine_page(DOC, context_id="c1")
        return browser, plugin
    browser, plugin = asyncio.run(run())
    assert browser.options == [{}] and browser.steps == ["page"], "the open context was left as it was"
    assert proxies[0].closed and plugin._proxies == {}


def test_a_context_that_cannot_be_made_leaves_no_proxy_listening(proxies):
    plugin = _confining_plugin(_ConfinableBrowser(context_error=RuntimeError("browser is gone")))
    with pytest.raises(RuntimeError, match="browser is gone"):
        asyncio.run(plugin.confine_page(DOC, context_id="c1"))
    assert proxies[0].closed and plugin._proxies == {} and plugin._contexts == {}


def test_a_context_that_cannot_be_shaped_is_closed_not_kept(proxies):
    class _Unshapeable(_ConfinableBrowser):
        async def new_context(self, **kwargs):
            context = await super().new_context(**kwargs)

            async def refuse(_matcher, _handler):
                raise RuntimeError("no routing")
            context.route = refuse
            return context

    browser = _Unshapeable()
    plugin = _confining_plugin(browser)
    with pytest.raises(RuntimeError, match="no routing"):
        asyncio.run(plugin.confine_page(DOC, context_id="c1"))
    assert browser.contexts[0].closed and "page" not in browser.steps
    assert plugin._contexts == {} and plugin._pages == {} and proxies[0].closed


def test_closing_the_context_or_the_plugin_stops_its_proxy(tmp_path, proxies):
    plugin, _browser, _page = _confined(tmp_path, proxies)
    asyncio.run(plugin.close_context("c1"))
    assert proxies[0].closed and plugin._proxies == {} and plugin._confined == {}

    plugin, _browser, _page = _confined(tmp_path, proxies)
    asyncio.run(plugin.disconnect())
    assert proxies[1].closed and plugin._proxies == {} and plugin._confined == {}


class _NavFrame:
    def __init__(self, url, parent=None):
        self.url, self.parent_frame = url, parent


def test_a_confined_page_that_has_left_its_document_is_reported(tmp_path, proxies):
    """The fallback, for a page the navigation listener was not on: where it is now."""
    plugin, _browser, page = _confined(tmp_path, proxies)
    where = lambda: asyncio.run(plugin.page_errors(context_id="c1"))["elsewhere"]  # noqa: E731
    assert where() == "", "a page not yet opened has gone nowhere"
    plugin._pages["c1"].url = page.as_uri().replace("file:///C:", "file:///c:") + "?slide=2#top"
    assert where() == "", "its own document, as the browser spells it, with a query it gave itself"
    for gone in ("https://cdn.example/other.html", "blob:null/1f0c", "chrome-error://chromewebdata/"):
        plugin._pages["c1"].url = gone
        assert where() == gone


def test_a_page_that_left_and_came_back_is_still_reported(tmp_path, proxies):
    plugin, _browser, page = _confined(tmp_path, proxies)
    navigated = plugin._pages["c1"].handlers["framenavigated"]
    where = lambda: asyncio.run(plugin.page_errors(context_id="c1"))["elsewhere"]  # noqa: E731
    doc = page.as_uri()
    for url in ("about:blank", doc, doc + "?slide=2", doc + "#x"):
        plugin._pages["c1"].url = url
        navigated(_NavFrame(url))
        assert where() == "", url
    navigated(_NavFrame("https://cdn.example/inside-a-frame.html", parent=_NavFrame(doc)))
    assert where() == "", "a frame inside the page is not the window"
    navigated(_NavFrame("https://cdn.example/away.html"))
    navigated(_NavFrame("https://cdn.example/further.html"))
    navigated(_NavFrame(doc))
    plugin._pages["c1"].url = doc
    assert where() == "https://cdn.example/away.html", "the first place it went, though it is back now"


def test_going_blank_after_arriving_is_leaving_and_starting_blank_is_not():
    state = {"document": DOC, "arrived": False, "left_for": ""}
    note_navigation(state, _NavFrame("about:blank"))
    assert state == {"document": DOC, "arrived": False, "left_for": ""}
    note_navigation(state, _NavFrame(DOC))
    note_navigation(state, _NavFrame("about:blank"))
    assert state == {"document": DOC, "arrived": True, "left_for": "about:blank"}


def test_the_fallback_calls_a_blank_window_elsewhere_only_once_the_page_had_arrived(tmp_path, proxies):
    plugin, _browser, _page = _confined(tmp_path, proxies)
    where = lambda: asyncio.run(plugin.page_errors(context_id="c1"))["elsewhere"]  # noqa: E731
    plugin._pages["c1"].url = "about:blank"
    assert where() == ""
    plugin._confined["c1"]["arrived"] = True
    assert where() == "about:blank"
    plugin._pages["c1"].url = "about:srcdoc"
    assert where() == "about:srcdoc"


@pytest.mark.parametrize(("url", "still"), [
    (DOC, True), (DOC + "?slide=2", True), (DOC + "?a=1#b", True), (DOC + "#x", True),
    (DOC.replace("scene.html", "other.html"), False), ("file://evil.example/C:/vault/viz/a1/scene.html", False),
    ("https://cdn.example/scene.html", False), ("about:blank", False),
])
def test_a_page_may_rewrite_its_own_query_without_leaving(url, still):
    assert still_the_page(url, DOC) is still


def test_an_unconfined_page_is_never_called_elsewhere():
    async def run():
        plugin = _plugin()
        page = await plugin._get_page("c1")
        page.url = "https://cdn.example/anything"
        return (await plugin.page_errors(context_id="c1"))["elsewhere"]
    assert asyncio.run(run()) == ""


def test_a_page_that_left_for_another_address_fails_the_review(tmp_path, colours):
    """The frames looked at are then some other page's."""
    colours([64])
    v = _review(FakePlugin(elsewhere="https://cdn.example/other.html?" + "x" * 600), tmp_path)
    assert not v.ok and v.hard[0].startswith("the page left for another address: https://cdn.example/other.html?")
    assert len(v.hard[0]) == len("the page left for another address: ") + html_review.LOAD_ERROR_CHARS


@pytest.mark.parametrize("source", ["https://cdn.example/scene.html", "file:///C:/vault/scene.html", "file://nas/share/x.html"])
def test_only_a_path_is_reviewed_never_an_address(source, colours):
    colours([])
    plugin = FakePlugin()
    v = asyncio.run(review_html(plugin, source, settle_ms=0))
    assert v.ok and v.metrics == {"reviewed": False} and "only a local file" in v.soft[0]
    assert plugin.log == [] and plugin.closed == []


def test_what_was_blocked_survives_the_page_being_reopened():
    async def run():
        plugin = _plugin()
        first = await plugin._get_page("c1")
        plugin._note_blocked("c1", "not a public web address", "127.0.0.1:9000")
        first.handlers["pageerror"](ValueError("old"))
        first.closed = True
        await plugin._get_page("c1")
        return await plugin.page_errors(context_id="c1")
    seen = asyncio.run(run())
    assert seen["blocked"] == ["not a public web address: 127.0.0.1:9000"] and seen["errors"] == []


def test_a_refusal_after_the_context_closed_does_not_bring_its_log_back():
    async def run():
        plugin = _plugin()
        await plugin._get_page("c1")
        await plugin.close_context("c1")
        plugin._note_blocked("c1", "not a public web address", "127.0.0.1:9000")
        return plugin._page_events, await plugin.page_errors(context_id="c1")
    events, seen = asyncio.run(run())
    assert events == {} and seen["watched"] is False
