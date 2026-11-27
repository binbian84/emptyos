"""A forward proxy that reaches the public web and nothing else.

A browser context given this proxy (with Chromium's built-in loopback bypass
turned off) sends every HTTP, HTTPS and WebSocket connection here, whichever
part of the page opened it: the document, a frame, a worker, a popup. That is
the property request routing does not have. Measured 2026-11-22 with
Playwright 1.58 against a loopback server: routing never saw a WebSocket
opened in a worker, a redirected request, or anything sent from an
``about:blank`` popup, and each reached the server. Through this proxy the
same page reached nothing.

The proxy decides by address, not by name. It resolves the host itself,
refuses unless every address it gets is a public one, and connects to an
address it checked, so a name cannot answer one way for the check and another
way for the connection. This machine's own addresses are refused even where
they are public ones (:func:`local_networks`).

A plain HTTP request is rewritten to the form a server expects and sent with
``Connection: close``, then the connection is piped. A server that ignores
the close can be sent a further request on that connection as the browser
wrote it; it goes to the address already checked and nowhere else. HTTPS and
WebSockets arrive as CONNECT and are piped: the proxy sees the host and port,
never the content.

Stdlib only, no EmptyOS imports beyond ``nethost``.
"""

from __future__ import annotations

import asyncio
import functools
import ipaddress
import socket
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

from emptyos.nethost import canonical_hostname

# Bounds on a request head and on waiting for one. A browser's request head is
# a few kilobytes; these only stop a stalled or hostile connection holding a
# task and its buffer forever.
HEAD_LIMIT = 64 * 1024
HEAD_TIMEOUT_S = 20.0
CONNECT_TIMEOUT_S = 20.0
PIPE_CHUNK = 64 * 1024
# Headers that speak to the proxy, not to the server behind it.
_HOP_HEADERS = ("proxy-connection", "proxy-authorization", "connection", "keep-alive")
# Connections one proxy serves at a time: a bound on what one page can hold
# open. A page that opens more waits on itself (measured: 60 fetches and 60
# WebSockets to distinct names held 70 open at once), and nobody else, since
# each confined context has a proxy of its own.
MAX_CLIENTS = 64
# Name lookups run on threads of the proxy's own, a few at a time. On the
# loop's default executor a page asking for hundreds of slow names held every
# thread, and an unrelated asyncio.to_thread on the daemon waited over ten
# seconds (measured 2026-11-22, 300 names at 6 s each). On one pool shared by
# every proxy, the same page made the next review wait 15.7 s to start. So
# each proxy has its own: a page's slow names delay that page. Four is enough
# for a page that loads from a handful of sites; the rest queue.
LOOKUP_THREADS = 4
# Ranges Python's is_global lets through that lead back to a machine or to
# somewhere a page has no business: a cloud host's own in-VM endpoint, and the
# protocol-assignment, relay and translation prefixes that wrap another
# address inside a public-looking one.
_NEVER_PUBLIC = tuple(ipaddress.ip_network(n) for n in (
    "168.63.129.16/32",   # Azure's in-VM host endpoint
    "192.0.0.0/24",       # IETF protocol assignments
    "192.88.99.0/24",     # 6to4 relay anycast
    "2001::/23",          # IETF protocol assignments, Teredo among them
    "2002::/16",          # 6to4: an IPv4 address inside
    "64:ff9b::/96",       # NAT64: an IPv4 address inside
    "64:ff9b:1::/48",
))


