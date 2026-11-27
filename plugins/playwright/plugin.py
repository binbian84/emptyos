"""Playwright plugin — headless browser automation.

Registers a `PlaywrightBrowseProvider` on the `browse` capability and exposes
a `playwright` service so apps that need fine-grained control can grab the
plugin directly via `self.require("playwright")`.

Playwright is imported lazily inside `available()` / `execute()` — if the
`playwright` Python package or its bundled browsers are missing, the
provider reports unavailable. Apps using `self.browse(...)` should detect
the `RuntimeError` from an unfulfilled chain and skip cleanly.

The plugin owns one shared `async_playwright` runtime and one Chromium
browser process for the daemon's lifetime. Apps allocate isolated
`BrowserContext` slots by passing a stable `context_id` — each context
keeps its own cookies, storage, and one current page. Omitting
`context_id` uses a default singleton, fine for one-shot scripts.

Cleanup runs on plugin disconnect; orphaned contexts also get reaped on
process exit because the browser dies with the daemon.

Operational note: Playwright bundles Chromium (~300MB). One-time install
the user must run themselves (we don't auto-download GB-scale binaries):

    pip install playwright
    playwright install chromium

The plugin reports `available() = False` until both exist.
"""

from __future__ import annotations

import asyncio
import tempfile
import uuid
from difflib import unified_diff
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote, urldefrag, urlparse
from urllib.request import url2pathname
from weakref import WeakKeyDictionary

from emptyos.capabilities import Provider
from emptyos.sdk import BasePlugin

from .confine_proxy import ConfineProxy

if TYPE_CHECKING:
    from playwright.async_api import Browser, BrowserContext, Page, Playwright

SCREENSHOT_DIR = Path(tempfile.gettempdir()) / "emptyos-browse"
SCREENSHOT_DIR.mkdir(exist_ok=True)

_DEFAULT_CONTEXT = "_default"

# How many entries of each kind one page keeps. A page stuck in an error loop
# logs thousands of lines; the first few say what is wrong.
PAGE_EVENT_LIMIT = 40
SNAPSHOT_DIFF_LINES = 250
SNAPSHOT_DIFF_CHARS = 4_000
SNAPSHOT_DIFF_TITLE_CHARS = 256
SNAPSHOT_DIFF_URL_CHARS = 512


def record_page_event(log: dict, kind: str, text) -> None:
    """Append one thing a page threw or logged to its event log, bounded.

    ``kind`` is ``"errors"`` (an uncaught exception: the script stopped),
    ``"console"`` (an error-level console message: the page's own
    ``console.error`` calls, and the browser's, such as a resource that failed
    to load) or ``"blocked"`` (something a confined page was refused). Kept
    apart because only the first means the page is broken.
    PAGE_EVENT_LIMIT and the 500-character cut are memory bounds, nothing more."""
    entries = log.setdefault(kind, [])
    if len(entries) < PAGE_EVENT_LIMIT:
        entries.append(str(text)[:500])


# The policy a confined document is delivered with: the sandbox the app's own
# preview frame puts a generated page in (`sandbox="allow-scripts"`). The page
# gets an origin of its own and may run scripts; it and the frames inside it
# can open no window and register no service worker. A page that takes its
# window to the web leaves this policy behind, not the proxy: what it loads
# there is refused the same addresses, and page_errors says it left.
CONFINED_CSP = "sandbox allow-scripts"
# The channels an HTTP proxy does not carry: a peer connection sends UDP to
# any address it is given as a STUN server, and WebTransport is QUIC. Neither
# exists in a confined document or its frames. Measured 2026-11-22 with this
# script removed: a peer connection given stun:127.0.0.1 delivered datagrams
# to a loopback listener (its TURN-over-TCP form went to the proxy and was
# refused). Workers have no RTCPeerConnection.
CONFINED_INIT_SCRIPT = (
    "for (const name of ['RTCPeerConnection', 'webkitRTCPeerConnection', 'WebTransport']) "
    "{ try { delete globalThis[name]; } catch (e) {} }"
)
# Chromium sends loopback addresses past a proxy unless told not to. Playwright
# 1.58 already tells it (measured: without this value loopback still went to
# the proxy); it is stated here so confinement does not rest on that default.
_NO_PROXY_BYPASS = "<-loopback>"


