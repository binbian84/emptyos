"""A declared mobile screen cannot fetch another app or an unmounted route."""

import json
import os
from types import SimpleNamespace

from emptyos.web.mobile_catalog import (
    SHAPE_PROTOCOL,
    LiveDeclarations,
    build_catalog,
    client_release,
    mobile_entry,
    mobile_workspace_id,
)


class Routes:
    def __init__(self, method="GET", path="/api/list", operator=False):
        self.method = method
        self.path = path
        self.operator = operator

    def get_web_methods(self):
        return [({"method": self.method, "path": self.path, "operator": self.operator}, object())]


def manifest(mobile, prefix="/task", app_id="task"):
    return SimpleNamespace(
        id=app_id,
        name="Task Manager",
        provides={"web": {"prefix": prefix}, "mobile": mobile},
    )


def test_read_only_list_is_normalized_to_its_own_app_route():
    entry, error = mobile_entry(manifest({
        "kind": "list", "path": "/api/list", "title_field": "text",
        "subtitle_field": "due", "detail_fields": ["due"],
    }), Routes())
    assert error is None
    assert entry == {
        "kind": "list", "label": "Task Manager", "path": "/task/api/list",
        "title_field": "text", "subtitle_field": "due", "detail_fields": ["due"],
        "min_shape_protocol": 1,
    }


def test_list_cannot_escape_app_or_use_unregistered_route():
    for path in ("https://outside.example/data", "/projects/api/list", "/api/../secrets"):
        entry, error = mobile_entry(manifest({"kind": "list", "path": path, "title_field": "text"}), Routes(path=path))
        assert entry is None and "same-app" in error
    entry, error = mobile_entry(manifest({"kind": "list", "path": "/api/list", "title_field": "text"}), Routes(method="POST"))
    assert entry is None and "not registered" in error
    entry, error = mobile_entry(manifest({"kind": "list", "path": "/api/list", "title_field": "text"}), Routes(operator=True))
    assert entry is None and "user route" in error


def test_native_entry_must_be_registered_and_fields_are_simple():
    entry, error = mobile_entry(manifest({"kind": "native", "entry": "unbuilt"}), Routes())
    assert entry is None and "not registered" in error
    entry, error = mobile_entry(manifest({"kind": "native", "entry": "reader"}, app_id="reader"), Routes())
    assert error is None and entry["entry"] == "reader" and entry["online_only"] is False
    entry, error = mobile_entry(manifest({"kind": "native", "entry": "reader"}), Routes())
    assert entry is None and "belongs" in error
    entry, error = mobile_entry(manifest({"kind": "native", "entry": "papers", "online_only": True}, app_id="library"), Routes())
    assert error is None and entry["entry"] == "papers" and entry["online_only"] is True
    entry, error = mobile_entry(manifest({"kind": "list", "path": "/api/list", "title_field": "../text"}), Routes())
    assert entry is None and "title_field" in error


def test_missing_or_invalid_mobile_contract_is_not_published():
    absent = SimpleNamespace(name="Old app", provides={"web": {"prefix": "/old"}})
    assert mobile_entry(absent, Routes()) == (None, None)
    entry, error = mobile_entry(manifest({"kind": "list", "path": "/api/list", "title_field": "text"}, prefix=""), Routes())
    assert entry is None and "prefix" in error


def test_mobile_workspace_identity_is_durable_and_isolated(tmp_path):
    first = mobile_workspace_id(tmp_path / "one", tmp_path / "vault-a")
    assert len(first) == 32
    assert mobile_workspace_id(tmp_path / "one", tmp_path / "vault-a") == first
    assert mobile_workspace_id(tmp_path / "two", tmp_path / "vault-a") != first
    assert mobile_workspace_id(tmp_path / "one", tmp_path / "vault-b") != first


def test_stale_workspace_is_rejected_before_reads_and_writes(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from emptyos.web.mobile_catalog import register_mobile_workspace_guard

    server = FastAPI()
    kernel = SimpleNamespace(config=SimpleNamespace(data_dir=tmp_path / "data", notes_path=tmp_path / "vault"))
    current = mobile_workspace_id(kernel.config.data_dir, kernel.config.notes_path)
    calls = []

    @server.api_route("/test", methods=["GET", "POST"])
    async def endpoint():
        calls.append(True)
        return {"ok": True}

    register_mobile_workspace_guard(server, kernel)
    client = TestClient(server)
    for method in (client.get, client.post):
        response = method("/test", headers={"X-EmptyOS-Workspace": "0" * 32})
        assert response.status_code == 409
        assert response.headers["X-EmptyOS-Workspace"] == current
    assert calls == []
    response = client.post("/test", headers={"X-EmptyOS-Workspace": current})
    assert response.status_code == 200 and len(calls) == 1
    assert response.headers["X-EmptyOS-Workspace"] == current
    assert client.get("/test").status_code == 200  # Existing clients retain their contract.


def test_mobile_guard_does_not_reveal_identity_before_auth(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from starlette.middleware.base import BaseHTTPMiddleware
    from starlette.responses import JSONResponse

    from emptyos.web.mobile_catalog import register_mobile_workspace_guard

    server = FastAPI()
    kernel = SimpleNamespace(config=SimpleNamespace(data_dir=tmp_path / "data", notes_path=tmp_path / "vault"))
    register_mobile_workspace_guard(server, kernel)

    class Authentication(BaseHTTPMiddleware):
        async def dispatch(self, request, call_next):
            return JSONResponse({"error": "unauthorized"}, status_code=401)

    server.add_middleware(Authentication)
    response = TestClient(server).get("/test", headers={"X-EmptyOS-Workspace": "0" * 32})
    assert response.status_code == 401
    assert "X-EmptyOS-Workspace" not in response.headers


# --- The synced catalog: live declarations, a comparable version, the published client ---

LIST = """[app]
id = "task"

[provides.mobile]
kind = "list"
path = "/api/list"
title_field = "{title}"
"""


def _on_disk(tmp_path, text, booted=None):
    (tmp_path / "manifest.toml").write_text(text, encoding="utf-8")
    return SimpleNamespace(id="task", name="Task Manager", path=tmp_path,
                           provides={"web": {"prefix": "/task"}, "mobile": booted})


def _touch_later(path, ns=5_000_000_000):
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns + ns, stat.st_mtime_ns + ns))


