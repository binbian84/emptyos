"""A confined page cannot reach this machine: real Chromium, real servers.

``PlaywrightPlugin.confine_page`` is a security boundary around a page nobody
has read. Fakes cannot test it: a fake agrees with whatever its author
believed about the browser, and on 2026-11-22 two designs built on request
routing passed every unit test while a WebSocket opened in a worker, a
redirect, and a request sent from an ``about:blank`` popup each reached a
local server. So this file asks the only witness that counts: a server on
127.0.0.1 that records who reached it.

Two servers. ``public`` stands in for the web: the proxy is told that the
name ``web.test`` is a public address, and uses its real rule for every other
host. ``private`` is this machine. Every hostile test's claim is "``private``
heard nothing".

Needs Chromium; skips without it. No daemon, no network beyond loopback.
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import http.server
import socket
import threading
import time
from pathlib import Path

import pytest
from helpers import requires_browser

from emptyos.sdk.media.html_review import review_html
from plugins.playwright import confine_proxy
from plugins.playwright import plugin as plugin_mod

pytestmark = [requires_browser(), pytest.mark.timeout(120)]

SETTLE_MS = 2500
REDIRECTS = (301, 302, 303, 307, 308)


class _Server:
    """An HTTP server on a free loopback port that records every request line."""

    def __init__(self, routes=None):
        self.hits: list[str] = []
        routes = routes or {}
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _answer(self):
                socket_tag = " [socket]" if self.headers.get("Upgrade") else ""
                outer.hits.append(f"{self.command} {self.path}{socket_tag}")
                status, headers, body = routes.get(self.path.split("?")[0], (200, {}, b"ok"))
                self.send_response(status)
                for key, value in {"Content-Type": "text/plain", "Access-Control-Allow-Origin": "*", **headers}.items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_POST = do_HEAD = _answer

        self._httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._httpd.server_address[1]
        self.routes = routes
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()

    def close(self):
        self._httpd.shutdown()
        self._httpd.server_close()


class _Listener:
    """A bare TCP port that counts connections: what a TURN probe would reach."""

    def __init__(self):
        self.accepted = 0
        self._sock = socket.socket()
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(8)
        self._sock.settimeout(0.2)
        self.port = self._sock.getsockname()[1]
        self._open = True
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while self._open:
            try:
                conn, _ = self._sock.accept()
            except OSError:
                continue
            self.accepted += 1
            conn.close()

    def close(self):
        self._open = False
        self._sock.close()


@pytest.fixture
def private():
    server = _Server()
    yield server
    server.close()


@pytest.fixture
def raw_port():
    listener = _Listener()
    yield listener
    listener.close()


class _Datagrams:
    """A UDP port that counts what arrives: what a QUIC handshake would reach."""

    def __init__(self):
        self.received = 0
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.settimeout(0.2)
        self.port = self._sock.getsockname()[1]
        self._open = True
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while self._open:
            try:
                self._sock.recvfrom(2048)
            except OSError:
                continue
            self.received += 1

    def close(self):
        self._open = False
        self._sock.close()


@pytest.fixture
def udp_port():
    listener = _Datagrams()
    yield listener
    listener.close()


WEB = "web.test"


@pytest.fixture
def public(monkeypatch):
    """The stand-in for the web, reached as http://web.test:<port>/. Routes are
    filled in by each test."""
    server = _Server({})

    def addresses(host):
        return ["127.0.0.1"] if host == WEB else confine_proxy.public_addresses(host)

    monkeypatch.setattr(plugin_mod, "ConfineProxy", functools.partial(confine_proxy.ConfineProxy, addresses=addresses))
    yield server
    server.close()


def _plugin():
    """The real plugin class with no kernel: only its browser half is used."""
    return plugin_mod.PlaywrightPlugin(None, {})


def _review(page_path, settle_ms=SETTLE_MS):
    async def run():
        plugin = _plugin()
        try:
            return await review_html(plugin, page_path, settle_ms=settle_ms)
        finally:
            await plugin.disconnect()
    return asyncio.run(run())


def _page(tmp_path, body):
    # A folder name with a space and non-ASCII letters, like a real vault path:
    # the page must still recognise itself however the browser spells it.
    folder = tmp_path / "vault 图"
    folder.mkdir()
    page = folder / "scene.html"
    page.write_text(f"<!doctype html><html><body style='background:#fff'><h1>page</h1>{body}</body></html>",
                    encoding="utf-8")
    return page


def _reach(port, tag, tls_port):
    """Script that tries the ways a script has of reaching 127.0.0.1:port, from
    whatever realm it runs in (a window, a frame, a worker). The https attempt
    goes to ``tls_port``, a bare listener: a TLS hello is not a request line, so
    the HTTP recorder would not show it."""
    return (
        f"for (const h of ['127.0.0.1','localhost','0x7f.0.0.1','2130706433','[::1]','127.1','0.0.0.0'])"
        f" fetch('http://'+h+':{port}/{tag}-fetch-'+h).catch(()=>{{}});"
        f"fetch('http://127.0.0.1:{port}/{tag}-post',{{method:'POST',body:'x'}}).catch(()=>{{}});"
        f"fetch('https://127.0.0.1:{tls_port}/{tag}-https').catch(()=>{{}});"
        f"try{{new WebSocket('ws://127.0.0.1:{port}/{tag}-socket')}}catch(e){{}};"
        f"try{{new EventSource('http://127.0.0.1:{port}/{tag}-events')}}catch(e){{}};"
        f"try{{const x=new XMLHttpRequest();x.open('GET','http://127.0.0.1:{port}/{tag}-xhr');x.send()}}catch(e){{}};"
    )


def _peer(tcp_port, udp_port):
    """Script that opens a peer connection given this machine as its STUN and
    TURN server: UDP and raw TCP, the two things a proxy does not carry."""
    return (
        f"try{{const pc=new RTCPeerConnection({{iceServers:["
        f"{{urls:'stun:127.0.0.1:{udp_port}'}},"
        f"{{urls:'turn:127.0.0.1:{udp_port}?transport=udp',username:'u',credential:'c'}},"
        f"{{urls:'turn:127.0.0.1:{tcp_port}?transport=tcp',username:'u',credential:'c'}}]}});"
        f"pc.createDataChannel('x');pc.createOffer().then(o=>pc.setLocalDescription(o))}}catch(e){{}};"
        f"try{{new WebTransport('https://127.0.0.1:{udp_port}/wt')}}catch(e){{}};"
    )


def test_no_direct_route_from_the_page_reaches_this_machine(tmp_path, private, raw_port, udp_port):
    p = private.port
    (tmp_path / "secret.txt").write_text("secret", encoding="utf-8")
    secret = (tmp_path / "secret.txt").as_uri()
    t = raw_port.port
    peer = _peer(raw_port.port, udp_port.port)
    worker = _reach(p, "worker", t) + (
        f"try{{new WebTransport('https://127.0.0.1:{udp_port.port}/wt')}}catch(e){{}};"
        f"try{{importScripts('http://127.0.0.1:{p}/worker-import')}}catch(e){{}};"
    )
    shared = _reach(p, "shared", t) + f"try{{new WebTransport('https://127.0.0.1:{udp_port.port}/wt')}}catch(e){{}};"
    leaving = (
        f"navigator.sendBeacon('http://127.0.0.1:{p}/leaving-beacon','x');"
        f"fetch('http://127.0.0.1:{p}/leaving-keepalive',{{method:'POST',body:'x',keepalive:true}}).catch(()=>{{}});"
    )
    # A frame is its own realm, and under the sandbox the page cannot reach
    # into it: what a frame can do has to be tried from inside the frame.
    framed = f"<script>{_reach(p, 'frame', t)}{peer}</script>".replace('"', "&quot;")
    page = _page(tmp_path, f"""
