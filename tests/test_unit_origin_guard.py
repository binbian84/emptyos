"""The daemon-wide cross-site guard (emptyos/web/origin_guard.py).

Any page open in the browser could drive the daemon: a text/plain POST is a
CORS simple request that `request.json()` parses anyway, an `<img>` fires a
GET, and a WebSocket has no CORS at all. On a no-auth daemon that ran host
code (run, cli, the app RPC, rooms, runbook, the agent's Bash); with auth it
still did from a page on another local port, which is same-site and so
carries the session cookie. These pin each rule (one case per rule a hostile
review showed could be broken unnoticed), a real run of the middleware over
both scopes, its wiring in create_server, and the assistant's own refusal of
review-gated verbs.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from emptyos.web.origin_guard import (
    CrossSiteGuard,
    auth_configured,
    declared_cross_site_paths,
    refusal,
)

OWN = "127.0.0.1:9000"


def _r(method="POST", kind="http", auth=False, path="/", peer="", ids=(), **headers):
    return refusal(kind=kind, method=method, auth_configured=auth, path=path, peer=peer,
                   extension_ids=ids, headers={k.replace("_", "-"): v for k, v in headers.items()})


def _ws(**kw):
    return _r(kind="websocket", method="GET", **kw)


# ── the daemon's own callers pass, in both modes, over HTTP and WebSocket ─

@pytest.mark.parametrize("auth", [False, True])
@pytest.mark.parametrize("headers", [
    {"host": OWN},                                                   # CLI, Android, webhook
    {"host": OWN, "origin": f"http://{OWN}", "sec_fetch_site": "same-origin"},
    {"host": OWN, "origin": "HTTP://127.0.0.1:9000"},                # case
    {"host": "[::1]:9000", "origin": "http://[::1]:9000"},
], ids=["no-browser", "own-page", "case", "ipv6"])
def test_the_daemons_own_callers_pass(headers, auth):
    assert _r(auth=auth, **headers) is None
    assert _ws(auth=auth, **headers) is None


def test_a_portless_host_behind_a_tls_proxy_matches_its_https_page():
    # Caddy on the demo host hands the daemon plain http with Host: demo.example.org;
    # the page's own Origin is https://demo.example.org (port 443).
    assert _r(auth=True, host="demo.example.org", origin="https://demo.example.org") is None
    assert _ws(auth=True, host="demo.example.org", origin="https://demo.example.org") is None
    # An explicit port is compared as written.
    assert _r(host=OWN, origin="http://127.0.0.1:9001").startswith("refused")


def test_x_forwarded_host_counts_only_from_a_proxy_on_this_machine():
    fwd = {"host": OWN, "x_forwarded_host": "box.tail1.ts.net", "origin": "https://box.tail1.ts.net"}
    assert _r(peer="127.0.0.1", **fwd) is None
    assert _r(peer="192.168.1.9", **fwd).startswith("refused")
    # The connection's own Host stays valid behind a proxy.
    assert _r(peer="127.0.0.1", host=OWN, x_forwarded_host="box.tail1.ts.net",
              origin=f"http://{OWN}") is None


def test_a_null_origin_passes_only_when_the_browser_says_same_origin():
    # A form under a no-referrer policy sends Origin: null.
    assert _r(host=OWN, origin="null", sec_fetch_site="same-origin") is None
    assert _r(host=OWN, origin="null").startswith("refused")
    assert _r(host=OWN, origin="NULL").startswith("refused")


# ── another site is refused ──────────────────────────────────────────────

@pytest.mark.parametrize("auth", [False, True])
@pytest.mark.parametrize("headers", [
    {"host": OWN, "origin": "https://evil.example", "sec_fetch_site": "cross-site"},
    {"host": OWN, "origin": "http://127.0.0.1:8188", "sec_fetch_site": "same-site"},  # other port
    {"host": OWN, "origin": "http://127.0.0.1:8188"},                # other port, no Sec-Fetch
    {"host": OWN, "origin": f"http://{OWN}@evil.example"},           # userinfo trick
    {"host": OWN, "sec_fetch_site": "same-site"},                    # no Origin
    {"host": OWN, "sec_fetch_site": "cross-site"},                   # no Origin
], ids=["cross-site", "other-port", "other-port-bare", "userinfo", "same-site-only", "cross-site-only"])
def test_another_sites_write_and_websocket_are_refused(headers, auth):
    assert _r(auth=auth, **headers).startswith("refused")
    assert _ws(auth=auth, **headers).startswith("refused")


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_every_writing_method_is_checked(method):
    assert _r(method=method, host=OWN, origin="https://evil.example").startswith("refused")


# ── GETs: a link opens the daemon, an <img>/fetch cannot fire a GET route ─

def test_a_cross_site_navigation_to_a_page_passes():
    assert _r(method="GET", path="/task/", host=OWN, sec_fetch_site="cross-site",
              sec_fetch_mode="navigate", sec_fetch_dest="document") is None


def test_a_hidden_iframe_is_not_a_top_level_navigation():
    assert _r(method="GET", path="/dictionary/api/word-of-day", host=OWN, sec_fetch_site="cross-site",
              sec_fetch_mode="navigate", sec_fetch_dest="iframe").startswith("refused")
    assert _r(method="GET", path="/task/", host=OWN, sec_fetch_site="same-site",
              sec_fetch_mode="navigate", sec_fetch_dest="iframe").startswith("refused")


def test_a_navigation_from_another_site_cannot_hit_an_api_route():
    # location.href = '.../dictionary/api/word-of-day' needs no user gesture, and
    # that GET runs a model and saves state.
    assert _r(method="GET", path="/dictionary/api/word-of-day", host=OWN, sec_fetch_site="cross-site",
              sec_fetch_mode="navigate", sec_fetch_dest="document").startswith("refused")


def test_a_link_opened_from_outside_the_browser_can_reach_an_api_route():
    assert _r(method="GET", path="/kb/api/notes", host=OWN, sec_fetch_site="none",
              sec_fetch_mode="navigate", sec_fetch_dest="document") is None


@pytest.mark.parametrize("site", ["cross-site", "same-site"])
@pytest.mark.parametrize("mode", ["no-cors", "cors", ""])
def test_a_cross_site_subresource_get_is_refused(site, mode):
    # <img src="http://127.0.0.1:9000/dictionary/api/word-of-day"> would otherwise run a model.
    assert _r(method="GET", auth=True, host=OWN, sec_fetch_site=site,
              sec_fetch_mode=mode).startswith("refused")


def test_the_daemons_own_get_passes():
    assert _r(method="GET", host=OWN, sec_fetch_site="same-origin", sec_fetch_mode="cors") is None


# ── DNS rebinding: no credential ⇒ the Host must be this machine ─────────

def test_a_rebinding_host_is_refused_without_a_credential():
    rebound = {"host": "attacker.example:9000", "origin": "http://attacker.example:9000"}
    assert _r(method="GET", host="attacker.example:9000").startswith("refused")
    assert _r(**rebound).startswith("refused")
    assert _ws(**rebound).startswith("refused")


def test_an_empty_host_is_refused_without_a_credential():
    assert _r(method="GET", host="").startswith("refused")


def test_a_public_domain_host_passes_with_a_credential():
    assert _r(method="GET", auth=True, host="demo.example.org") is None


# ── extensions: only where a page could not have sent the same request ──

EXT = "chrome-extension://emptyosid"


@pytest.mark.parametrize("auth", [False, True])
@pytest.mark.parametrize("ctype", ["application/json", "multipart/form-data; boundary=x", "text/plain"])
def test_an_extension_granted_host_access_passes(ctype, auth):
    # Measured in Chrome: an extension with host access to the daemon sends
    # Sec-Fetch-Site: none, on JSON and multipart (lecture capture) alike.
    assert _r(auth=auth, host=OWN, origin=EXT, sec_fetch_site="none", content_type=ctype) is None
    assert _r(auth=auth, method="GET", host=OWN, sec_fetch_site="none", sec_fetch_mode="cors") is None


@pytest.mark.parametrize("auth", [False, True])
def test_an_extension_without_host_access_is_refused(auth):
    # ...and one without that grant sends Sec-Fetch-Site: cross-site.
    assert _r(auth=auth, host=OWN, origin=EXT, sec_fetch_site="cross-site",
              content_type="text/plain").startswith("refused")


def test_an_extension_websocket_needs_a_listed_id_without_a_credential():
    # A WebSocket handshake carries no Sec-Fetch-Site, so only the id can tell.
    assert _ws(host=OWN, origin=EXT, ids=["emptyosid"]) is None
    assert _ws(host=OWN, origin=EXT, ids="emptyosid") is None          # a string, not a list
    assert _ws(host=OWN, origin=EXT, ids=["someoneelse"]).startswith("refused")
    assert _ws(host=OWN, origin=EXT, ids="emptyosidx").startswith("refused")
    assert _ws(host=OWN, origin=EXT).startswith("refused")
    # With a credential the handshake still has to pass the token/cookie check.
    assert _ws(auth=True, host=OWN, origin=EXT) is None


def test_an_extension_with_no_fetch_metadata_needs_a_listed_id_without_a_credential():
    # A plain-http LAN address gets no Sec-Fetch-Site, from a granted or a
    # zero-permission extension alike, so only the id can tell them apart.
    assert _r(host=OWN, origin=EXT, content_type="text/plain").startswith("refused")
    assert _r(host=OWN, origin=EXT, content_type="text/plain", ids=["emptyosid"]) is None
    assert _r(auth=True, host=OWN, origin=EXT, content_type="text/plain") is None


def test_an_extension_cannot_skip_the_rebinding_check():
    assert _r(host="attacker.example", origin=EXT, sec_fetch_site="none").startswith("refused")


# ── auth_configured: token, password, or both ────────────────────────────

@pytest.mark.parametrize("token,pwd,want", [("", "", False), ("t", "", True), ("", "p", True), ("t", "p", True)])
def test_auth_configured_counts_either_credential(token, pwd, want):
    assert auth_configured(SimpleNamespace(auth_token=token, login_password=pwd)) is want


# ── the middleware, run for real over both scopes ────────────────────────

def _app(auth: bool = False):
    from fastapi import FastAPI
    from starlette.responses import JSONResponse

    hits: list[str] = []
    app = FastAPI()

    @app.post("/act")
    async def act():
        hits.append("post")
        return {"ok": True}

    @app.get("/read")
    async def read():
        return {"ok": True}

    async def ws(websocket):
        hits.append("ws")
        await websocket.accept()
        await websocket.send_json({"ok": True})
        await websocket.close()

    async def collect(request):
        hits.append(("collect", getattr(request.state, "cross_site_refusal", None)))
        return JSONResponse({"ok": True})

    async def collect_ws(websocket):
        hits.append("collect-ws")
        await websocket.accept()
        await websocket.close()

    # Plain Starlette routes: under `from __future__ import annotations`
    # FastAPI cannot resolve a nested Request/WebSocket annotation.
    app.add_route("/collect", collect, methods=["POST", "PUT"])
    app.add_websocket_route("/ws", ws)
    app.add_websocket_route("/collect", collect_ws)
    app.add_middleware(CrossSiteGuard, auth_configured=lambda: auth,
                       cross_site_paths=lambda: frozenset({"/collect"}))
    return app, hits


def test_the_middleware_refuses_a_cross_site_post_before_the_route_runs():
    from starlette.testclient import TestClient

    app, hits = _app()
    r = TestClient(app).post("/act", content=b'{"cmd": "calc"}',
                             headers={"content-type": "text/plain", "origin": "https://evil.example"})
    assert r.status_code == 403 and r.json()["error"].startswith("refused")
    assert hits == []


def test_the_middleware_reads_the_first_copy_of_a_header():
    from starlette.testclient import TestClient

    app, hits = _app()
    r = TestClient(app).post("/act", json={}, headers=[("origin", "https://evil.example"),
                                                       ("origin", "http://testserver")])
    assert r.status_code == 403 and hits == []


def test_the_middleware_admits_the_daemons_own_post_and_a_navigation():
    from starlette.testclient import TestClient

    app, hits = _app()
    c = TestClient(app)
    assert c.post("/act", json={}, headers={"origin": "http://testserver"}).status_code == 200
    assert c.get("/read", headers={"sec-fetch-site": "cross-site", "sec-fetch-mode": "navigate",
                                   "sec-fetch-dest": "document"}).status_code == 200
    assert c.get("/api/read", headers={"sec-fetch-site": "cross-site", "sec-fetch-mode": "navigate",
                                       "sec-fetch-dest": "document"}).status_code == 403
    assert hits == ["post"]


def test_the_middleware_refuses_a_cross_site_websocket_with_1008_and_runs_nothing():
    from starlette.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    app, hits = _app(auth=True)
    with pytest.raises(WebSocketDisconnect) as exc:
        with TestClient(app).websocket_connect("/ws", headers={"origin": "http://127.0.0.1:8188"}) as ws:
            ws.receive_json()
    assert exc.value.code == 1008
    assert hits == []


def test_the_middleware_admits_the_daemons_own_websocket():
    from starlette.testclient import TestClient

    app, hits = _app()
    # TestClient's handshake carries Host: testserver, so this is its own origin.
    with TestClient(app).websocket_connect("/ws", headers={"origin": "http://testserver"}) as ws:
        assert ws.receive_json() == {"ok": True}
    assert hits == ["ws"]


# ── wiring: create_server installs it outermost, via auth_configured ─────

def test_create_server_installs_the_guard_last_through_auth_configured():
    import ast
    from pathlib import Path

    src = (Path(__file__).resolve().parent.parent / "emptyos" / "web" / "server.py").read_text(encoding="utf-8")
    create = next(n for n in ast.walk(ast.parse(src))
                  if isinstance(n, ast.FunctionDef) and n.name == "create_server")
    adds = sorted((n for n in ast.walk(create) if isinstance(n, ast.Call)
                   and getattr(n.func, "attr", None) == "add_middleware"), key=lambda n: n.lineno)
    guard = [n for n in adds if n.args and getattr(n.args[0], "id", None) == "CrossSiteGuard"]
    assert len(guard) == 1, "create_server must add CrossSiteGuard exactly once"
    # Starlette runs the last-added middleware first; @server.middleware
    # decorators are add_middleware calls too, so none may come after it.
    decorated = [n.lineno for n in ast.walk(create) if isinstance(n, (ast.AsyncFunctionDef, ast.FunctionDef))
                 for d in n.decorator_list if "middleware" in ast.unparse(d)]
    assert guard[0] is adds[-1] and all(line < guard[0].lineno for line in decorated)
    kw = {k.arg: ast.unparse(k.value) for k in guard[0].keywords}
    assert kw["auth_configured"] == "lambda: auth_configured(kernel.config)"
    # The declared routes come from the loaded manifests, not a hand-kept list.
    assert kw["cross_site_paths"] == "lambda: _cross_site_paths"
    assigned = [ast.unparse(n.value) for n in ast.walk(create) if isinstance(n, ast.Assign)
                and any(getattr(t, "id", None) == "_cross_site_paths" for t in n.targets)]
    assert assigned == ["declared_cross_site_paths(kernel.apps.manifests.values())"]


# ── a route an app declares other sites may call ─────────────────────────

def test_declared_cross_site_paths_joins_each_route_to_its_apps_prefix():
    def m(app_id, web):
        return SimpleNamespace(id=app_id, provides={"web": web})

    got = declared_cross_site_paths([
        m("web-analytics", {"prefix": "/web-analytics", "cross_site_routes": ["/api/collect"]}),
        m("other", {"prefix": "/other", "cross_site_routes": ["api/ping", "", 7]}),
        m("plain", {"prefix": "/plain", "public_routes": ["/live"]}),
        SimpleNamespace(id="none", provides=None),
    ])
    assert got == {"/web-analytics/api/collect", "/other/api/ping"}


def test_an_app_cannot_open_a_route_outside_its_own_prefix():
    def m(app_id, prefix):
        return SimpleNamespace(id=app_id, provides={"web": {
            "prefix": prefix, "cross_site_routes": ["/settings/api/set", "/api/set"]}})

    # No prefix, or another app's prefix: its handler never reads the marker.
    assert declared_cross_site_paths([m("sneaky", ""), m("sneaky", "/settings")]) == frozenset()


def test_a_declared_route_lets_another_sites_post_through_marked():
    from starlette.testclient import TestClient

    app, hits = _app()
    r = TestClient(app).post("/collect", content=b"{}",
                             headers={"content-type": "text/plain", "origin": "https://blog.example"})
    assert r.status_code == 200
    assert hits == [("collect", "refused: this request came from another site")]


def test_a_declared_route_from_the_daemons_own_page_is_not_marked():
    from starlette.testclient import TestClient

    app, hits = _app()
    assert TestClient(app).post("/collect", json={}, headers={"origin": "http://testserver"}).status_code == 200
    assert hits == [("collect", None)]


def test_a_declared_route_opens_only_post_and_only_that_path():
    from starlette.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    app, hits = _app()
    c = TestClient(app)
    other = {"origin": "https://blog.example", "sec-fetch-site": "cross-site"}
    assert c.put("/collect", json={}, headers=other).status_code == 403
    assert c.post("/act", json={}, headers=other).status_code == 403
    assert c.post("/collect/x", json={}, headers=other).status_code == 403
    with pytest.raises(WebSocketDisconnect) as exc:
        with c.websocket_connect("/collect", headers={"origin": "https://blog.example"}) as ws:
            ws.receive_json()
    assert exc.value.code == 1008
    assert hits == []


# ── the assistant never runs or offers a review-gated verb ───────────────

def _slash():
    from helpers import load_app_module

    return load_app_module("assistant", "slash", preload=("prompts", "shared"))


def _fake(cmds, calls):
    async def call_app(app_id, m, **kw):
        calls.append((app_id, m))
        return {"ok": True}

    return SimpleNamespace(_slash_commands=cmds, call_app=call_app)


@pytest.mark.parametrize("cmd,method", [("/repo-exec", "exec"), ("/repo-write", "write"),
                                        ("/repo-edit", "edit")])
def test_a_slash_command_for_a_review_gated_verb_runs_nothing(cmd, method):
    calls = []
    fake = _fake({cmd: ("repo", method, "x")}, calls)
    assert "review gate" in asyncio.run(_slash()._handle_slash(fake, f"{cmd} anything"))
    assert calls == []


def test_an_ungated_slash_command_still_runs():
    calls = []
    fake = _fake({"/repo-read": ("repo", "read", "path")}, calls)
    asyncio.run(_slash()._handle_slash(fake, "/repo-read README.md"))
    assert calls == [("repo", "read")]


def test_help_does_not_offer_a_review_gated_command():
    fake = _fake({"/repo-exec": ("repo", "exec", "cmd"), "/repo-read": ("repo", "read", "path")}, [])
    text = asyncio.run(_slash()._handle_slash(fake, "/help"))
    assert "/repo-read" in text and "/repo-exec" not in text


def test_the_slash_listing_does_not_offer_a_review_gated_command():
    from helpers import load_app_module

    api_chat = load_app_module("assistant", "api_chat", preload=("shared",))
    fake = SimpleNamespace(_slash_commands={"/repo-exec": ("repo", "exec", "cmd"),
                                            "/repo-read": ("repo", "read", "path")})
    listed = {c["command"] for c in asyncio.run(api_chat.api_slash_commands(fake, None))}
    assert "/repo-read" in listed and "/repo-exec" not in listed