def local_networks() -> tuple:
    """The addresses of this machine, as networks no confined page may reach.

    "Public" is a statement about an address, and this machine may hold a
    public one: every host on an IPv6 LAN does, and so does a server with a
    routable IPv4 address. Measured 2026-11-22: a confined page reached a
    server bound to this machine's own global IPv6 address, because the
    address is public by every table. An IPv6 address stands for its whole /64,
    which is the LAN segment it sits on (the router, a NAS, a printer); an IPv4
    address stands for itself. Blocking (a name lookup); call it off the loop."""
    found: set[str] = set()
    try:
        found.update(answer[4][0] for answer in socket.getaddrinfo(socket.gethostname(), None))
    except (OSError, UnicodeError):
        pass
    # The address each default route would send from. Connecting a datagram
    # socket sends nothing; it only asks the system which address it would use.
    for family, far in ((socket.AF_INET, "192.0.2.1"), (socket.AF_INET6, "2001:db8::1")):
        try:
            with socket.socket(family, socket.SOCK_DGRAM) as probe:
                probe.connect((far, 9))
                found.add(probe.getsockname()[0])
        except OSError:
            pass
    networks = []
    for address in found:
        try:
            ip = ipaddress.ip_address(address.split("%", 1)[0])
        except ValueError:
            continue
        networks.append(ipaddress.ip_network((ip, 64 if ip.version == 6 else 32), strict=False))
    return tuple(networks)


def _is_public(address: str, local: tuple = ()) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    ip = getattr(ip, "ipv4_mapped", None) or ip
    # is_global alone is not enough: Python counts multicast (224.0.0.1) global.
    if not ip.is_global or (
        ip.is_multicast or ip.is_reserved or ip.is_loopback or ip.is_link_local or ip.is_private or ip.is_unspecified
    ):
        return False
    return not any(ip in net for net in (*_NEVER_PUBLIC, *local) if net.version == ip.version)


