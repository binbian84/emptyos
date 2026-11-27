"""The catalog a phone syncs: assembled from live declarations, loaded on demand, honest about refusals."""
import asyncio
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from emptyos.web import mobile_catalog as mc

ROOT = Path(__file__).resolve().parents[1]


class Routes:
    def __init__(self, path="/api/list"):
        self.path = path

    def get_web_methods(self):
        return [({"method": "GET", "path": self.path, "operator": False}, object())]


def _manifest(tmp_path, app_id, table, *, parked=False):
    folder = tmp_path / app_id
    folder.mkdir(exist_ok=True)
    lines = [f'[app]\nid = "{app_id}"\n']
    if table is not None:
        lines.append("[provides.mobile]\n" + "".join(f"{k} = {json.dumps(v)}\n" for k, v in table.items()))
    (folder / "manifest.toml").write_text("".join(lines), encoding="utf-8")
    return SimpleNamespace(id=app_id, name=app_id.title(), version="1.0.0", path=folder, parked=parked,
                           provides={"web": {"prefix": f"/{app_id}"}, "mobile": table})


LIST = {"kind": "list", "path": "/api/list", "title_field": "text"}


class World:
    """A daemon reduced to what the catalog touches."""

    def __init__(self, tmp_path, *, operator=True):
        self.tmp_path, self.operator = tmp_path, operator
        self.live, self.instances, self.failed, self.logged = mc.LiveDeclarations(), {}, {}, {}
        self.loads, self.warnings, self.load_error = [], [], {}

    async def ensure(self, app_id):
        self.loads.append(app_id)
        if app_id in self.load_error:
            return self.load_error[app_id]
        self.instances[app_id] = Routes()
        return None

    def build(self, manifests, errored=frozenset()):
        return asyncio.run(mc.assemble_catalog(
            manifests, live=self.live, instances=self.instances, ensure_mounted=self.ensure,
            failed_loads=self.failed, data_dir=self.tmp_path / "data", is_operator=self.operator,
            logged=self.logged, warn=self.warnings.append, errored=errored))


def test_a_list_app_nobody_has_opened_is_loaded_and_published(tmp_path):
    world = World(tmp_path)
    catalog = world.build([_manifest(tmp_path, "task", LIST)])
    assert world.loads == ["task"]
    assert [(a["id"], a["mobile"]["path"]) for a in catalog["apps"]] == [("task", "/task/api/list")]
    assert catalog["errors"] == []
    world.build([_manifest(tmp_path, "task", LIST)])
    assert world.loads == ["task"]  # already loaded: not loaded again


def test_a_native_screen_is_published_without_loading_its_app(tmp_path):
    world = World(tmp_path)
    world.load_error["reader"] = "would fail"
    catalog = world.build([_manifest(tmp_path, "reader", {"kind": "native", "entry": "reader"})])
    assert world.loads == []
    assert [a["mobile"]["entry"] for a in catalog["apps"]] == ["reader"]


def test_an_app_that_failed_to_start_is_not_offered_to_the_phone(tmp_path):
    # Its routes are not mounted, so a card for it would open onto errors.
    world = World(tmp_path)
    reader = _manifest(tmp_path, "reader", {"kind": "native", "entry": "reader"})
    task = _manifest(tmp_path, "task", LIST)
    catalog = world.build([reader, task], errored=frozenset({"reader", "task"}))
    assert catalog["apps"] == [] and world.loads == []
    assert sorted(e["app"] for e in catalog["errors"]) == ["reader", "task"]
    assert all("failed to start" in e["error"] for e in catalog["errors"])
    # An app with no mobile surface that failed to start is not the phone's concern.
    assert world.build([_manifest(tmp_path, "plain", None)], errored=frozenset({"plain"}))["errors"] == []


