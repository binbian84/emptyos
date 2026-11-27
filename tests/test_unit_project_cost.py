"""scripts/project_cost.py --tag-only: the bind-time billing tag.

Runs against a stdlib fake daemon that records every request, so the test
can say what was NOT called (the ingest) as well as what was. The fake tag
route validates like the real one (`billing/usage_ingest.py::tag_session`).
"""

from __future__ import annotations

import json
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import project_cost  # noqa: E402

SID = "73475687"


class _Daemon:
    """`tag` = "real" (validates like the route), "403" (operator-only refusal
    in user posture), or "reset" (the connection drops at the tag call)."""

    def __init__(self, tag: str = "real"):
        self.calls: list[tuple[str, str, dict]] = []
        self.tags: dict[str, str] = {}
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):  # keep pytest output clean
                pass

            def _send(self, body: dict, status: int = 200):
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                outer.calls.append(("GET", self.path, {}))
                # An ingest that has already finished, so code that wrongly
                # reaches the ingest loop fails fast instead of hanging.
                self._send({"status": {"started": "t0", "running": False}, "records": 0, "rates": {}})

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                outer.calls.append(("POST", self.path, body))
                if self.path not in ("/billing/api/sessions/tag", "/billing/api/sessions/untag"):
                    return self._send({"ok": True, "started": True, "already_running": True})
                if tag == "403":
                    return self._send({"error": "operator only"}, 403)
                if tag == "reset":
                    self.close_connection = True
                    self.connection.shutdown(socket.SHUT_RDWR)
                    return
                s, p = str(body.get("session", "")), str(body.get("project", ""))
                if self.path.endswith("/untag"):  # the real route's shape
                    n = 1 if outer.tags.pop(s, None) else 0
                    return self._send({"ok": bool(n), "session": s, "removed": n})
                if not s or not p:
                    return self._send({"ok": False, "error": "session and project are both required"})
                if len(s) < 8:
                    return self._send({"ok": False, "error": "session id must be at least 8 characters"})
                outer.tags[s] = p
                self._send({"ok": True, "session": s, "project": p})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def paths(self, method: str) -> list[str]:
        return [p for m, p, _ in self.calls if m == method]


@pytest.fixture
def daemon():
    d = _Daemon()
    yield d
    d.close()


def _run(argv: list[str], base: str) -> int:
    return project_cost.main(argv + ["--base", base])


def test_tag_only_tags_and_never_ingests(daemon, capsys):
    rc = _run(["--tag-only", "--session", f"#{SID}", "--track", "cable-drum"], daemon.base)
    assert rc == 0
    posts = [(p, b) for m, p, b in daemon.calls if m == "POST"]
    assert posts == [("/billing/api/sessions/tag", {"session": SID, "project": "cable-drum"})]
    assert not any("ingest" in p or "/billing/api/projects" in p for p in daemon.paths("GET"))
    out = capsys.readouterr().out
    assert f"tagged #{SID} -> cable-drum" in out
    out.encode("cp1252")  # a cp1252 console prints it without a UnicodeEncodeError


@pytest.mark.parametrize("mode,code,msg", [
    ("403", 5, "tag refused: HTTP 403"),
    ("reset", 2, "stopped answering"),
])
def test_tag_only_failed_tag_is_never_reported_as_tagged(mode, code, msg, capsys):
    d = _Daemon(tag=mode)
    try:
        with pytest.raises(SystemExit) as e:
            _run(["--tag-only", "--session", SID, "--track", "x"], d.base)
        assert e.value.code == code
        out, err = capsys.readouterr()
        assert msg in err
        assert "tagged" not in out
    finally:
        d.close()


@pytest.mark.parametrize("argv", [
    ["--tag-only", "--track", "cable-drum"],
    ["--tag-only", "--session", SID],
    ["--tag-only", "--session", "#", "--track", "cable-drum"],
    ["--tag-only", "--session", SID, "--track", "   "],
    ["--tag-only", "--session", "#7347", "--track", "cable-drum"],
])
def test_tag_only_refuses_locally_before_any_request(argv, daemon):
    with pytest.raises(SystemExit) as e:
        _run(argv, daemon.base)
    assert e.value.code == 2
    assert daemon.calls == []


def test_tag_only_daemon_offline_exits_2(capsys):
    with socket.socket() as s:  # a port that was free a moment ago
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    with pytest.raises(SystemExit) as e:
        _run(["--tag-only", "--session", SID, "--track", "x"], f"http://127.0.0.1:{port}")
    assert e.value.code == 2
    assert "daemon offline" in capsys.readouterr().err


def test_untag_removes_the_tag_and_never_ingests(daemon, capsys):
    assert _run(["--tag-only", "--session", SID, "--track", "cable-drum"], daemon.base) == 0
    assert daemon.tags == {SID: "cable-drum"}
    daemon.calls.clear()
    assert _run(["--untag", "--session", f"#{SID}"], daemon.base) == 0
    assert daemon.tags == {}
    assert [(p, b) for m, p, b in daemon.calls if m == "POST"] == [
        ("/billing/api/sessions/untag", {"session": SID})]
    assert not any("ingest" in p for p in daemon.paths("GET"))
    assert f"untagged #{SID}" in capsys.readouterr().out


def test_untag_with_no_tag_is_not_a_failure(daemon, capsys):
    assert _run(["--untag", "--session", SID], daemon.base) == 0
    assert f"#{SID} had no tag" in capsys.readouterr().out


@pytest.mark.parametrize("mode,code,msg", [
    ("403", 5, "untag refused: HTTP 403"),
    ("reset", 2, "stopped answering"),
])
def test_untag_failure_is_never_reported_as_done(mode, code, msg, capsys):
    d = _Daemon(tag=mode)
    try:
        with pytest.raises(SystemExit) as e:
            _run(["--untag", "--session", SID], d.base)
        assert e.value.code == code
        out, err = capsys.readouterr()
        assert msg in err
        assert "untagged" not in out and "had no tag" not in out
    finally:
        d.close()


@pytest.mark.parametrize("argv", [
    ["--untag", "--session", "#7347"],
    ["--untag"],
    ["--tag-only", "--untag", "--session", SID, "--track", "x"],
])
def test_untag_refuses_locally_before_any_request(argv, daemon):
    with pytest.raises(SystemExit) as e:
        _run(argv, daemon.base)
    assert e.value.code == 2
    assert daemon.calls == []
