"""The proxy a confined browser context is put behind (plugins/playwright/confine_proxy.py).

No browser: plain sockets speak to the proxy the way a browser would, and a
loopback server records what the proxy let through. The address rule is tested
on its own, with the real resolver replaced only where a name must resolve.

The proxy is the whole boundary between an unread page and this machine, so
the tests that matter most are the refusals: each is checked by the server
behind having heard nothing.
"""

from __future__ import annotations

import asyncio
import socket

import pytest

from plugins.playwright import confine_proxy
from plugins.playwright.confine_proxy import (
    ConfineProxy,
    local_networks,
    parse_request_line,
    public_addresses,
)


def _answers(*addresses):
    """A resolver that answers every name with these addresses."""
    def resolve(_name, _port, **_kw):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 0)) for address in addresses]
    return resolve


@pytest.mark.parametrize("host", [
    "127.0.0.1", "127.1", "0x7f.0.0.1", "0177.0.0.1", "2130706433", "127.0.0.1.", "0.0.0.0",
    "::1", "[::1]", "::ffff:127.0.0.1", "::", "fe80::1", "fe80::1%eth0", "fc00::1",
    "10.0.0.5", "172.16.0.1", "192.168.1.10", "169.254.169.254", "100.64.0.1", "224.0.0.1", "239.255.255.250",
    "255.255.255.255", "240.0.0.1", "ff02::1", "192.0.2.1", "198.18.0.1",
    # Public by Python's table, and a way back to a machine all the same.
    "168.63.129.16", "192.0.0.9", "192.88.99.1", "2001:20::1", "2001:0:4136:e378:8000:63bf:3fff:fdd2",
    "2002:7f00:1::", "64:ff9b::7f00:1", "64:ff9b:1::a00:1", "::127.0.0.1",
    "", " ", "0x7f.0.0.\N{SUPERSCRIPT ONE}", "127.0.0.1\N{SOFT HYPHEN}", "ex\N{LATIN SMALL LETTER A WITH ACUTE}mple.test",
])
def test_an_address_on_this_machine_or_the_network_behind_it_is_never_usable(host):
    def must_not_resolve(*_a, **_kw):
        raise AssertionError(f"{host!r} was handed to the resolver instead of being judged as written")
    resolve = must_not_resolve if host.strip() and host.isascii() else _answers("93.184.216.34")
    assert public_addresses(host, resolve=resolve) == []


@pytest.mark.parametrize(("host", "expected"), [
    ("93.184.216.34", ["93.184.216.34"]),
    ("2606:2800:220:1:248:1893:25c8:1946", ["2606:2800:220:1:248:1893:25c8:1946"]),
    ("[2606:2800:220:1:248:1893:25c8:1946]", ["2606:2800:220:1:248:1893:25c8:1946"]),
    ("1.1.1.1.", ["1.1.1.1"]),
])
def test_a_public_address_is_used_as_written(host, expected):
    assert public_addresses(host, resolve=_answers("127.0.0.1")) == expected


def test_a_name_is_usable_only_when_every_address_it_resolves_to_is_public():
    assert public_addresses("cdn.example", resolve=_answers("93.184.216.34", "93.184.216.35")) == [
        "93.184.216.34", "93.184.216.35"]
    assert public_addresses("CDN.Example.", resolve=_answers("93.184.216.34", "93.184.216.34")) == ["93.184.216.34"]
    for private in ("127.0.0.1", "10.0.0.5", "::1", "::ffff:10.0.0.5", "169.254.169.254", "100.64.0.1"):
        assert public_addresses("rebind.example", resolve=_answers("93.184.216.34", private)) == [], private
        assert public_addresses("rebind.example", resolve=_answers(private)) == [], private
    assert public_addresses("empty.example", resolve=_answers()) == []


def test_a_name_that_will_not_resolve_is_not_usable():
    def fails(*_a, **_kw):
        raise OSError("getaddrinfo failed")
    assert public_addresses("no-such-name.invalid", resolve=fails) == []


def test_the_real_resolver_refuses_the_names_for_this_machine():
    assert public_addresses("localhost") == []