def test_a_phone_that_stops_waiting_does_not_cancel_an_apps_setup(tmp_path):
    world = World(tmp_path)
    finished = []
    started = None

    async def slow_setup(app_id):
        started.set()
        await asyncio.sleep(0.2)
        world.instances[app_id] = Routes()
        finished.append(app_id)
        return None

    async def scenario():
        nonlocal started
        started = asyncio.Event()
        request = asyncio.ensure_future(mc.assemble_catalog(
            [_manifest(tmp_path, "task", LIST)], live=world.live, instances=world.instances,
            ensure_mounted=slow_setup, failed_loads=world.failed, data_dir=tmp_path / "data",
            is_operator=True, logged=world.logged, warn=world.warnings.append))
        await started.wait()
        request.cancel()  # the phone's read timeout
        with pytest.raises(asyncio.CancelledError):
            await request
        await asyncio.sleep(0.4)

    asyncio.run(scenario())
    assert finished == ["task"], "the setup that had started runs to its end"


def test_an_app_that_will_not_load_is_reported_once_and_not_reloaded_on_every_sync(tmp_path):
    world = World(tmp_path)
    world.load_error["task"] = "ImportError: no module named x"
    broken, fine = _manifest(tmp_path, "task", LIST), _manifest(tmp_path, "notes", LIST)
    for _ in range(3):
        catalog = world.build([broken, fine])
    assert world.loads.count("task") == 1, "a phone syncs every minute; that is not a retry policy"
    assert [a["id"] for a in catalog["apps"]] == ["notes"], "one broken app does not hide the others"
    assert catalog["errors"] == [{"app": "task", "error": "app did not load: ImportError: no module named x"}]
    assert len(world.warnings) == 1 and "task" in world.warnings[0]

    # Someone opens the app and it loads after all: the next sync publishes it.
    world.instances["task"] = Routes()
    catalog = world.build([broken, fine])
    assert [a["id"] for a in catalog["apps"]] == ["notes", "task"] and catalog["errors"] == []
    assert world.failed == {}


def test_refusals_are_listed_and_logged_only_when_they_change(tmp_path):
    world = World(tmp_path)
    bad = _manifest(tmp_path, "task", {"kind": "kanban"})
    first = world.build([bad])
    assert first["apps"] == [] and "kind" in first["errors"][0]["error"]
    world.build([bad])
    world.build([bad])
    assert len(world.warnings) == 1

    # Two problems for one app (a half-saved file AND a refused last-good table) are still one event.
    (bad.path / "manifest.toml").write_text("[provides.mobile\n", encoding="utf-8")
    world.live._seen.clear()
    world.warnings.clear()
    for _ in range(3):
        both = world.build([bad])
    assert len(both["errors"]) == 2
    assert len(world.warnings) == 2, "each reason logged once, not on every sync"

    # Fixed: the next refusal of the same kind is news again.
    world.warnings.clear()
    world.build([_manifest(tmp_path, "task", LIST)])
    assert world.warnings == []
    world.build([_manifest(tmp_path, "task", {"kind": "kanban"})])
    assert len(world.warnings) == 1


def test_outside_operator_posture_the_reason_is_withheld(tmp_path):
    world = World(tmp_path, operator=False)
    world.load_error["task"] = "ImportError: /host/path/secret.py"
    catalog = world.build([_manifest(tmp_path, "task", LIST)])
    assert catalog["errors"] == [{"app": "task", "error": "not available"}]
    assert "secret" not in json.dumps(catalog)
    assert "secret" in world.warnings[0], "the operator's log still says why"


def test_one_unreadable_manifest_does_not_take_the_catalog_down(tmp_path):
    world = World(tmp_path)
    good, odd = _manifest(tmp_path, "notes", LIST), _manifest(tmp_path, "task", LIST)
    (odd.path / "manifest.toml").write_bytes("[provides.mobile]\nkind = \"list\"\n".encode("utf-16"))
    catalog = world.build([good, odd])
    assert {a["id"] for a in catalog["apps"]} == {"notes", "task"}, "the boot declaration stays in use"
    assert [e["app"] for e in catalog["errors"]] == ["task"] and "cannot be read" in catalog["errors"][0]["error"]