def test_an_edited_declaration_is_served_without_a_restart(tmp_path):
    live = LiveDeclarations()
    m = _on_disk(tmp_path, LIST.format(title="text"), booted={"kind": "list", "title_field": "stale"})
    # The file on disk wins over what was parsed at boot, including a table added after boot.
    assert live.config(m) == ({"kind": "list", "path": "/api/list", "title_field": "text"}, None)
    (tmp_path / "manifest.toml").write_text(LIST.format(title="name"), encoding="utf-8")
    _touch_later(tmp_path / "manifest.toml")
    assert live.config(m)[0]["title_field"] == "name"


def test_a_removed_declaration_disappears(tmp_path):
    live = LiveDeclarations()
    m = _on_disk(tmp_path, '[app]\nid = "task"\n', booted={"kind": "list"})
    assert live.config(m) == (None, None)


def test_a_half_saved_manifest_keeps_the_last_good_declaration_and_says_so(tmp_path):
    live = LiveDeclarations()
    m = _on_disk(tmp_path, LIST.format(title="text"))
    good, _ = live.config(m)
    (tmp_path / "manifest.toml").write_text("[provides.mobile\nkind = ", encoding="utf-8")
    _touch_later(tmp_path / "manifest.toml")
    table, error = live.config(m)
    assert table == good
    assert "cannot be read" in error and "previous declaration" in error
    # Asked again without another edit, the answer (and its error) is the same.
    assert live.config(m) == (table, error)


def test_an_unreadable_manifest_at_first_sight_falls_back_to_boot(tmp_path):
    m = _on_disk(tmp_path, "not = [toml", booted={"kind": "native", "entry": "reader"})
    table, error = LiveDeclarations().config(m)
    assert table == {"kind": "native", "entry": "reader"} and "cannot be read" in error


def _row(app_id, **mobile):
    return {"id": app_id, "name": app_id.title(), "version": "1.0.0", "mobile": mobile or None}


def test_catalog_version_changes_exactly_when_what_a_client_draws_changes():
    task = _row("task", kind="list", label="Tasks")
    base = build_catalog([task, _row("hub")], [], None)
    assert base["shape_protocol"] == SHAPE_PROTOCOL
    assert [a["id"] for a in base["apps"]] == ["task"]  # apps with no mobile surface are left out
    assert len(base["version"]) == 32

    # Refused declarations do not change what is drawn.
    reordered = build_catalog([_row("hub"), task], [{"app": "x", "error": "bad"}], None)
    assert reordered["version"] == base["version"]
    assert reordered["errors"] == [{"app": "x", "error": "bad"}]
    # Nor does the order apps were discovered in.
    notes = _row("notebook", kind="native", label="Notes")
    assert build_catalog([task, notes], [], None)["version"] == build_catalog([notes, task], [], None)["version"]
    assert [a["id"] for a in build_catalog([task, notes], [], None)["apps"]] == ["notebook", "task"]

    relabelled = build_catalog([_row("task", kind="list", label="To do")], [], None)
    assert relabelled["version"] != base["version"]
    client = {"version_code": 5, "version_name": "0.3.0", "sha256": "a" * 64, "size": 10, "file": "x.apk"}
    with_client = build_catalog([task], [], client)
    assert with_client["version"] != base["version"]
    # The file name is the server's business; the phone gets what it needs to verify a download.
    assert with_client["client"] == {"version_code": 5, "version_name": "0.3.0", "sha256": "a" * 64, "size": 10}


def _publish(tmp_path, **override):
    folder = tmp_path / "mobile-client"
    folder.mkdir(exist_ok=True)
    (folder / "emptyos-0.3.0.apk").write_bytes(b"apk-bytes!")
    info = {"file": "emptyos-0.3.0.apk", "version_code": 5, "version_name": "0.3.0", "sha256": "b" * 64, "size": 10}
    info.update(override)
    (folder / "client.json").write_text(json.dumps(info), encoding="utf-8")
    return info


def test_published_client_is_offered_only_when_its_file_is_really_there(tmp_path):
    assert client_release(tmp_path) is None  # nothing published
    assert client_release(tmp_path) is None
    info = _publish(tmp_path)
    assert client_release(tmp_path) == info
    for broken in (
        {"size": 11},                       # the file on disk is not the one described
        {"file": "../../emptyos.toml"},     # never a path out of the folder
        {"file": "missing.apk"},
        {"sha256": "short"},
        {"version_code": "5"},
        {"version_code": True},
        {"version_code": 0},
        {"version_name": ""},
    ):
        _publish(tmp_path, **broken)
        assert client_release(tmp_path) is None, broken
    # A real file of the right size outside the folder is still not servable.
    (tmp_path / "outside.apk").write_bytes(b"apk-bytes!")
    _publish(tmp_path, file="../outside.apk")
    assert client_release(tmp_path) is None
    (tmp_path / "mobile-client" / "client.json").write_text("{not json", encoding="utf-8")
    assert client_release(tmp_path) is None