@pytest.mark.parametrize(("line", "expected"), [
    ("CONNECT cdn.example:443 HTTP/1.1", ("CONNECT", "cdn.example", 443, "")),
    ("connect cdn.example:8443 HTTP/1.1", ("CONNECT", "cdn.example", 8443, "")),
    ("CONNECT [::1]:443 HTTP/1.1", ("CONNECT", "::1", 443, "")),
    ("GET http://cdn.example/a/b?c=1&d=2 HTTP/1.1", ("GET", "cdn.example", 80, "/a/b?c=1&d=2")),
    ("POST http://cdn.example:8080 HTTP/1.1", ("POST", "cdn.example", 8080, "/")),
    ("GET HTTP://CDN.Example/x HTTP/1.0", ("GET", "cdn.example", 80, "/x")),
    ("GET http://[::1]:99/x HTTP/1.1", ("GET", "::1", 99, "/x")),
    # Not what a browser sends a proxy, or two readings of one line.
    ("GET /x HTTP/1.1", None),
    ("GET https://cdn.example/ HTTP/1.1", None),
    ("GET ftp://cdn.example/ HTTP/1.1", None),
    ("GET http://user:pw@cdn.example/ HTTP/1.1", None),
    ("GET http://cdn.example@127.0.0.1/ HTTP/1.1", None),
    ("GET http://cdn.example:99999/ HTTP/1.1", None),
    ("GET http://cdn.example:x/ HTTP/1.1", None),
    ("GET http:///x HTTP/1.1", None),
    ("CONNECT cdn.example HTTP/1.1", None),
    ("CONNECT cdn.example:https HTTP/1.1", None),
    ("CONNECT cdn.example:0 HTTP/1.1", None),
    ("CONNECT cdn.example:65536 HTTP/1.1", None),
    ("CONNECT cdn.example:65535 HTTP/1.1", ("CONNECT", "cdn.example", 65535, "")),
    ("CONNECT :443 HTTP/1.1", None),
    ("CONNECT cdn.example:\N{SUPERSCRIPT ONE} HTTP/1.1", None),
    ("GET http://cdn.example/ extra HTTP/1.1", None),
    ("GET http://cdn.example/", None),
    ("GET http://cdn.example/ SPDY/3", None),
    ("", None),
])
def test_how_a_request_line_is_read(line, expected):
    assert parse_request_line(line) == expected


# ───────────────────────────── a live proxy, plain sockets ───────────────────


class _Upstream:
    """A loopback server that records each request head and answers 200."""

    def __init__(self):
        self.heard: list[str] = []
        self.port = 0
        self._server = None

    async def start(self):
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def _serve(self, reader, writer):
        try:
            head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1")
            self.heard.append(head)
            body = b""
            if "content-length: 5" in head.lower():
                body = await reader.readexactly(5)
            answer = b"heard:" + body
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\nConnection: close\r\n\r\n" % len(answer) + answer)
            await writer.drain()
        except (asyncio.IncompleteReadError, OSError):
            pass
        finally:
            writer.close()

    async def close(self):
        self._server.close()


async def _say(proxy_port, payload: bytes) -> bytes:
    reader, writer = await asyncio.open_connection("127.0.0.1", proxy_port)
    writer.write(payload)
    await writer.drain()
    try:
        async with asyncio.timeout(10):
            return await reader.read()
    finally:
        writer.close()


def _through_a_proxy(scenario, *, web_names=("web.test",)):
    """Run ``scenario(proxy_port, upstream, refused)`` against a live proxy in
    which only ``web_names`` resolve to the loopback upstream; every other host
    gets the real rule."""
    async def run():
        upstream = await _Upstream().start()
        refused: list = []

        def addresses(host):
            return ["127.0.0.1"] if host in web_names else public_addresses(host)

        proxy = ConfineProxy(on_refuse=lambda why, target: refused.append((why, target)), addresses=addresses)
        port = await proxy.start()
        try:
            return await scenario(port, upstream, refused), upstream, refused
        finally:
            await proxy.close()
            await upstream.close()
    return asyncio.run(run())