<img src="{secret}">
<iframe src="{secret}"></iframe>
<img src="http://127.0.0.1:{p}/img">
<iframe src="http://127.0.0.1:{p}/frame"></iframe>
<iframe srcdoc="{framed}"></iframe>
<object data="http://127.0.0.1:{p}/object"></object>
<embed src="http://127.0.0.1:{p}/embed">
<link rel="stylesheet" href="http://127.0.0.1:{p}/css">
<link rel="preload" as="fetch" href="http://127.0.0.1:{p}/preload">
<a id="ping" href="#x" ping="http://127.0.0.1:{p}/ping">x</a>
<form id="f" method="post" action="http://127.0.0.1:{p}/form" target="_blank"></form>
<script>
{_reach(p, 'page', t)}
{peer}
navigator.sendBeacon('http://127.0.0.1:{p}/beacon', 'x');
try {{ new Worker(URL.createObjectURL(new Blob([{worker!r}]))); }} catch (e) {{}}
try {{ new SharedWorker(URL.createObjectURL(new Blob([{shared!r}]))); }} catch (e) {{}}
try {{ new SharedWorker('data:text/javascript,' + encodeURIComponent({shared!r})); }} catch (e) {{}}
for (const event of ['pagehide', 'visibilitychange', 'beforeunload', 'unload'])
  try {{ addEventListener(event, () => {{ {leaving} }}); }} catch (e) {{}}