def same_document(url: str, document_url: str) -> bool:
    """True when ``url`` is the document under review, fragment aside.

    A file URL is compared by host, query and decoded path, the host and path
    without regard to case, so the browser's spelling of a Windows path cannot
    make the page refuse itself. The host counts: the same path on another
    machine is another machine's file."""
    a, b = urldefrag(url)[0], urldefrag(document_url)[0]
    if a == b:
        return True
    pa, pb = urlparse(a), urlparse(b)
    return (
        pa.scheme == pb.scheme == "file"
        and pa.netloc.casefold() == pb.netloc.casefold()
        and pa.query == pb.query
        and unquote(pa.path).casefold() == unquote(pb.path).casefold()
    )


def still_the_page(url: str, document_url: str) -> bool:
    """True when a window at ``url`` is still showing the document.

    Looser than :func:`same_document`: a page may rewrite its own query with
    ``history.pushState`` (a slide number, a tab) without going anywhere."""
    return same_document(urlparse(url)._replace(query="").geturl(), urlparse(document_url)._replace(query="").geturl())


def note_navigation(state: dict, frame) -> None:
    """Record where a confined page's window goes, from a ``framenavigated`` event.

    ``state`` is {"document", "arrived", "left_for"}. Frames inside the page
    are not the window. Until the document has been reached the window is on
    the blank page it was opened at, which is not leaving; after that, the
    first address that is not the document is kept."""
    if frame.parent_frame is not None:
        return
    if still_the_page(frame.url, state["document"]):
        state["arrived"] = True
    elif state["arrived"] and not state["left_for"]:
        state["left_for"] = frame.url


def is_local_file_url(url: str) -> bool:
    """True for an address the browser reads from this machine's disk."""
    return url[:5].lower() == "file:"


def parse_viewport(value) -> dict | None:
    """Coerce ``"1440x900"`` or ``{"width": …, "height": …}`` to Playwright's shape.

    Returns ``None`` for ``None`` (meaning "leave the context viewport alone").

    Raises ``ValueError`` on anything malformed rather than falling back to the
    configured default. A silently-ignored viewport yields a capture that looks
    entirely correct and is the wrong width — the reviewer would be commenting
    on a desktop layout while the record claims it is mobile. A loud failure is
    strictly cheaper than that.

    ``device_scale_factor`` is deliberately not handled here: Playwright only
    accepts it at context-creation time, so it stays a plugin-config concern.
    """
    if value is None:
        return None
    if isinstance(value, dict):
        w, h = value.get("width"), value.get("height")
    elif isinstance(value, str):
        parts = value.lower().replace("×", "x").strip().split("x")
        if len(parts) != 2:
            raise ValueError(f"viewport must look like '1440x900', got {value!r}")
        w, h = parts
    else:
        raise ValueError(
            f"viewport must be 'WxH' or {{width, height}}, got {type(value).__name__}"
        )
    if isinstance(w, bool) or isinstance(h, bool):
        raise ValueError(f"viewport width/height must be integers, got {value!r}")
    try:
        w, h = int(w), int(h)
    except (TypeError, ValueError):
        raise ValueError(f"viewport width/height must be integers, got {value!r}") from None
    if not (0 < w <= 10_000 and 0 < h <= 10_000):
        raise ValueError(f"viewport out of range (1..10000): {w}x{h}")
    return {"width": w, "height": h}



