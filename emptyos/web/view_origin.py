"""Was this page view made by a person or by automation? (next-stage T7)

App-analytics counted every page load as use, and on 2026-11-04 about 97% of
them were walkers: the readability sweep, pytest's browser tests, UI walks.
A view now says where it came from, in two ways:

1. **The ``eos_auto`` cookie** — set by our own walkers (``tests/conftest.py``,
   ``scripts/_eos_browser.py::eos_storage_state``, MCP walk skills via
   ``document.cookie``). Its value names the tool. This is the exact signal.
2. **The user agent**, as a fallback for automation that never set the cookie:
   headless Chrome and HTTP client libraries. A person's browser sends none
   of these tokens.

Neither can tell a person from an agent driving that person's own browser
(Claude-in-Chrome): such views count as human. Views recorded before this
existed carry no verdict at all and are "unclassified", never "human".

Stdlib only, no I/O: the web middleware calls ``classify`` on every page load.
"""

from __future__ import annotations

import re

COOKIE = "eos_auto"

# Lower-cased user-agent fragments that only automation sends.
AUTOMATED_UA = (
    "headlesschrome",
    "python-httpx",
    "python-requests",
    "python-urllib",
    "aiohttp",
    "curl/",
    "wget/",
)

_AGENT = re.compile(r"[^a-z0-9._-]+")
AGENT_MAX = 40


def _agent_name(raw: str) -> str:
    """A cookie value as a short, safe tool name ('' when nothing is left)."""
    return _AGENT.sub("-", (raw or "").strip().lower()).strip("-")[:AGENT_MAX]


def classify(cookies: dict | None, user_agent: str | None) -> dict:
    """``{"automated": bool, "agent": str}`` for one request.

    A non-empty ``eos_auto`` cookie wins and names the tool; an empty one
    still means automated (``agent: "cookie"``). Otherwise a known automation
    user-agent fragment marks it (``agent: "ua:<fragment>"``). Anything else
    is a person (``agent: ""``).
    """
    cookies = cookies or {}
    if COOKIE in cookies:
        return {"automated": True, "agent": _agent_name(cookies.get(COOKIE, "")) or "cookie"}
    ua = (user_agent or "").lower()
    for frag in AUTOMATED_UA:
        if frag in ua:
            return {"automated": True, "agent": "ua:" + frag.rstrip("/")}
    return {"automated": False, "agent": ""}