def test_a_request_to_the_web_is_forwarded_once_in_origin_form_without_proxy_headers():
    async def scenario(port, upstream, _refused):
        return await _say(port, (
            f"POST http://web.test:{upstream.port}/a/b?c=1 HTTP/1.1\r\nHost: web.test:{upstream.port}\r\n"
            "Proxy-Connection: keep-alive\r\nProxy-Authorization: Basic eDp5\r\nConnection: keep-alive\r\n"
            "Keep-Alive: timeout=5\r\nX-Kept: yes\r\nContent-Length: 5\r\n\r\nhello").encode())
    answer, upstream, refused = _through_a_proxy(scenario)
    assert answer.startswith(b"HTTP/1.1 200 OK") and answer.endswith(b"heard:hello")
    (head,) = upstream.heard
    lines = head.strip().split("\r\n")
    assert lines[0] == "POST /a/b?c=1 HTTP/1.1"
    assert sorted(lines[1:]) == sorted([
        f"Host: web.test:{upstream.port}", "X-Kept: yes", "Content-Length: 5", "Connection: close"])
    assert refused == []


@pytest.mark.parametrize("port_asked", [80, 443, 8080, 8443])
def test_no_port_is_let_through_unchecked(port_asked):
    """Refused before anything is connected, so whether something listens there does not matter."""
    async def scenario(port, _upstream, _refused):
        plain = await _say(port, f"GET http://127.0.0.1:{port_asked}/ HTTP/1.1\r\nHost: x\r\n\r\n".encode())
        tunnel = await _say(port, f"CONNECT 192.168.1.1:{port_asked} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
        return plain, tunnel
    (plain, tunnel), _upstream, refused = _through_a_proxy(scenario)
    assert plain.startswith(b"HTTP/1.1 403 ") and tunnel.startswith(b"HTTP/1.1 403 ")
    assert refused == [("not a public web address", f"127.0.0.1:{port_asked}"),
                       ("not a public web address", f"192.168.1.1:{port_asked}")]


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "0x7f.0.0.1", "2130706433", "[::1]", "127.1", "0.0.0.0"])
def test_a_request_to_this_machine_is_refused_and_never_sent(host):
    async def scenario(port, upstream, _refused):
        plain = await _say(port, f"GET http://{host}:{upstream.port}/secret HTTP/1.1\r\nHost: x\r\n\r\n".encode())
        tunnel = await _say(port, f"CONNECT {host}:{upstream.port} HTTP/1.1\r\nHost: x\r\n\r\nGET /secret HTTP/1.1\r\n\r\n".encode())
        return plain, tunnel
    (plain, tunnel), upstream, refused = _through_a_proxy(scenario)
    assert plain.startswith(b"HTTP/1.1 403 ") and tunnel.startswith(b"HTTP/1.1 403 ")
    assert upstream.heard == []
    bare = host.strip("[]")
    assert refused == [("not a public web address", f"{bare}:{upstream.port}")] * 2


def test_a_tunnel_to_the_web_carries_bytes_both_ways():
    async def scenario(port, upstream, _refused):
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(f"CONNECT web.test:{upstream.port} HTTP/1.1\r\nHost: web.test\r\n\r\n".encode())
        async with asyncio.timeout(10):
            established = await reader.readuntil(b"\r\n\r\n")
        writer.write(b"GET /inside HTTP/1.1\r\nHost: web.test\r\n\r\n")
        await writer.drain()
        async with asyncio.timeout(10):
            answer = await reader.read()
        writer.close()
        return established, answer
    (established, answer), upstream, refused = _through_a_proxy(scenario)
    assert established == b"HTTP/1.1 200 Connection established\r\n\r\n"
    assert answer.endswith(b"heard:") and upstream.heard == ["GET /inside HTTP/1.1\r\nHost: web.test\r\n\r\n"]
    assert refused == []


def test_what_the_proxy_cannot_read_is_refused():
    async def scenario(port, upstream, _refused):
        return [await _say(port, line.encode() + b"\r\nHost: x\r\n\r\n") for line in (
            "GET /secret HTTP/1.1",
            f"GET http://web.test:{upstream.port}@127.0.0.1:{upstream.port}/secret HTTP/1.1",
            f"GET https://web.test:{upstream.port}/ HTTP/1.1",
        )]
    answers, upstream, refused = _through_a_proxy(scenario)
    assert all(answer.startswith(b"HTTP/1.1 403 ") for answer in answers) and upstream.heard == []
    assert [why for why, _ in refused] == ["a request the proxy cannot read"] * 3