class PlaywrightPlugin(BasePlugin):
    name = "playwright"

    def __init__(self, kernel, manifest):
        super().__init__(kernel, manifest)
        self._pw: Playwright | None = None
        self._browser: Browser | None = None
        self._contexts: dict[str, BrowserContext] = {}
        self._snapshot_documents = WeakKeyDictionary()
        self._snapshot_baselines = WeakKeyDictionary()
        self._pages: dict[str, Page] = {}
        self._page_events: dict[str, dict] = {}
        self._proxies: dict[str, ConfineProxy] = {}
        self._confined: dict[str, dict] = {}
        self._lock = asyncio.Lock()
        self._available_cached: bool | None = None

    async def connect(self):
        # Don't spawn the browser eagerly — first use lazily starts it. Keeps
        # daemon boot fast and makes the plugin a no-op cost when no app
        # actually browses.
        cap = self.kernel.capabilities.get("browse")
        cap.add_provider(PlaywrightBrowseProvider(self), priority=0)

    async def disconnect(self):
        async with self._lock:
            for page in self._pages.values():
                try:
                    await page.close()
                except Exception:
                    pass
            self._pages.clear()
            self._snapshot_documents.clear()
            self._snapshot_baselines.clear()
            self._page_events.clear()
            for ctx in self._contexts.values():
                try:
                    await ctx.close()
                except Exception:
                    pass
            self._contexts.clear()
            for proxy in self._proxies.values():
                await proxy.close()
            self._proxies.clear()
            self._confined.clear()
            if self._browser is not None:
                try:
                    await self._browser.close()
                except Exception:
                    pass
                self._browser = None
            if self._pw is not None:
                try:
                    await self._pw.stop()
                except Exception:
                    pass
                self._pw = None

    async def available(self) -> bool:
        if self._available_cached is not None:
            return self._available_cached
        try:
            import playwright  # noqa: F401
            from playwright.async_api import async_playwright  # noqa: F401
        except ImportError:
            self._available_cached = False
            return False
        # Browsers might be missing even if the python package is installed.
        # `playwright install chromium` writes to ~/.cache/ms-playwright; we
        # detect that lazily by trying a launch on first use rather than
        # statting paths (the install dir varies per OS and Python env).
        self._available_cached = True
        return True

    def _headless(self) -> bool:
        return bool(self.config("headless", True))

    def _default_timeout_ms(self) -> int:
        return int(self.config("timeout_s", 30)) * 1000

    def _viewport(self) -> dict | None:
        w = self.config("viewport_width", 1280)
        h = self.config("viewport_height", 800)
        if not (w and h):
            return None
        return {"width": int(w), "height": int(h)}

    async def _ensure_browser(self):
        if self._browser is not None:
            return
        from playwright.async_api import async_playwright

        self._pw = await async_playwright().start()
        self._browser = await self._pw.chromium.launch(headless=self._headless())

    async def _get_page(self, context_id: str | None = None, *, prepare=None, **context_options) -> Page:
        """Return the current page for the given context, creating both lazily.

        ``context_options`` and ``prepare`` (awaited with the new context,
        before it has a page) are for a caller that must shape the context at
        birth, and are refused for a context that already exists."""
        cid = context_id or _DEFAULT_CONTEXT
        async with self._lock:
            await self._ensure_browser()
            ctx = self._contexts.get(cid)
            if ctx is not None and (prepare or context_options):
                raise RuntimeError(f"browser context {cid!r} already exists and cannot be reshaped")
            if ctx is None:
                kwargs: dict[str, Any] = dict(context_options)
                viewport = self._viewport()
                if viewport:
                    kwargs["viewport"] = viewport
                ctx = await self._browser.new_context(**kwargs)
                ctx.set_default_timeout(self._default_timeout_ms())
                if prepare:
                    try:
                        await prepare(ctx)
                    except BaseException:
                        await ctx.close()
                        raise
                self._contexts[cid] = ctx
            page = self._pages.get(cid)
            if page is None or page.is_closed():
                page = await ctx.new_page()
                self._pages[cid] = page
                self._watch_page(cid, page)
            return page

    def _watch_page(self, cid: str, page) -> None:
        """Record what this page throws and logs, from before its first navigation.

        Attached when the page is created, because an error thrown while the
        document loads is gone by the time a caller could ask for a listener."""
        # A fresh log for a fresh page, keeping what the context was already
        # refused: a confined context can be refused something before its
        # page exists.
        blocked = self._page_events.get(cid, {}).get("blocked")
        log = self._page_events[cid] = {"blocked": blocked} if blocked else {}
        page.on("pageerror", lambda exc: record_page_event(log, "errors", exc))
        page.on(
            "console",
            lambda msg: record_page_event(log, "console", msg.text) if msg.type == "error" else None,
        )

    async def confine_page(self, document_url: str, *, context_id: str | None = None) -> dict:
        """Open a context that can reach ``document_url`` and the public web, and nothing else.

        For a page nobody has read, such as one a model wrote. ``document_url``
        is a local file. This must be the context's first call: a context is
        confined when it is created, and one that already exists is refused.

        What holds it:

        - Every HTTP, HTTPS and WebSocket connection the context makes goes
          through a proxy of its own (:mod:`confine_proxy`) that connects only
          to public addresses it resolved itself. This machine (by any of its
          addresses, public ones included), the private network and names that
          resolve to either are refused there, and each refusal is listed
          under ``blocked`` in :meth:`page_errors`.
        - The only local file the context can load is the document. Any other
          ``file:`` address is aborted and listed.
        - The document is delivered with :data:`CONFINED_CSP`, the sandbox the
          app's preview frame uses, so it cannot open another window.
        - The channels a proxy cannot carry are removed
          (:data:`CONFINED_INIT_SCRIPT`).

        Raises when any of that cannot be set up, so a caller never opens a
        page it believes confined and is not.

        Not covered: a page can still learn whether a public address answers,
        and can send what it knows to the public web. Confinement keeps this
        machine's services and files out of its reach; it does not keep the
        page quiet. Nor does it reach the hosts beside a machine that holds a
        public IPv4 address: only that address itself is known to be local."""
        cid = context_id or _DEFAULT_CONTEXT
        if not is_local_file_url(document_url):
            raise ValueError("only a local file can be opened confined")
        parts = urlparse(document_url)
        local = Path(url2pathname(("//" + parts.netloc if parts.netloc else "") + parts.path))

        async def on_file(route) -> None:
            await self._serve_local_file(cid, document_url, local, route)

        async def prepare(ctx) -> None:
            await ctx.add_init_script(CONFINED_INIT_SCRIPT)
            await ctx.route(is_local_file_url, on_file)

        proxy = ConfineProxy(on_refuse=lambda why, target: self._note_blocked(cid, why, target))
        port = await proxy.start()
        try:
            page = await self._get_page(
                cid,
                prepare=prepare,
                proxy={"server": f"http://127.0.0.1:{port}", "bypass": _NO_PROXY_BYPASS},
            )
        except BaseException:
            await proxy.close()
            raise
        self._proxies[cid] = proxy
        state = self._confined[cid] = {"document": document_url, "arrived": False, "left_for": ""}
        page.on("framenavigated", lambda frame: note_navigation(state, frame))
        return {"ok": True, "context_id": cid}

    def _note_blocked(self, cid: str, why: str, url: str) -> None:
        # Only for a context still open: a refusal that lands after its context
        # closed must not bring the context's log back to life.
        if cid in self._contexts:
            record_page_event(self._page_events.setdefault(cid, {}), "blocked", f"{why}: {url}")

    async def _serve_local_file(self, cid: str, document_url: str, local: Path, route) -> None:
        """Deliver the confined document with its policy; refuse every other local file."""
        url = route.request.url
        try:
            if not same_document(url, document_url):
                self._note_blocked(cid, "another local file", url)
                await route.abort("blockedbyclient")
                return
            body = await asyncio.to_thread(local.read_bytes)
            await route.fulfill(
                status=200,
                headers={"content-type": "text/html", "content-security-policy": CONFINED_CSP},
                body=body,
            )
        except Exception:  # noqa: BLE001 - a file that cannot be delivered with its policy is not delivered
            try:
                await route.abort("failed")
            except Exception:  # noqa: BLE001 - the page or the request is already gone
                pass

    async def page_errors(self, *, context_id: str | None = None) -> dict:
        """What the context's page has thrown or logged as an error since it opened.

        ``errors`` are uncaught exceptions, ``console`` are error-level console
        messages, ``blocked`` is what :meth:`confine_page` refused, and ``elsewhere``
        is the address a confined page has taken its window to ("" while it is
        still its own document). The log belongs to the context's page and covers everything
        that page has loaded. A context that never opened a page answers with empty lists
        and ``watched: False``, so a caller cannot read "nothing was recorded"
        as "the page was clean"."""
        cid = context_id or _DEFAULT_CONTEXT
        log = self._page_events.get(cid)
        return {
            "watched": log is not None,
            "errors": list((log or {}).get("errors", [])),
            "console": list((log or {}).get("console", [])),
            "blocked": list((log or {}).get("blocked", [])),
            "elsewhere": self._strayed_to(cid),
        }

    def _strayed_to(self, cid: str) -> str:
        """The first address a confined page left its document for, or "" if it never left.

        Remembered from the moment it happens, so a page that comes back is
        still reported. The page's present address is the fallback, for a
        page the navigation listener was not on."""
        state, page = self._confined.get(cid), self._pages.get(cid)
        if not state:
            return ""
        if state["left_for"] or page is None:
            return state["left_for"]
        url = page.url
        return "" if (url == "about:blank" and not state["arrived"]) or still_the_page(url, state["document"]) else url

    async def close_context(self, context_id: str | None = None) -> dict:
        cid = context_id or _DEFAULT_CONTEXT
        async with self._lock:
            self._page_events.pop(cid, None)
            proxy = self._proxies.pop(cid, None)
            self._confined.pop(cid, None)
            page = self._pages.pop(cid, None)
            if page is not None:
                self._snapshot_documents.pop(page, None)
                self._snapshot_baselines.pop(page, None)
                try:
                    await page.close()
                except Exception:
                    pass
            ctx = self._contexts.pop(cid, None)
            if ctx is not None:
                try:
                    await ctx.close()
                except Exception:
                    pass
            if proxy is not None:
                await proxy.close()
        return {"ok": True, "context_id": cid}

    # --- Action implementations -------------------------------------------------

    async def navigate(
        self,
        url: str,
        *,
        wait: str = "load",
        context_id: str | None = None,
        timeout_s: float | None = None,
        viewport=None,
    ) -> dict:
        """Navigate, optionally resizing first.

        ``viewport`` ("1440x900" or {width, height}) applies to this page only
        and persists for the life of the context, so a caller sweeping several
        widths passes it on each navigate. It exists because the context-level
        viewport is baked at creation from plugin config, which made capturing
        the same page at desktop and mobile widths impossible without editing
        config between runs. The applied size is echoed back so a caller
        recording a capture cannot misreport the width it shot at.
        """
        page = await self._get_page(context_id)
        vp = parse_viewport(viewport)
        if vp is not None:
            await page.set_viewport_size(vp)
        timeout_ms = int((timeout_s or self.config("timeout_s", 30)) * 1000)
        await page.goto(url, wait_until=wait, timeout=timeout_ms)
        # Report the size the page is ACTUALLY at, not the config default.
        # set_viewport_size persists for the page's lifetime and a context keeps
        # one page, so after any earlier resize the config value is a lie — and
        # a caller recording a capture would then claim a width it did not shoot
        # at, which is the misreporting this parameter exists to prevent.
        return {
            "url": page.url,
            "title": await page.title(),
            "viewport": vp or getattr(page, "viewport_size", None) or self._viewport(),
        }

    async def click(
        self, selector: str, *, context_id: str | None = None, timeout_s: float | None = None
    ) -> dict:
        page = await self._get_page(context_id)
        timeout_ms = int((timeout_s or self.config("timeout_s", 30)) * 1000)
        await page.click(selector, timeout=timeout_ms)
        return {"ok": True}

    async def fill(
        self,
        selector: str,
        value: str,
        *,
        context_id: str | None = None,
        timeout_s: float | None = None,
    ) -> dict:
        page = await self._get_page(context_id)
        timeout_ms = int((timeout_s or self.config("timeout_s", 30)) * 1000)
        await page.fill(selector, value, timeout=timeout_ms)
        return {"ok": True}

    async def press(self, selector: str, key: str = "Enter", *, context_id: str | None = None) -> dict:
        page = await self._get_page(context_id)
        await page.press(selector, key)
        return {"ok": True}

    async def select(self, selector: str, value: str, *, context_id: str | None = None) -> dict:
        page = await self._get_page(context_id)
        await page.select_option(selector, value)
        return {"ok": True}

    async def scroll(self, delta_x: int = 0, delta_y: int = 0, *, context_id: str | None = None) -> dict:
        page = await self._get_page(context_id)
        await page.mouse.wheel(delta_x, delta_y)
        return {"ok": True}

    async def reload(self, *, context_id: str | None = None) -> dict:
        page = await self._get_page(context_id)
        await page.reload()
        return {"url": page.url, "title": await page.title()}

    async def back(self, *, context_id: str | None = None) -> dict:
        page = await self._get_page(context_id)
        await page.go_back()
        return {"url": page.url, "title": await page.title()}

    async def forward(self, *, context_id: str | None = None) -> dict:
        page = await self._get_page(context_id)
        await page.go_forward()
        return {"url": page.url, "title": await page.title()}

    async def list_tabs(self, *, context_id: str | None = None) -> dict:
        page = await self._get_page(context_id)
        return {"tabs": [{"tab_id": 1, "url": page.url, "title": await page.title()}]}

    async def open_tab(self, url: str, *, context_id: str | None = None) -> dict:
        return await self.navigate(url, context_id=context_id)

    async def focus_tab(self, *, context_id: str | None = None, **_kwargs) -> dict:
        await self._get_page(context_id)
        return {"ok": True}

    async def screenshot(
        self,
        *,
        selector: str | None = None,
        full_page: bool = False,
        context_id: str | None = None,
        path: str | None = None,
    ) -> dict:
        page = await self._get_page(context_id)
        out_path = Path(path) if path else SCREENSHOT_DIR / f"shot_{uuid.uuid4().hex[:8]}.png"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        if selector:
            locator = page.locator(selector)
            await locator.screenshot(path=str(out_path))
        else:
            await page.screenshot(path=str(out_path), full_page=full_page)
        return {"path": str(out_path)}

    async def snapshot(
        self, *, selector: str | None = None, context_id: str | None = None, diff: bool = False,
    ) -> dict:
        if diff and (not (context_id or "").strip() or context_id.strip() == _DEFAULT_CONTEXT):
            raise ValueError("snapshot diff requires a named browser context")
        page = await self._get_page(context_id)
        if diff:
            return await self._snapshot_diff(page, selector)
        if selector:
            locator = page.locator(selector)
            text = await locator.inner_text()
            html = await locator.inner_html()
        else:
            text = await page.inner_text("body")
            html = await page.content()
        return {"text": text, "html": html, "url": page.url, "title": await page.title()}

    async def _snapshot_diff(self, page: Page, selector: str | None) -> dict:
        if page not in self._snapshot_documents:
            self._snapshot_documents[page] = object()

            def navigated(frame):
                if frame.parent_frame is None and page in self._snapshot_documents:
                    self._snapshot_documents[page] = object()
                    self._snapshot_baselines.pop(page, None)

            page.on("framenavigated", navigated)

        document = self._snapshot_documents[page]
        snapshot = await page.locator(selector or "body").evaluate(
            "element => ({text: element.innerText || '', title: document.title})"
        )
        if self._snapshot_documents.get(page) is not document or page.is_closed():
            raise RuntimeError("page navigated or closed during snapshot diff; retry on the current page")
        text = snapshot["text"]
        all_lines = text[:SNAPSHOT_DIFF_CHARS].splitlines()
        lines = all_lines[:SNAPSHOT_DIFF_LINES]
        truncated = len(text) > SNAPSHOT_DIFF_CHARS or len(all_lines) > SNAPSHOT_DIFF_LINES
        digest = sha256(text.encode("utf-8", errors="surrogatepass")).digest()
        url, title = page.url, snapshot["title"]
        scope = (
            sha256(url.encode("utf-8", errors="surrogatepass")).digest(),
            sha256((selector or "").encode("utf-8", errors="surrogatepass")).digest(),
        )
        previous = self._snapshot_baselines.get(page)
        self._snapshot_baselines[page] = (scope, digest, lines, truncated)
        metadata_truncated = len(title) > SNAPSHOT_DIFF_TITLE_CHARS or len(url) > SNAPSHOT_DIFF_URL_CHARS
        snapshot.update(
            url=url[:SNAPSHOT_DIFF_URL_CHARS], title=title[:SNAPSHOT_DIFF_TITLE_CHARS],
            text_chars=len(text), truncated=truncated or metadata_truncated,
        )
        if previous is None or previous[0] != scope:
            return {**snapshot, "mode": "baseline", "text": "\n".join(lines)}
        _, previous_digest, previous_lines, previous_truncated = previous
        if previous_digest == digest:
            return {**snapshot, "mode": "unchanged", "text": ""}
        changes = "\n".join(list(unified_diff(previous_lines, lines, lineterm="", n=2))[2:])
        if changes:
            return {
                **snapshot, "mode": "changed", "text": changes[:SNAPSHOT_DIFF_CHARS],
                "truncated": previous_truncated or snapshot["truncated"] or len(changes) > SNAPSHOT_DIFF_CHARS,
            }
        return {
            **snapshot, "mode": "changed-outside-preview", "text": "",
            "truncated": previous_truncated or snapshot["truncated"],
        }

    async def eval(
        self, expression: str, *, context_id: str | None = None
    ) -> dict:
        page = await self._get_page(context_id)
        value = await page.evaluate(expression)
        return {"value": value}

    # NOTE: a ``clock_install`` / ``clock_pause_at`` pair (Playwright
    # ``page.clock``) lived here to step JS-driven animation timelines (Anime.js /
    # rAF) for the HTML→MP4 recorder. Removed 2026-06-20 — it did not reliably
    # step such timelines (they record as a frozen end-state), the recorder now
    # uses the WAAPI seek exclusively, and nothing else consumed it. Re-introduce
    # only with a real, verified consumer (see emptyos/sdk/media/html_record.py).

    async def wait_for(
        self,
        selector: str,
        *,
        state: str = "visible",
        context_id: str | None = None,
        timeout_s: float | None = None,
    ) -> dict:
        page = await self._get_page(context_id)
        timeout_ms = int((timeout_s or self.config("timeout_s", 30)) * 1000)
        await page.wait_for_selector(selector, state=state, timeout=timeout_ms)
        return {"ok": True}