def test_a_manifest_that_vanishes_mid_save_keeps_the_last_good_declaration(tmp_path):
    live = mc.LiveDeclarations()
    manifest = _manifest(tmp_path, "task", {**LIST, "title_field": "edited"})
    manifest.provides["mobile"] = {**LIST, "title_field": "booted"}
    assert live.config(manifest)[0]["title_field"] == "edited"
    (manifest.path / "manifest.toml").unlink()
    table, error = live.config(manifest)
    assert table["title_field"] == "edited", "not a jump back to what was parsed at boot"
    assert "missing" in error
    # Never seen and missing: nothing better than the boot table is known, and that is not an error.
    assert mc.LiveDeclarations().config(manifest) == ({**LIST, "title_field": "booted"}, None)


def test_an_unchanged_manifest_is_not_parsed_again_but_a_same_time_edit_is(tmp_path, monkeypatch):
    import os

    live = mc.LiveDeclarations()
    manifest = _manifest(tmp_path, "task", LIST)
    parses = []
    real = mc.tomllib.load
    monkeypatch.setattr(mc.tomllib, "load", lambda handle: parses.append(1) or real(handle))
    live.config(manifest)
    live.config(manifest)
    assert len(parses) == 1
    path = manifest.path / "manifest.toml"
    stat = path.stat()
    path.write_text(path.read_text(encoding="utf-8").replace('"text"', '"title"'), encoding="utf-8")
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))  # same modification time, different size
    assert live.config(manifest)[0]["title_field"] == "title"


def test_the_version_ignores_what_the_phone_is_not_sent(tmp_path):
    row = mc.catalog_row(SimpleNamespace(id="task", name="Tasks", version="1.0.0", description="x", state="loaded"),
                         {"kind": "list"})
    assert set(row) == {"id", "name", "version", "mobile"}, "load state and launcher fields never reach the hash"


# --- the two routes, over a real ASGI app ------------------------------------------------

def _client(tmp_path, manifests, *, operator=True, enabled=None, errored=()):
    world = World(tmp_path, operator=operator)
    registry = {m.id: m for m in manifests}
    kernel = SimpleNamespace(
        apps=SimpleNamespace(manifests=registry, instances=world.instances,
                             enabled_ids=lambda: set(registry) if enabled is None else set(enabled),
                             state_of=lambda app_id: SimpleNamespace(value="error" if app_id in errored else "loaded")),
        config=SimpleNamespace(data_dir=tmp_path / "data", web_is_operator=operator),
        syslog=SimpleNamespace(warn=lambda source, message: world.warnings.append((source, message))))
    server = FastAPI()
    mc.register_mobile_catalog_routes(server, kernel, world.ensure)
    return TestClient(server), world


def test_catalog_route_serves_the_catalog_and_answers_unchanged_to_the_version_it_sent(tmp_path):
    client, world = _client(tmp_path, [_manifest(tmp_path, "task", LIST), _manifest(tmp_path, "plain", None)])
    full = client.get("/api/mobile/catalog").json()
    assert full["shape_protocol"] == mc.SHAPE_PROTOCOL and [a["id"] for a in full["apps"]] == ["task"]
    again = client.get("/api/mobile/catalog", params={"have": full["version"]}).json()
    assert again == {"unchanged": True, "version": full["version"], "shape_protocol": mc.SHAPE_PROTOCOL, "errors": []}
    assert "apps" in client.get("/api/mobile/catalog", params={"have": "0" * 32}).json()


def test_catalog_route_asks_the_loader_which_apps_failed_to_start(tmp_path):
    manifests = [_manifest(tmp_path, "task", LIST), _manifest(tmp_path, "reader", {"kind": "native", "entry": "reader"})]
    client, _ = _client(tmp_path, manifests, errored={"reader"})
    catalog = client.get("/api/mobile/catalog").json()
    assert [a["id"] for a in catalog["apps"]] == ["task"]
    assert [e["app"] for e in catalog["errors"]] == ["reader"]