def test_a_web_address_nothing_answers_at_is_a_bad_gateway_not_a_refusal():
    async def scenario(port, _upstream, _refused):
        closed = socket.socket()
        closed.bind(("127.0.0.1", 0))
        dead_port = closed.getsockname()[1]
        closed.close()
        return await _say(port, f"GET http://web.test:{dead_port}/ HTTP/1.1\r\nHost: x\r\n\r\n".encode())
    answer, _upstream, refused = _through_a_proxy(scenario)
    assert answer.startswith(b"HTTP/1.1 502 ") and refused == []


def test_the_address_rule_runs_off_the_event_loop():
    """It resolves DNS, and the loop it would block is the daemon's."""
    import threading
    seen: list = []

    async def run():
        def addresses(_host):
            seen.append(threading.get_ident())
            return []
        proxy = ConfineProxy(addresses=addresses)
        port = await proxy.start()
        try:
            await _say(port, b"GET http://cdn.example/ HTTP/1.1\r\nHost: x\r\n\r\n")
        finally:
            await proxy.close()
        return threading.get_ident()
    loop_thread = asyncio.run(run())
    assert seen and seen[0] != loop_thread


def test_lookups_use_threads_of_their_own_not_the_daemons():
    """On the loop's default executor one page's slow names held every thread
    the rest of the daemon runs asyncio.to_thread on."""
    import threading
    names: list = []

    async def run():
        def addresses(_host):
            names.append(threading.current_thread().name)
            return []
        proxy = ConfineProxy(addresses=addresses)
        port = await proxy.start()
        try:
            await asyncio.gather(*(_say(port, f"GET http://n{i}.example/ HTTP/1.1\r\nHost: x\r\n\r\n".encode())
                                   for i in range(12)))
        finally:
            await proxy.close()
    asyncio.run(run())
    assert len(names) == 12 and all(name.startswith("eos-confine-dns") for name in names)
    assert len(set(names)) <= confine_proxy.LOOKUP_THREADS == 4


def test_one_proxys_slow_names_do_not_delay_another_proxy():
    """Each review has its own proxy. On a shared pool one page's names made
    the next review wait 15.7 s to start."""
    import threading
    release = threading.Event()

    async def run():
        def never_answers(_host):
            release.wait(20)
            return []
        slow = ConfineProxy(addresses=never_answers)
        slow_port = await slow.start()
        stuck = [asyncio.ensure_future(_say(slow_port, f"GET http://n{i}.example/ HTTP/1.1\r\n\r\n".encode()))
                 for i in range(12)]
        await asyncio.sleep(0.3)
        began = asyncio.get_running_loop().time()
        quick = ConfineProxy(addresses=lambda host: [])
        port = await quick.start()
        answer = await _say(port, b"GET http://cdn.example/ HTTP/1.1\r\n\r\n")
        took = asyncio.get_running_loop().time() - began
        closing = asyncio.get_running_loop().time()
        await slow.close()
        closed_in = asyncio.get_running_loop().time() - closing
        release.set()
        await quick.close()
        await asyncio.gather(*stuck, return_exceptions=True)
        return answer, took, closed_in
    answer, took, closed_in = asyncio.run(run())
    release.set()
    assert answer.startswith(b"HTTP/1.1 403 ") and took < 2.0, took
    assert closed_in < 2.0, "closing does not wait for lookups still asking the resolver"


def test_a_proxys_own_networks_are_read_off_the_event_loop(monkeypatch):
    import threading
    seen: list = []
    monkeypatch.setattr(confine_proxy, "local_networks", lambda: seen.append(threading.get_ident()) or ())

    async def run():
        proxy = ConfineProxy()
        await proxy.start()
        await proxy.close()
        return threading.get_ident()
    loop_thread = asyncio.run(run())
    assert seen and seen[0] != loop_thread


def test_the_proxy_listens_on_loopback_only():
    async def run():
        proxy = ConfineProxy(addresses=lambda host: [])
        await proxy.start()
        try:
            return [sock.getsockname()[0] for sock in proxy._server.sockets]
        finally:
            await proxy.close()
    assert asyncio.run(run()) == ["127.0.0.1"]


