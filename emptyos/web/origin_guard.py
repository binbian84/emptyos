"""Cross-site guard: no other web page may drive the daemon.

Any page open in the user's browser can send the daemon a request it never
made: a `text/plain` POST is a CORS "simple request" with no preflight, and
Starlette's `request.json()` parses its body anyway; an `<img src>` fires a
GET; a WebSocket is not subject to CORS at all. On a daemon with no credential
that ran host code directly (`/run/api/execute`, `/api/cli`, the generic app
RPC, rooms, runbook, the agent's Bash over its chat socket). With a credential
it still did from any page on ANOTHER PORT of the same machine (ComfyUI on
:8188, a local `http.server`): those pages are same-site to `127.0.0.1:9000`,
so the SameSite=Lax session cookie rides along. Per-route checks could not
keep up with that surface, so the rule sits in front of every request,
outermost, and refuses before any app is lazy-loaded (2026-11-24).

What it trusts: the daemon's own origin, so anything the daemon serves on it
(including content an app chose to serve unsandboxed) is trusted like the
daemon's own pages. Clients that are not browser pages send neither `Origin`
nor `Sec-Fetch-Site` (the CLI, the Android app, webhooks, tests) and pass.

The rule:

- Every request (GETs too) on a daemon with no credential needs a `Host` that
  names this machine or the private network: a DNS-rebinding page is
  same-origin to the browser, so only its `Host` gives it away. With a
  credential a rebound page carries no cookie, and a public deployment's
  `Host` is a public domain, so this half is skipped there.
- A GET/HEAD/OPTIONS marked `cross-site`/`same-site` by `Sec-Fetch-Site` passes
  only as a top-level navigation to a page (`Sec-Fetch-Mode: navigate`,
  `Sec-Fetch-Dest: document`, a path with no `/api/`), so a link or a bookmark
  still opens the daemon while an `<img>`, a `fetch`, a hidden `<iframe>` or a
  script-driven navigation cannot fire a GET route that writes or spends. A
  link opened from outside the browser sends `none` and is unaffected.
- Any other method, and every WebSocket handshake:
  - `Sec-Fetch-Site` of `cross-site`/`same-site` is refused (a page cannot
    forge it; `same-site` is what catches another port). Measured in Chrome
    (2026-11-24): an extension the user granted host access to the daemon
    sends `none`, one without that grant sends `cross-site`, so this one rule
    admits the EmptyOS extension (multipart uploads included) and refuses an
    extension with no access;
  - an extension's WebSocket handshake carries no `Sec-Fetch-Site` (measured),
    and neither does any request to a plain-http LAN address, so on a daemon
    with no credential an extension origin without `Sec-Fetch-Site: none` must
    be listed in `[network] extension_ids`; with a credential the request's
    own token/cookie check follows;
  - `Origin` must be the daemon's own address: the `Host` the request came to
    (an explicit port compared as written, a missing one taken as the default
    for the Origin's scheme, since a TLS proxy may hand the daemon plain http),
    or, from a proxy on this machine (a loopback peer), its `X-Forwarded-Host`.
    `null` passes only when the browser also says `same-origin` (a form under
    a no-referrer policy sends `null`).

What it cannot see: a browser sends Fetch Metadata only to https,
`localhost` and `127.0.0.1`, and Safari before 16.4 sends none. Reached over
plain http at a LAN or tailnet IP, a cross-site GET looks like the daemon's
own, so the GET rule rests on credentials there. A route that writes to the
vault or spends must therefore be a POST (`tests/test_unit_mutating_get_routes.py`
pins the three that were GETs, 2026-11-24).

The one opening: an app may name POST routes that other sites are meant to call
in `[provides.web] cross_site_routes` (the web-analytics beacon collector),
under its own prefix `/<app id>` only. Such a request is not refused here, for
any reason (another site, or a wrong `Host` on a daemon with no credential); it
is let through with `request.state.cross_site_refusal` set to the reason it
would have been refused, and the route itself must refuse it unless the user
has turned that on. An exact path, POST only, never a WebSocket.

Headers are read first-copy-wins, as Starlette's `headers.get` reads them;
`refusal()` expects lower-case header names (the middleware supplies them).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping
from urllib.parse import urlsplit

_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_EXTENSION_SCHEME = "chrome-extension://"
_DEFAULT_PORTS = {"http": "80", "https": "443", "ws": "80", "wss": "443"}
_LOOPBACK_PEERS = frozenset({"127.0.0.1", "::1", "localhost"})


def auth_configured(config) -> bool:
    """True when the daemon has a credential: a token, a password, or both."""
    return bool(getattr(config, "auth_token", "") or getattr(config, "login_password", ""))


def declared_cross_site_paths(manifests) -> frozenset[str]:
    """Full paths of every `[provides.web] cross_site_routes` entry, prefix included.

    Only under the app's own prefix, `/<its id>`: a manifest with an empty
    prefix, or one naming another app's, cannot open a route it does not own
    (whose handler would never check `cross_site_refusal`).
    """
    paths = set()
    for manifest in manifests:
        web = (getattr(manifest, "provides", None) or {}).get("web", {}) or {}
        prefix = web.get("prefix", "") or ""
        if not prefix or prefix != "/" + str(getattr(manifest, "id", "") or ""):
            continue
        for route in web.get("cross_site_routes", []) or []:
            if isinstance(route, str) and route:
                paths.add(prefix + (route if route.startswith("/") else "/" + route))
    return frozenset(paths)


def _netloc(value: str, scheme: str) -> str:
    """`host:port`, lower-cased, the default port of `scheme` written out."""
    value = value.strip().lower()
    if not value:
        return ""
    if "://" not in value:
        value = f"{scheme}://{value}"
    try:
        parts = urlsplit(value)
        host, port = parts.hostname or "", parts.port
    except ValueError:
        return ""
    if not host:
        return ""
    if ":" in host:
        host = f"[{host}]"
    return f"{host}:{port or _DEFAULT_PORTS.get(parts.scheme, '80')}"


def refusal(
    *,
    kind: str,
    method: str,
    headers: Mapping[str, str],
    auth_configured: bool,
    path: str = "/",
    peer: str = "",
    extension_ids: Iterable[str] | str = (),
) -> str | None:
    """Why this request must be refused, or None.

    `kind` is "http" or "websocket"; `peer` the socket peer's address.
    """
    get = headers.get
    host = (get("host") or "").strip().lower()
    site = (get("sec-fetch-site") or "").strip().lower()
    other_site = site in ("cross-site", "same-site")

    if not auth_configured:
        from emptyos.capabilities.consent import host_is_local

        if not host or not host_is_local(host):
            return "refused: use this computer's own address for the daemon"

    if kind == "http" and method.upper() in _SAFE_METHODS:
        if not other_site:
            return None
        top_level = ((get("sec-fetch-mode") or "").strip().lower() == "navigate"
                     and (get("sec-fetch-dest") or "").strip().lower() == "document")
        if top_level and "/api/" not in path:
            return None
        return "refused: another site cannot load this"

    if other_site:
        return "refused: this request came from another site"
    origin = (get("origin") or "").strip().lower()
    if origin.startswith(_EXTENSION_SCHEME):
        # `none` = the user granted this extension host access to the daemon.
        # No Fetch Metadata at all (plain-http LAN address, older browsers)
        # proves nothing, so it is treated like a WebSocket below.
        if auth_configured or (kind == "http" and site == "none"):
            return None
        if isinstance(extension_ids, str):
            extension_ids = [extension_ids]
        ext_id = origin[len(_EXTENSION_SCHEME):].strip("/")
        if ext_id in {i.strip().lower() for i in extension_ids}:
            return None
        return "refused: add this extension's id to [network] extension_ids"
    if not origin:
        return None
    if origin == "null":
        return None if site == "same-origin" else "refused: this request came from a page with no origin"
    origin_scheme = urlsplit(origin).scheme
    own = {_netloc(host, origin_scheme)}
    if peer in _LOOPBACK_PEERS:
        own.add(_netloc(get("x-forwarded-host") or "", origin_scheme))
    own.discard("")
    if _netloc(origin, origin_scheme) in own:
        return None
    return "refused: this request came from another site"


class CrossSiteGuard:
    """Pure ASGI middleware applying `refusal` to http and websocket scopes.

    Pure ASGI rather than BaseHTTPMiddleware because the latter never sees a
    WebSocket, and the WebSocket is the door with no CORS at all.
    """

    def __init__(self, app, *, auth_configured: Callable[[], bool],
                 extension_ids: Callable[[], Iterable[str]] = lambda: (),
                 cross_site_paths: Callable[[], Iterable[str]] = lambda: ()):
        self.app = app
        self._auth_configured = auth_configured
        self._extension_ids = extension_ids
        self._cross_site_paths = cross_site_paths

    async def __call__(self, scope, receive, send):
        kind = scope.get("type")
        if kind not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        headers: dict[str, str] = {}
        for k, v in scope.get("headers") or []:
            headers.setdefault(k.decode("latin-1").lower(), v.decode("latin-1"))
        client = scope.get("client") or ("", 0)
        why = refusal(
            kind=kind,
            method=scope.get("method", "GET"),
            headers=headers,
            auth_configured=self._auth_configured(),
            path=scope.get("path", "/"),
            peer=str(client[0] or ""),
            extension_ids=self._extension_ids(),
        )
        if why is None:
            return await self.app(scope, receive, send)
        if (kind == "http" and scope.get("method") == "POST"
                and scope.get("path") in set(self._cross_site_paths())):
            # A route its app declares is meant to be called by other sites
            # (`[provides.web] cross_site_routes`). It goes through marked, and
            # the route decides whether it accepts a request from another site.
            scope.setdefault("state", {})["cross_site_refusal"] = why
            return await self.app(scope, receive, send)
        if kind == "websocket":
            # Closing before accept answers the handshake with 403.
            await send({"type": "websocket.close", "code": 1008, "reason": why})
            return
        body = json.dumps({"error": why}).encode()
        await send({
            "type": "http.response.start",
            "status": 403,
            "headers": [(b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode())],
        })
        await send({"type": "http.response.body", "body": body})
