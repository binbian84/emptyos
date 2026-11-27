"""Project cost for ``/eos-session-wrapup`` Step 3.8 — over the daemon's HTTP API only.

Reads new coding-agent session usage into billing, tags this session with its
track, and prints the project cost table, all against the running daemon.

Why a script and not ``eos billing …``: the ``eos`` CLI falls back to booting
a local kernel when the daemon is unreachable *or* when its 120 s ``/api/cli``
call times out (an ``OSError``), which opens a second writer on the live
billing database (``.claude/rules/daemon-handling.md`` rule 4). This script
only ever speaks HTTP; when something is wrong it says so and exits non-zero.

Usage:
    python scripts/project_cost.py --session 06d9fad7 --track billing-app
    python scripts/project_cost.py --since 2026-10-01 --json
    python scripts/project_cost.py --base http://127.0.0.1:9003   # a sandbox
    python scripts/project_cost.py --tag-only --session 06d9fad7 --track cable-drum

``--tag-only`` is the bind-time call (``/eos-session-resume`` intake): it tags
and stops, with no ingest and no report. Tagging again overwrites the old tag,
so a re-pick needs no untag. A connection lost at the tag exits 2 like any
other unreachable daemon; a refused tag exits 5. ``--untag --session <sid8>``
is the undo for a bind released with nothing re-picked (exit 0 also when there
was no tag to remove).

Exit codes:
    0 ok · 2 daemon unreachable · 3 daemon runs code without the project-cost
    routes (it needs a restart) · 4 ingest failed or did not finish in time ·
    5 the tag or the report was refused (argparse also exits 2 on a bad flag)
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from emptyos.cli._common import bearer_headers, client_base_url, find_config, probe_health  # noqa: E402

INGEST_TIMEOUT_S = 600


def _call(base: str, headers: dict, method: str, path: str, body: dict | None = None,
          timeout: float = 30) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(f"{base}{path}", data=data, method=method,
                                 headers={**headers, "Content-Type": "application/json"})
    """``(status, body)``; status 0 when no HTTP answer came back at all (a
    refused or reset connection, a timeout, a body that is not JSON), so
    every caller maps a failure onto its own documented exit code."""
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = json.loads(r.read().decode("utf-8") or "{}")
            return r.status, body if isinstance(body, dict) else {}
    except urllib.error.HTTPError as e:
        return e.code, {}
    except (OSError, ValueError) as e:  # URLError, socket timeout, reset, bad JSON
        return 0, {"error": f"{type(e).__name__}: {e}"}


def _stop(code: int, msg: str) -> None:
    print(f"Cost: {msg}", file=sys.stderr)
    sys.exit(code)


def _tag(base: str, headers: dict, session: str, track: str) -> None:
    status, tagged = _call(base, headers, "POST", "/billing/api/sessions/tag",
                           {"session": session, "project": track})
    if status == 0:
        _stop(2, f"daemon at {base} stopped answering ({tagged.get('error')}), tag skipped")
    if status != 200 or not tagged.get("ok"):
        _stop(5, f"tag refused: {tagged.get('error') or f'HTTP {status}'}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--session", default="", help="this session's id or sid8 (a leading # is fine)")
    ap.add_argument("--track", default="", help="project to tag the session with")
    ap.add_argument("--since", default="", help="first day, YYYY-MM-DD (default: first of the month)")
    ap.add_argument("--until", default="", help="last day, YYYY-MM-DD (default: today)")
    ap.add_argument("--base", default="", help="daemon URL (default: from emptyos.toml)")
    ap.add_argument("--json", action="store_true", help="print the report as JSON")
    only = ap.add_mutually_exclusive_group()
    only.add_argument("--tag-only", action="store_true",
                      help="tag --session with --track and stop: no ingest, no report")
    only.add_argument("--untag", action="store_true",
                      help="remove --session's tag and stop (the intake's undo)")
    args = ap.parse_args(argv)
    if args.tag_only and not args.track.strip():
        ap.error("--tag-only needs --track")
    if (args.tag_only or args.untag) and len(args.session.strip().lstrip("#")) < 8:
        # the route's own floor (billing tag_session)
        ap.error(f"--{'tag-only' if args.tag_only else 'untag'} needs --session, "
                 "at least 8 characters (the sid8)")

    config = find_config()
    base = (args.base or (client_base_url(config) if config else "http://127.0.0.1:9000")).rstrip("/")
    headers = bearer_headers(config)
    session = args.session.strip().lstrip("#")

    if not probe_health(base, timeout=3.0):
        _stop(2, f"daemon offline at {base}, skipped")

    status, body = _call(base, headers, "GET", "/billing/api/model-rates")
    if status == 0:
        _stop(2, f"daemon at {base} stopped answering ({body.get('error')}), skipped")
    if status == 404:
        _stop(3, f"the daemon at {base} predates project cost; it needs restart.bat, skipped")
    if status != 200:
        _stop(3, f"billing answered HTTP {status} at {base}, skipped")

    if args.tag_only:
        _tag(base, headers, session, args.track.strip())
        print(f"Cost: tagged #{session[:8]} -> {args.track.strip()}")  # ASCII: cp1252 consoles
        return 0
    if args.untag:
        status, out = _call(base, headers, "POST", "/billing/api/sessions/untag", {"session": session})
        if status == 0:
            _stop(2, f"daemon at {base} stopped answering ({out.get('error')}), untag skipped")
        if status != 200:
            _stop(5, f"untag refused: HTTP {status}")
        print(f"Cost: untagged #{session[:8]}" if out.get("removed") else f"Cost: #{session[:8]} had no tag")
        return 0

    # Ingest runs in the background on the daemon; poll until the run that
    # this call started (or one already running) has finished.
    _, before = _call(base, headers, "GET", "/billing/api/usage/ingest")
    prev_started = ((before or {}).get("status") or {}).get("started")
    status, started = _call(base, headers, "POST", "/billing/api/usage/ingest", {})
    if status != 200 or not started.get("ok"):
        _stop(4, f"ingest refused (HTTP {status} {started.get('error', '')})".rstrip())
    deadline = time.monotonic() + INGEST_TIMEOUT_S
    while True:
        _, st = _call(base, headers, "GET", "/billing/api/usage/ingest")
        run = (st or {}).get("status") or {}
        fresh = run.get("started") != prev_started or started.get("already_running")
        if fresh and run and not run.get("running"):
            break
        if time.monotonic() > deadline:
            _stop(4, f"ingest still running after {INGEST_TIMEOUT_S} s; report skipped")
        time.sleep(1.0)
    errors = run.get("errors") or []

    if session and args.track:
        _tag(base, headers, session, args.track)

    q = {"since": args.since or date.today().replace(day=1).isoformat(), "text": "1"}
    if args.until:
        q["until"] = args.until
    if session:
        q["session"] = session
    status, rep = _call(base, headers, "GET", "/billing/api/projects?" + urllib.parse.urlencode(q),
                        timeout=60)
    if status != 200 or "projects" not in rep:
        _stop(5, f"report refused (HTTP {status} {rep.get('error', '')})".rstrip())

    if args.json:
        rep.pop("text", None)
        print(json.dumps(rep, ensure_ascii=False, indent=1, default=str))
    else:
        print(rep.get("text", ""))
        if session and args.track:
            print(f"  tagged {session} -> {args.track}")
        if not run.get("done"):
            print("  ingest did not finish every file - figures may be short")
        for e in errors[-5:]:
            print(f"  ingest error: {e}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
