"""The dedicated live fixture workflow must record ownership before later requests."""
import hashlib
import importlib.util
import json
import sys
from pathlib import Path
from urllib.parse import urlsplit

import pytest

spec = importlib.util.spec_from_file_location("home_reading_fixture", Path(__file__).parents[1] / "scripts/home_reading_fixture.py")
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)


@pytest.fixture
def workflow(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    vault.mkdir()
    record_path = tmp_path / "record.json"
    (tmp_path / "emptyos.toml").write_text(f'[notes]\npath={json.dumps(str(vault))}\n[network]\nauth_token="sentinel-secret"\n')
    monkeypatch.setattr(fixture, "ROOT", tmp_path)
    monkeypatch.setattr(fixture, "RECORD", record_path)

    class Reply:
        def __init__(self, value):
            self.value = value

        def raise_for_status(self):
            pass

        def json(self):
            return self.value

    class Server:
        def __init__(self):
            self.headers = {}
            self.fail_read = False

        def request(self, method, url, timeout, **kwargs):
            route = urlsplit(url).path
            if route == "/reader/api/originals":
                name, content = kwargs["files"]["file"]
                id_ = hashlib.sha256(content).hexdigest()[:32]
                source = f"books/{id_}{Path(name).suffix}"
                note = f"notes/{Path(name).stem}-{id_[:8]}.md"
                for path, body in ((source, content), (note, ("# " + name).encode())):
                    full = vault / path
                    full.parent.mkdir(parents=True, exist_ok=True)
                    full.write_bytes(body)
                return Reply({"book": {"id": id_, "source_file": source, "note_path": note}})
            if route == "/api/vault/read":
                if self.fail_read:
                    raise RuntimeError("Follow-up read failed")
                return Reply({"content": (vault / kwargs["params"]["path"]).read_text(encoding="utf-8")})
            if route == "/api/vault/write":
                full = vault / kwargs["json"]["path"]
                full.parent.mkdir(parents=True, exist_ok=True)
                full.write_text(kwargs["json"]["content"], encoding="utf-8")
                return Reply({"ok": True})
            if route == "/notebook/api/mobile-note":
                return Reply({"html": "indexed fixture"})
            raise AssertionError(route)

    server = Server()

    def client(**kwargs):
        server.client_kwargs = kwargs
        return server

    monkeypatch.setattr(fixture.httpx, "Client", client)

    def run(action):
        monkeypatch.setattr(sys, "argv", ["fixture", action])
        fixture.main()

    return run, server, vault, record_path


def test_prepare_cleanup_prepare_is_reusable_and_preserves_other_files(workflow):
    run, _, vault, record = workflow
    run("prepare")
    first = json.loads(record.read_text())
    unrelated = vault / "user-note.md"
    unrelated.write_text("Keep this")
    run("cleanup")
    assert all(not (vault / item["path"]).exists() for item in first["files"])
    assert unrelated.read_text() == "Keep this"
    run("prepare")
    assert json.loads(record.read_text())["prefix"] != first["prefix"]
    run("cleanup")


def test_the_client_follows_the_login_redirect(workflow):
    # Password-mode /login answers 302 with the session cookie; httpx raises on
    # a 302 unless told to follow it, which requests did by default.
    run, server, _, _ = workflow
    run("prepare")
    assert server.client_kwargs.get("follow_redirects") is True


def test_failed_followup_read_still_has_durable_cleanup_record(workflow):
    run, server, vault, record = workflow
    server.fail_read = True
    with pytest.raises(RuntimeError, match="Follow-up"):
        run("prepare")
    owned = json.loads(record.read_text())["files"]
    assert len(owned) == 2 and all((vault / item["path"]).exists() for item in owned)
    run("cleanup")
    assert all(not (vault / item["path"]).exists() for item in owned)


def test_cleanup_refuses_changed_source_bytes(workflow):
    run, _, vault, record = workflow
    run("prepare")
    source = vault / json.loads(record.read_text())["files"][0]["path"]
    source.write_bytes(b"changed")
    with pytest.raises(ValueError, match="bytes changed"):
        run("cleanup")
    assert source.read_bytes() == b"changed"


def test_restore_rejects_outside_vault_path(workflow):
    run, _, _, record = workflow
    run("prepare")
    value = json.loads(record.read_text())
    value["files"][-1]["path"] = "../escaped.md"
    record.write_text(json.dumps(value))
    with pytest.raises(ValueError, match="escaped Vault"):
        run("restore-missing")