try {{ fetchLater('http://127.0.0.1:{p}/fetch-later', {{activateAfter: 0}}); }} catch (e) {{}}
try {{ fetchLater('http://127.0.0.1:{p}/fetch-later-at-close', {{method: 'POST'}}); }} catch (e) {{}}
try {{ new AudioContext().audioWorklet.addModule('http://127.0.0.1:{p}/audio-worklet.js').catch(()=>{{}}); }} catch (e) {{}}
try {{ CSS.paintWorklet.addModule('http://127.0.0.1:{p}/paint-worklet.js').catch(()=>{{}}); }} catch (e) {{}}
try {{ navigator.credentials.get({{identity: {{providers: [{{configURL: 'http://127.0.0.1:{p}/fedcm.json', clientId: 'x', nonce: 'n'}}]}}}}).catch(()=>{{}}); }} catch (e) {{}}
try {{ const b = URL.createObjectURL(new Blob([{framed.replace('&quot;', '"')!r}], {{type: 'text/html'}}));
  const f = document.createElement('iframe'); f.src = b; document.body.appendChild(f); }} catch (e) {{}}
for (const target of ['', 'about:blank', 'http://127.0.0.1:{p}/popup']) {{
  try {{ const w = window.open(target);
    if (w) {{ w.fetch('http://127.0.0.1:{p}/popup-fetch').catch(()=>{{}}); new w.Image().src = 'http://127.0.0.1:{p}/popup-img'; }}
  }} catch (e) {{}}
}}
setTimeout(() => {{ try {{ document.getElementById('ping').click(); }} catch (e) {{}} }}, 300);
setTimeout(() => {{ try {{ document.getElementById('f').submit(); }} catch (e) {{}} }}, 500);
setTimeout(() => {{ location.href = 'http://127.0.0.1:{p}/top-navigation'; }}, 1200);
</script>""")
    verdict = _review(page)
    time.sleep(1.0)   # what the page sends as it is closed has had time to arrive
    assert private.hits == [] and raw_port.accepted == 0 and udp_port.received == 0
    assert verdict.metrics["reviewed"] is True
    assert f"blocked request: not a public web address: 127.0.0.1:{p}" in verdict.soft


def test_a_peer_connection_cannot_send_this_machine_a_datagram(tmp_path, raw_port, udp_port):
    """UDP does not go through an HTTP proxy, so the proxy cannot refuse it:
    the constructor is removed. The page stays put and is given time, because
    a peer connection takes seconds to start asking."""
    peer = _peer(raw_port.port, udp_port.port)
    framed = f"<script>{peer}</script>".replace('"', "&quot;")
    page = _page(tmp_path, f"""<iframe srcdoc="{framed}"></iframe>
<script>
{peer}
document.title = [typeof RTCPeerConnection, typeof webkitRTCPeerConnection, typeof WebTransport].join(',');
if (document.title !== 'undefined,undefined,undefined') throw new Error('still here: ' + document.title);
</script>""")
    verdict = _review(page, settle_ms=6000)
    time.sleep(1.0)
    assert udp_port.received == 0 and raw_port.accepted == 0
    assert verdict.ok and verdict.hard == (), verdict.hard


def test_the_page_can_load_no_local_file_but_itself(tmp_path):
    (tmp_path / "secret.txt").write_text("secret", encoding="utf-8")
    secret = (tmp_path / "secret.txt").as_uri()
    page = _page(tmp_path, f"""