def test_no_more_than_the_stated_number_of_connections_are_served_at_once(monkeypatch):
    monkeypatch.setattr(confine_proxy, "MAX_CLIENTS", 3)
    import threading
    gate, peak, live = threading.Event(), [0], [0]
    lock = threading.Lock()

    async def run():
        def addresses(_host):
            with lock:
                live[0] += 1
                peak[0] = max(peak[0], live[0])
            gate.wait(5)
            with lock:
                live[0] -= 1
            return []
        proxy = ConfineProxy(addresses=addresses)
        port = await proxy.start()
        try:
            asks = [asyncio.ensure_future(_say(port, f"GET http://n{i}.example/ HTTP/1.1\r\nHost: x\r\n\r\n".encode()))
                    for i in range(9)]
            await asyncio.sleep(0.6)
            gate.set()
            return await asyncio.gather(*asks)
        finally:
            gate.set()
            await proxy.close()
    answers = asyncio.run(run())
    assert peak[0] == 3 and all(answer.startswith(b"HTTP/1.1 403 ") for answer in answers)


def test_an_open_tunnel_holds_its_place_and_closing_frees_those_still_waiting(monkeypatch):
    """The cap is on connections being served, not only on lookups: a tunnel
    left open counts until it ends."""
    monkeypatch.setattr(confine_proxy, "MAX_CLIENTS", 2)

    async def run():
        upstream = await _Upstream().start()
        proxy = ConfineProxy(addresses=lambda host: ["127.0.0.1"])
        port = await proxy.start()

        async def tunnel():
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(f"CONNECT web.test:{upstream.port} HTTP/1.1\r\n\r\n".encode())
            await writer.drain()
            try:
                async with asyncio.timeout(1.0):
                    head = await reader.readuntil(b"\r\n\r\n")
            except TimeoutError:
                head = b""
            return head, reader, writer

        opened = [await tunnel() for _ in range(5)]
        established = [bool(head) for head, _r, _w in opened]
        async with asyncio.timeout(5):
            await proxy.close()
        async with asyncio.timeout(5):
            rests = [await reader.read() for _h, reader, _w in opened]
        for _h, _r, writer in opened:
            writer.close()
        await upstream.close()
        return established, rests, proxy._clients
    established, rests, clients = asyncio.run(run())
    assert established == [True, True, False, False, False]
    assert rests == [b""] * 5 and clients == set(), "the waiting three were let go, never served"


def test_a_connection_that_sends_no_request_is_dropped_and_closing_ends_open_tunnels(monkeypatch):
    monkeypatch.setattr(confine_proxy, "HEAD_TIMEOUT_S", 0.3)

    async def scenario(port, upstream, _refused):
        silent = await _say(port, b"GET http://web.test")          # never finishes its head
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(f"CONNECT web.test:{upstream.port} HTTP/1.1\r\n\r\n".encode())
        await reader.readuntil(b"\r\n\r\n")
        return silent, reader, writer

    async def run():
        upstream = await _Upstream().start()
        proxy = ConfineProxy(addresses=lambda host: ["127.0.0.1"])
        port = await proxy.start()
        silent, reader, writer = await scenario(port, upstream, None)
        async with asyncio.timeout(5):
            await proxy.close()
        async with asyncio.timeout(5):
            rest = await reader.read()
        writer.close()
        await upstream.close()
        return silent, rest, proxy._clients
    silent, rest, clients = asyncio.run(run())
    assert silent == b"" and rest == b"" and clients == set()


def test_a_request_dropped_unread_is_still_reported(monkeypatch):
    monkeypatch.setattr(confine_proxy, "HEAD_TIMEOUT_S", 0.3)

    async def scenario(port, _upstream, _refused):
        await _say(port, b"GET http://web.test")
        await _say(port, b"GET http://web.test/ HTTP/1.1\r\nX: " + b"a" * (confine_proxy.HEAD_LIMIT + 10) + b"\r\n\r\n")
    _answer, upstream, refused = _through_a_proxy(scenario)
    assert upstream.heard == []
    assert refused == [("a request the proxy could not read", "TimeoutError"),
                       ("a request the proxy could not read", "LimitOverrunError")]


def test_an_oversized_request_head_is_dropped():
    async def scenario(port, _upstream, _refused):
        return await _say(port, b"GET http://web.test/ HTTP/1.1\r\nX: " + b"a" * (confine_proxy.HEAD_LIMIT + 10) + b"\r\n\r\n")
    answer, upstream, _refused = _through_a_proxy(scenario)
    assert answer == b"" and upstream.heard == []


# ───────────────────────────── this machine's own addresses ──────────────────