def public_addresses(host: str, *, resolve=socket.getaddrinfo, local: tuple = ()) -> list[str]:
    """The addresses a connection to ``host`` may use, or [] when it may use none.

    A literal address must be a public one. A name is resolved, and is refused
    unless it resolves and EVERY address is public: a name that also answers
    with a private address is refused whole. ``local`` is this machine's own
    networks (:func:`local_networks`), public or not; nothing in them is
    usable. Blocking (DNS); call it off the event loop."""
    name = canonical_hostname(host)
    if not name or not name.isascii():
        return []
    try:
        ipaddress.ip_address(name)
    except ValueError:
        pass
    else:
        return [name] if _is_public(name, local) else []
    try:
        answers = resolve(name, None, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        return []
    addresses = list(dict.fromkeys(answer[4][0] for answer in answers))
    # all() of nothing is True, and nothing is what [] already says.
    return addresses if all(_is_public(a, local) for a in addresses) else []


def parse_request_line(line: str) -> tuple[str, str, int, str] | None:
    """``(method, host, port, path)`` from a proxy request line, or None if unusable.

    ``path`` is "" for CONNECT. Only the two forms a browser sends to a proxy
    are understood: ``CONNECT host:port`` and ``METHOD http://host[:port]/path``."""
    parts = line.split()
    if len(parts) != 3 or not parts[2].startswith("HTTP/"):
        return None
    method, target, _version = parts
    if method.upper() == "CONNECT":
        host, sep, port = target.rpartition(":")
        if not sep or not port.isascii() or not port.isdigit() or not host or not 0 < int(port) < 65536:
            return None
        return "CONNECT", host.strip("[]"), int(port), ""
    try:
        url = urlsplit(target)
        port = url.port
    except ValueError:
        return None
    if url.scheme.lower() != "http" or not url.hostname or url.username is not None:
        return None
    path = (url.path or "/") + ("?" + url.query if url.query else "")
    return method, url.hostname, port or 80, path


class ConfineProxy:
    """One listening proxy. ``on_refuse(why, target)`` hears each refusal.

    ``addresses`` answers "which addresses may a connection to this host use".
    Left alone it is :func:`public_addresses` with this machine's own networks
    excluded, read when the proxy starts. A test passes its own, because it
    needs a loopback server to stand in for the web."""

    def __init__(self, *, on_refuse=None, addresses=None):
        self._on_refuse = on_refuse
        self._addresses = addresses
        self._server: asyncio.AbstractServer | None = None
        self._clients: set[asyncio.Task] = set()
        self._slots = asyncio.Semaphore(MAX_CLIENTS)
        self._lookups: ThreadPoolExecutor | None = None
        self.port = 0

    async def start(self) -> int:
        if self._addresses is None:
            local = await asyncio.to_thread(local_networks)
            self._addresses = functools.partial(public_addresses, local=local)
        self._lookups = ThreadPoolExecutor(max_workers=LOOKUP_THREADS, thread_name_prefix="eos-confine-dns")
        # Loopback only: on any other address this would be an open proxy for the LAN.
        self._server = await asyncio.start_server(self._accept, "127.0.0.1", 0, limit=HEAD_LIMIT)
        self.port = self._server.sockets[0].getsockname()[1]
        return self.port

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            self._server = None
        clients, self._clients = list(self._clients), set()
        for task in clients:
            task.cancel()
        await asyncio.gather(*clients, return_exceptions=True)
        if self._lookups is not None:
            # Queued lookups are dropped; one already asking the resolver ends
            # when the resolver answers, and nothing waits for it.
            self._lookups.shutdown(wait=False, cancel_futures=True)
            self._lookups = None

    async def _accept(self, reader, writer) -> None:
        task = asyncio.current_task()
        self._clients.add(task)
        try:
            async with self._slots:
                await self._serve(reader, writer)
        except Exception as e:  # noqa: BLE001 - one broken connection is not the proxy's failure
            if isinstance(e, (TimeoutError, asyncio.LimitOverrunError, asyncio.IncompleteReadError)):
                self._heard("a request the proxy could not read", type(e).__name__)
        finally:
            self._clients.discard(task)
            writer.close()

    def _heard(self, why: str, target: str) -> None:
        if self._on_refuse is not None:
            self._on_refuse(why, target)

    def _refuse(self, writer, why: str, target: str) -> None:
        self._heard(why, target)
        writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")

    async def _serve(self, reader, writer) -> None:
        async with asyncio.timeout(HEAD_TIMEOUT_S):
            head = await reader.readuntil(b"\r\n\r\n")
        first, _, rest = head.decode("latin-1").partition("\r\n")
        parsed = parse_request_line(first)
        if parsed is None:
            self._refuse(writer, "a request the proxy cannot read", first[:200])
            return
        method, host, port, path = parsed
        target = f"{host}:{port}"
        addresses = await asyncio.get_running_loop().run_in_executor(self._lookups, self._addresses, host)
        if not addresses:
            self._refuse(writer, "not a public web address", target)
            return
        upstream = await self._open(addresses, port)
        if upstream is None:
            writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            return
        up_reader, up_writer = upstream
        try:
            if method == "CONNECT":
                writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            else:
                kept = [h for h in rest.split("\r\n") if h and h.split(":", 1)[0].strip().lower() not in _HOP_HEADERS]
                lines = [f"{method} {path} HTTP/1.1", *kept, "Connection: close", "", ""]
                up_writer.write("\r\n".join(lines).encode("latin-1"))
            await asyncio.gather(_pipe(reader, up_writer), _pipe(up_reader, writer))
        finally:
            up_writer.close()

    async def _open(self, addresses: list[str], port: int):
        for address in addresses:
            try:
                async with asyncio.timeout(CONNECT_TIMEOUT_S):
                    return await asyncio.open_connection(address, port)
            except (OSError, TimeoutError):
                continue
        return None


async def _pipe(reader, writer) -> None:
    """Copy until the reading side ends, then end the writing side."""
    try:
        while chunk := await reader.read(PIPE_CHUNK):
            writer.write(chunk)
            await writer.drain()
    except (OSError, asyncio.IncompleteReadError):
        pass
    finally:
        try:
            if writer.can_write_eof():
                writer.write_eof()
        except (OSError, RuntimeError):
            pass