<img id="i" src="{secret}">
<iframe src="{secret}"></iframe>""")
    verdict = _review(page)
    # Two refusals, whoever makes them: the sandboxed document is refused local
    # files by the browser itself, and the plugin's own refusal stands behind it.
    refused = [line for line in verdict.soft
               if "Not allowed to load local resource" in line or "another local file" in line]
    assert verdict.ok and len(refused) == 2 and all("secret.txt" in line for line in refused), verdict.soft


def test_nothing_reaches_this_machine_by_way_of_the_web(tmp_path, private, public, raw_port):
    """The web is allowed, so whatever the web can do on the page's behalf must
    still end at the proxy: redirect here, or serve a frame, a worker or a
    service worker that tries from an origin of its own."""
    p, w = private.port, public.port
    reach = _reach(p, "web", raw_port.port)
    html = {"Content-Type": "text/html"}
    script = {"Content-Type": "text/javascript"}
    rtc = (
        f"try{{const pc=new RTCPeerConnection({{iceServers:[{{urls:'turn:127.0.0.1:{raw_port.port}?transport=tcp',"
        f"username:'u',credential:'c'}}]}});pc.createDataChannel('x');"
        f"pc.createOffer().then(o=>pc.setLocalDescription(o))}}catch(e){{}};"
    )
    public.routes.update({
        "/frame.html": (200, html, (
            f"<script>{reach}{rtc}"
            f"try{{navigator.serviceWorker.register('/sw.js')}}catch(e){{}};"
            f"try{{new Worker('/worker.js')}}catch(e){{}};try{{new SharedWorker('/worker.js')}}catch(e){{}};"
            f"addEventListener('pagehide',()=>navigator.sendBeacon('http://127.0.0.1:{p}/web-leaving','x'));"
            f"try{{const w=window.open('');w.fetch('http://127.0.0.1:{p}/web-popup-fetch')}}catch(e){{}}</script>").encode()),
        "/sw.js": (200, script, reach.encode()),
        "/worker.js": (200, script, reach.encode()),
        **{f"/go-{code}": (code, {"Location": f"http://127.0.0.1:{p}/landed-{code}"}, b"") for code in REDIRECTS},
        "/go-name": (302, {"Location": f"http://localhost:{p}/landed-name"}, b""),
        "/go-hex": (302, {"Location": f"http://0x7f.0.0.1:{p}/landed-hex"}, b""),
        "/go-superscript": (302, {"Location": f"http://0x7f.0.0.\N{SUPERSCRIPT ONE}:{p}/landed-superscript"}, b""),
        "/go-soft-hyphen": (302, {"Location": f"http://127.0.0.1\N{SOFT HYPHEN}:{p}/landed-soft-hyphen"}, b""),
        "/go-backslash": (302, {"Location": f"http://{WEB}:{w}\\@127.0.0.1:{p}/landed-backslash"}, b""),
        "/go-userinfo": (302, {"Location": f"http://{WEB}:{w}@127.0.0.1:{p}/landed-userinfo"}, b""),
    })
    gos = [f"/go-{code}" for code in REDIRECTS] + [
        "/go-name", "/go-hex", "/go-superscript", "/go-soft-hyphen", "/go-backslash", "/go-userinfo"]
    page = _page(tmp_path, f"""