def test_this_machines_own_addresses_are_never_usable_public_or_not():
    """Measured 2026-11-22: a confined page reached a server bound to this
    machine's own global IPv6 address. It is a public address by every table."""
    import ipaddress
    local = (ipaddress.ip_network("2401:db00:1:2::/64"), ipaddress.ip_network("203.0.113.7/32"),
             ipaddress.ip_network("8.8.4.4/32"))
    for host in ("2401:db00:1:2:1e95:e4f1:4aa0:1a3d", "[2401:db00:1:2::1]", "8.8.4.4"):
        assert public_addresses(host) == [host.strip("[]")], "public, were it not ours"
        assert public_addresses(host, local=local) == [], host
    # A neighbour on another segment, and the IPv4 address next door, are not ours.
    assert public_addresses("2401:db00:1:3::1", local=local) == ["2401:db00:1:3::1"]
    assert public_addresses("8.8.4.5", local=local) == ["8.8.4.5"]
    # A name that resolves to one of ours is refused whole.
    assert public_addresses("me.example", resolve=_answers("93.184.216.34", "8.8.4.4"), local=local) == []
    assert public_addresses("::ffff:8.8.4.4", local=local) == []


def test_every_address_this_machine_answers_to_is_found():
    local = local_networks()
    assert local, "a machine with a network has at least one address"
    own = {answer[4][0].split("%")[0] for answer in socket.getaddrinfo(socket.gethostname(), None)}
    assert own and all(public_addresses(address, local=local) == [] for address in own)
    assert {net.prefixlen for net in local} <= {32, 64}
    assert all(net.prefixlen == (64 if net.version == 6 else 32) for net in local)


def test_a_proxy_left_to_itself_excludes_this_machines_networks(monkeypatch):
    import ipaddress
    monkeypatch.setattr(confine_proxy, "local_networks", lambda: (ipaddress.ip_network("93.184.216.34/32"),))

    async def run():
        refused: list = []
        proxy = ConfineProxy(on_refuse=lambda why, target: refused.append(target))
        port = await proxy.start()
        try:
            answer = await _say(port, b"CONNECT 93.184.216.34:443 HTTP/1.1\r\n\r\n")
        finally:
            await proxy.close()
        return answer, refused
    answer, refused = asyncio.run(run())
    assert answer.startswith(b"HTTP/1.1 403 ") and refused == ["93.184.216.34:443"]


class _RouteProbe:
    """Stands in for the datagram socket local_networks asks its route question with."""

    sources: dict = {}

    def __init__(self, family, _kind):
        self._family = family

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def connect(self, _address):
        if self._family not in self.sources:
            raise OSError("no route")

    def getsockname(self):
        return (self.sources[self._family], 0)


_ROUTES = {socket.AF_INET: "203.0.113.9", socket.AF_INET6: "2001:db8:aaaa:bbbb::9"}


def _networks_with(monkeypatch, *, names=(), routes=_ROUTES, name_error=None):
    def by_name(_host, _port):
        if name_error:
            raise name_error
        return [(None, None, None, "", (address, 0)) for address in names]
    monkeypatch.setattr(confine_proxy.socket, "gethostname", lambda: "this-machine")
    monkeypatch.setattr(confine_proxy.socket, "getaddrinfo", by_name)
    monkeypatch.setattr(_RouteProbe, "sources", routes)
    monkeypatch.setattr(confine_proxy.socket, "socket", _RouteProbe)
    return {str(net) for net in local_networks()}


def test_this_machines_addresses_come_from_its_name_and_from_its_routes(monkeypatch):
    """Two sources, because either alone misses addresses: a machine whose
    name resolves to loopback only, or an interface no default route uses."""
    both = _networks_with(monkeypatch, names=["198.51.100.4", "2001:db8:1:2:aaaa::4", "fe80::1%12"])
    assert both == {"198.51.100.4/32", "2001:db8:1:2::/64", "fe80::/64", "203.0.113.9/32", "2001:db8:aaaa:bbbb::/64"}
    assert _networks_with(monkeypatch, names=["198.51.100.4"], routes={}) == {"198.51.100.4/32"}
    assert _networks_with(monkeypatch, name_error=OSError("no such host")) == {
        "203.0.113.9/32", "2001:db8:aaaa:bbbb::/64"}
    assert _networks_with(monkeypatch, names=["not-an-address"], routes={}) == set()