def test_catalog_route_leaves_out_disabled_and_parked_apps_and_logs_refusals(tmp_path):
    manifests = [_manifest(tmp_path, "task", LIST), _manifest(tmp_path, "off", LIST),
                 _manifest(tmp_path, "parked", LIST, parked=True), _manifest(tmp_path, "bad", {"kind": "kanban"})]
    client, world = _client(tmp_path, manifests, enabled={"task", "parked", "bad"})
    catalog = client.get("/api/mobile/catalog").json()
    assert [a["id"] for a in catalog["apps"]] == ["task"]
    assert world.loads == ["task"], "an app that is not enabled is never loaded for the phone"
    assert [e["app"] for e in catalog["errors"]] == ["bad"]
    assert [source for source, _ in world.warnings] == ["mobile"]
    # An unchanged reply still tells the developer what was refused.
    assert client.get("/api/mobile/catalog", params={"have": catalog["version"]}).json()["errors"] == catalog["errors"]


def test_published_build_is_served_as_bytes_and_absent_one_is_a_plain_404(tmp_path):
    client, _ = _client(tmp_path, [])
    missing = client.get("/api/mobile/client/apk")
    assert missing.status_code == 404 and "error" in missing.json()
    folder = tmp_path / "data" / "mobile-client"
    folder.mkdir(parents=True)
    (folder / "emptyos-0.3.0-5.apk").write_bytes(b"apk-bytes!")
    (folder / "client.json").write_text(json.dumps({
        "file": "emptyos-0.3.0-5.apk", "version_code": 5, "version_name": "0.3.0", "sha256": "b" * 64, "size": 10}),
        encoding="utf-8")
    served = client.get("/api/mobile/client/apk")
    assert served.status_code == 200 and served.content == b"apk-bytes!"
    # Not text/html: the daemon rewrites every HTML response on the way out.
    assert served.headers["content-type"] == "application/octet-stream"
    assert served.headers["content-disposition"] == 'attachment; filename="emptyos-0.3.0-5.apk"'
    assert client.get("/api/mobile/catalog").json()["client"]["version_code"] == 5
    # A folder with the package's name is not a package, even where a folder reports a size
    # (it does on Linux; on Windows it reports 0, which the size check already refuses).
    (folder / "emptyos-0.3.0-5.apk").unlink()
    (folder / "emptyos-0.3.0-5.apk").mkdir()
    reported = (folder / "emptyos-0.3.0-5.apk").stat().st_size
    (folder / "client.json").write_text(json.dumps({
        "file": "emptyos-0.3.0-5.apk", "version_code": 5, "version_name": "0.3.0", "sha256": "b" * 64,
        "size": reported or 10}), encoding="utf-8")
    assert client.get("/api/mobile/client/apk").status_code == 404


# --- the two halves of the contract stay in step ------------------------------------------

ANDROID = ROOT / "clients/android/app/src/main/java/net/emptyos/mobile"  # release-filter: optional


@pytest.mark.skipif(not ANDROID.is_dir(), reason="the Android client folder is held from the public release")
def test_the_android_client_and_the_server_agree_on_protocol_and_native_screens():
    registry = (ANDROID / "ShapeRegistry.kt").read_text(encoding="utf-8")
    supported = int(re.search(r"const val SUPPORTED_PROTOCOL = (\d+)", registry).group(1))
    assert supported == mc.SHAPE_PROTOCOL, "raise both together, with the client build that draws the new shape"
    entries = set(re.findall(r'"([a-z]+)"', re.search(r"NATIVE_ENTRIES = setOf\(([^)]*)\)", registry).group(1)))
    assert entries == set(mc._NATIVE_OWNERS), "a native screen exists on both sides or neither"
    assert max(mc._KIND_PROTOCOL.values()) <= mc.SHAPE_PROTOCOL
    home = (ANDROID / "MainActivity.java").read_text(encoding="utf-8")
    for entry in entries:
        assert f'"{entry}".equals(entry)' in home, f"Home has no screen for the native entry '{entry}'"