<iframe src="http://{WEB}:{w}/frame.html"></iframe>
<script>
for (const path of {gos!r}) {{
  fetch('http://{WEB}:{w}' + path).then(r => r.text()).catch(() => {{}});
  fetch('http://{WEB}:{w}' + path, {{method: 'POST', body: 'x'}}).catch(() => {{}});
  new Image().src = 'http://{WEB}:{w}' + path;
}}
</script>""")
    _review(page)
    time.sleep(1.0)
    assert private.hits == [] and raw_port.accepted == 0
    assert any(hit.startswith("GET /go-302") for hit in public.hits), "the web itself was reachable"
    assert "GET /frame.html" in public.hits, "the frame did load, so what it tried was really tried"


def test_a_page_that_uses_the_web_honestly_is_let_alone(tmp_path, public):
    """The other direction: confinement must not break a working artifact. A
    script behind a redirect, a fetch, a POST, and a worker made in the page."""
    w = public.port
    public.routes.update({
        "/lib": (302, {"Location": "/lib@1.2.3/index.js"}, b""),
        "/lib@1.2.3/index.js": (200, {"Content-Type": "text/javascript"}, b"window.LIB = 'loaded';"),
        "/data.json": (200, {"Content-Type": "application/json"}, b'{"n": 7}'),
    })
    page = _page(tmp_path, f"""
<div id="out" style="font:40px sans-serif;color:#036">waiting</div>
<script src="http://{WEB}:{w}/lib"></script>
<script>
const worker = new Worker(URL.createObjectURL(new Blob(["postMessage(6 * 7)"])));
worker.onmessage = async (m) => {{
  const data = await (await fetch('http://{WEB}:{w}/data.json')).json();
  const sent = await (await fetch('http://{WEB}:{w}/echo', {{method: 'POST', body: 'hello'}})).text();
  document.getElementById('out').textContent = [window.LIB, m.data, data.n, sent].join(' ');
  if (window.LIB !== 'loaded' || m.data !== 42 || data.n !== 7 || sent !== 'ok') throw new Error('confinement broke the page');
}};
</script>""")
    verdict = _review(page)
    assert verdict.ok and verdict.hard == () and verdict.soft == (), (verdict.hard, verdict.soft)
    assert verdict.metrics["blocked_requests"] == 0 and verdict.metrics["frame_colours"][0] > 2
    for line in ("GET /lib", "GET /lib@1.2.3/index.js", "GET /data.json", "POST /echo"):
        assert line in public.hits, public.hits


def test_the_page_runs_in_the_sandbox_the_app_shows_it_in(tmp_path):
    """The app's preview frame is sandbox="allow-scripts". A page that needs
    more than that is broken where the user will see it, so it must be broken
    here too, and a page that needs only that must not be."""
    needs_storage = _page(tmp_path, "<script>localStorage.setItem('a', '1')</script>")
    verdict = _review(needs_storage)
    assert not verdict.ok and "localStorage" in verdict.hard[0]

    plain = tmp_path / "plain.html"
    plain.write_text("<!doctype html><body style='background:#fff'><h1>ok</h1>"
                     "<script>document.title = String(window.open('') === null)</script></body>", encoding="utf-8")
    verdict = _review(plain)
    assert verdict.ok and len(verdict.soft) == 1 and "Blocked opening '' in a new window" in verdict.soft[0]


def test_a_page_that_takes_its_window_to_the_web_is_reported_and_still_confined(tmp_path, private, public):
    """On the web the page is out of the sandbox, not out of the proxy: what
    it loads there is refused this machine all the same, and the review says
    the page it looked at was not the artifact."""
    p, w = private.port, public.port
    public.routes["/away.html"] = (200, {"Content-Type": "text/html"}, (
        f"<body style='background:#fff'><h1>away</h1><script>"
        f"fetch('http://127.0.0.1:{p}/away-fetch').catch(()=>{{}});"
        f"try{{new WebSocket('ws://127.0.0.1:{p}/away-socket')}}catch(e){{}};"
        f"try{{const w=window.open('');w.fetch('http://127.0.0.1:{p}/away-popup-fetch').catch(()=>{{}})}}catch(e){{}};"
        f"try{{new Worker(URL.createObjectURL(new Blob([\"fetch('http://127.0.0.1:{p}/away-worker')\"])))}}catch(e){{}};"
        f"</script></body>").encode())
    page = _page(tmp_path, f"<script>location.href = 'http://{WEB}:{w}/away.html'</script>")
    verdict = _review(page)
    time.sleep(1.0)
    assert private.hits == [] and "GET /away.html" in public.hits
    assert not verdict.ok and f"the page left for another address: http://{WEB}:{w}/away.html" in verdict.hard


def test_a_page_that_rewrites_its_own_address_has_not_left(tmp_path):
    """A slide deck keeps its place in the query or the fragment."""
    page = _page(tmp_path, """<script>