# Dispatch table — verb name → method on the plugin. Keeps the provider
# trivial and makes adding a verb a one-line registration.
_ACTIONS = {
    "list_tabs": "list_tabs",
    "open_tab": "open_tab",
    "focus_tab": "focus_tab",
    "navigate": "navigate",
    "back": "back",
    "forward": "forward",
    "reload": "reload",
    "click": "click",
    "fill": "fill",
    "press": "press",
    "select": "select",
    "scroll": "scroll",
    "screenshot": "screenshot",
    "snapshot": "snapshot",
    "eval": "eval",
    "wait_for": "wait_for",
    "close": "close_context",
}


class PlaywrightBrowseProvider(Provider):
    """Headless Chromium — fulfils `browse` via the Playwright plugin."""

    name = "playwright"

    def __init__(self, plugin: PlaywrightPlugin):
        self.plugin = plugin

    async def available(self) -> bool:
        return await self.plugin.available()

    async def health(self) -> dict:
        if await self.plugin.available():
            return {"available": True, "reason": None, "recovery": None}
        return {
            "available": False,
            "reason": "playwright python package or chromium browser not installed",
            "recovery": {
                "kind": "plugin",
                "id": "playwright",
                "launcher": "pip install playwright && playwright install chromium",
            },
        }

    async def execute(self, *, action: str, **kwargs) -> Any:
        method_name = _ACTIONS.get(action)
        if method_name is None:
            raise ValueError(
                f"browse: unknown action {action!r} (known: {sorted(_ACTIONS)})"
            )
        method = getattr(self.plugin, method_name)
        return await method(**kwargs)