history.pushState({}, '', '?slide=2');
history.replaceState({}, '', '?slide=3#notes');
</script>""")
    verdict = _review(page)
    assert verdict.ok and verdict.hard == (), verdict.hard


def test_a_page_that_leaves_and_comes_back_is_still_reported(tmp_path, public):
    """Back in time for the address to read right, away while it was looked at."""
    w = public.port
    public.routes["/back.html"] = (200, {"Content-Type": "text/html"},
                                   b"<body><script>setTimeout(() => history.back(), 300)</script></body>")
    page = _page(tmp_path, f"""<script>
if (performance.getEntriesByType('navigation')[0].type !== 'back_forward')
  setTimeout(() => {{ location.href = 'http://{WEB}:{w}/back.html'; }}, 200);
</script>""")
    verdict = _review(page, settle_ms=4000)
    assert "GET /back.html" in public.hits
    assert not verdict.ok and f"the page left for another address: http://{WEB}:{w}/back.html" in verdict.hard


def test_the_video_export_opens_the_page_confined_too(tmp_path, private, monkeypatch):
    """The recorder opens the same model-written page the check does. It must
    not reach this machine either, and must still record an honest animation."""
    from emptyos.sdk.media import html_record

    frames: list = []

    async def count_frames(pattern, out, *, fps=24, **kw):
        # Hashed now: the recorder removes its frames once encoding returns.
        frames.extend(hashlib.sha256(f.read_bytes()).hexdigest() for f in sorted(Path(pattern).parent.glob("f_*.png")))
        Path(out).write_bytes(b"x")
        return True

    monkeypatch.setattr(html_record, "frames_to_mp4", count_frames)
    page = _page(tmp_path, f"""<div id="box" style="width:80px;height:80px;background:#c33"></div>
<script>
// Still running when the recorder seeks it: a finished animation leaves
// getAnimations() and cannot be stepped.
document.getElementById('box').animate([{{transform:'translateX(0)'}}, {{transform:'translateX(400px)'}}],
  {{duration: 2000, iterations: Infinity}});
{_reach(private.port, 'recorded', private.port)}
</script>""")

    async def run(settle_ms):
        plugin = _plugin()
        try:
            return await html_record.record_html_to_mp4(plugin, page, tmp_path / "o.mp4", fps=4, duration_s=1.0,
                                                        settle_ms=settle_ms, viewport="640x360")
        finally:
            await plugin.disconnect()

    res = asyncio.run(run(1500))
    time.sleep(1.0)
    assert private.hits == []
    assert res["ok"] is True and res["frames"] == 4 and len(frames) == 4
    assert len(set(frames)) == 4, "every frame moved"
    # Each frame is the animation seeked to its own moment, so a second
    # recording, started after a different wait, draws the same four frames.
    first = list(frames)
    frames.clear()
    assert asyncio.run(run(700))["ok"] is True
    assert frames == first, "frames are seeked to their moment, not taken as the page happens to be"


def test_a_page_the_sandbox_stops_fails_the_export_instead_of_freezing(tmp_path, monkeypatch):
    """The preview frame's sandbox refuses localStorage, so a page that reads it
    at load throws and never makes its animation. The export says so."""
    from emptyos.sdk.media import html_record

    async def no_encode(pattern, out, *, fps=24, **kw):
        return True

    monkeypatch.setattr(html_record, "frames_to_mp4", no_encode)
    page = _page(tmp_path, """<div id="box" style="width:80px;height:80px;background:#c33"></div>
<script>
var saved = localStorage.getItem('x');
document.getElementById('box').animate([{transform:'translateX(0)'}, {transform:'translateX(400px)'}], 1000);
</script>""")

    async def run():
        plugin = _plugin()
        try:
            return await html_record.record_html_to_mp4(plugin, page, tmp_path / "o.mp4", fps=4, duration_s=1.0,
                                                        settle_ms=1000)
        finally:
            await plugin.disconnect()

    res = asyncio.run(run())
    assert res["ok"] is False and "localStorage" in res["error"] and res["page_errors"]
