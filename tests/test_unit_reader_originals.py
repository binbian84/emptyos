"""Original-book API behavior with a temporary vault and no daemon."""

from __future__ import annotations

import importlib.util
import json
import sys
import types
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from starlette.responses import JSONResponse


_READER = Path(__file__).resolve().parent.parent / "apps/public/standard/reader"
_PKG = "reader_originals_test"
_PARENT = types.ModuleType(_PKG)
_PARENT.__path__ = [str(_READER)]
sys.modules[_PKG] = _PARENT
for _name in ("_helpers", "importing", "original_notes", "originals"):
    _spec = importlib.util.spec_from_file_location(f"{_PKG}.{_name}", _READER / f"{_name}.py")
    _mod = importlib.util.module_from_spec(_spec)
    sys.modules[_spec.name] = _mod
    _spec.loader.exec_module(_mod)
originals = sys.modules[f"{_PKG}.originals"]


class Upload:
    filename = "道德经.txt"

    def __init__(self, data):
        self.data = data

    async def read(self, limit):
        return self.data[:limit]


class Request:
    def __init__(self, *, form=None, body=None, doc_id="", ann_id=""):
        self._form = form or {}
        self.body = body or {}
        self.path_params = {"doc_id": doc_id, "ann_id": ann_id}
        self.query_params = {}

    async def form(self):
        return self._form


class App(originals.OriginalsMixin):
    def __init__(self, root):
        self.vault_root = root
        self.rows = []
        self.state_data = {}

    def vault_query(self, *, tags):
        return list(self.rows)

    def vault_config(self, key, default):
        return default

    def vault_create_note(self, rel, frontmatter, body):
        path = self.vault_root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        header = "---\n" + "".join(f"{key}: {json.dumps(value, ensure_ascii=False)}\n"
                                    for key, value in frontmatter.items()) + "---\n\n"
        path.write_bytes((header + body).encode())
        self.rows.append({"path": rel, "properties": frontmatter})

    def vault_force_index(self, path):
        pass

    @asynccontextmanager
    async def write_lock(self, name):
        yield

    @asynccontextmanager
    async def note_lock(self, name):
        yield

    async def emit(self, event, detail):
        pass

    async def safe_json(self, request):
        return request.body

    def save_state(self, state):
        pass


@pytest.mark.asyncio
async def test_original_bytes_dedupe_notes_and_source_change(tmp_path):
    app = App(tmp_path)
    payload = "第一章\n道可道，非常道。".encode()
    req = Request(form={"file": Upload(payload)})
    created = await app.api_import_original(req)
    assert created["ok"] is True and created["existing"] is False
    book = created["book"]
    source = tmp_path / book["source_file"]
    note = tmp_path / book["note_path"]
    assert source.read_bytes() == payload
    assert note.is_file()
    again = await app.api_import_original(req)
    assert again["existing"] is True and len(app.rows) == 1
    (tmp_path / "30_Resources/Books/random.md").write_text("Not a book")
    app.rows.append({"path": "30_Resources/Books/random.md", "properties": {
        "title": "Ordinary note", "document_id": "b" * 32,
        "source_file": book["source_file"], "source_sha256": book["sha256"],
    }})
    assert len((await app.api_originals(Request()))["books"]) == 1

    bad = await app.api_original_annotation_add(Request(doc_id=book["id"], body={
        "kind": "highlight", "quote": "道可道", "locator": {"start": 7, "end": 10},
    }))
    assert isinstance(bad, JSONResponse) and bad.status_code == 400

    ann = await app.api_original_annotation_add(Request(doc_id=book["id"], body={
        "kind": "highlight", "quote": "道可道", "note": "First note",
        "locator": {"start": 4, "end": 7},
    }))
    assert ann["ok"]
    note.write_bytes(note.read_bytes().replace(b"First note", b"Hand edited"))
    detail = await app.api_original(Request(doc_id=book["id"]))
    assert detail["annotations"][0]["note"] == "Hand edited"
    edited = await app.api_original_annotation_edit(Request(doc_id=book["id"], ann_id=ann["annotation"]["id"],
                                                       body={"note": "Phone edit"}))
    assert edited["annotation"]["note"] == "Phone edit"
    assert "Phone edit" in note.read_text(encoding="utf-8")
    bookmark = await app.api_original_annotation_add(Request(doc_id=book["id"], body={
        "kind": "bookmark", "locator": {"start": 2, "end": 2},
    }))
    deleted = await app.api_original_annotation_delete(Request(doc_id=book["id"],
                                                         ann_id=bookmark["annotation"]["id"]))
    assert deleted["ok"] is True
    assert [item["id"] for item in (await app.api_original(Request(doc_id=book["id"])))["annotations"]] == [ann["annotation"]["id"]]
    saved = await app.api_original_progress(Request(doc_id=book["id"], body={"locator": {"offset": 7}}))
    assert saved["progress"]["locator"] == {"offset": 7}
    assert (await app.api_original(Request(doc_id=book["id"])))["progress"]["locator"] == {"offset": 7}

    source.write_bytes("changed".encode())
    detail = await app.api_original(Request(doc_id=book["id"]))
    assert detail["source_changed"] is True
    assert detail["annotations"][0]["needs_relocation"] is True
    assert detail["annotations"][0]["quote"] == "道可道"
    response = await app.api_original_file(Request(doc_id=book["id"]))
    assert isinstance(response, JSONResponse) and response.status_code == 409
    progress = await app.api_original_progress(Request(doc_id=book["id"], body={"locator": {"offset": 9}}))
    assert isinstance(progress, JSONResponse) and progress.status_code == 409


@pytest.mark.asyncio
async def test_invalid_path_cannot_be_served(tmp_path):
    app = App(tmp_path)
    external = tmp_path.parent / "outside.txt"
    external.write_text("secret", encoding="utf-8")
    app.rows.append({"path": "note.md", "properties": {
        "title": "Bad", "tags": ["reader-original"], "document_id": "a" * 32,
        "source_file": "../../outside.txt", "source_sha256": "x",
    }})
    assert (await app.api_originals(Request()))["books"] == []
    response = await app.api_original_file(Request(doc_id="a" * 32))
    assert isinstance(response, JSONResponse) and response.status_code == 404

    source = tmp_path / "inside.txt"
    source.write_text("safe", encoding="utf-8")
    app.rows.append({"path": "../../outside.txt", "properties": {
        "title": "Bad note path", "tags": ["reader-original"],
        "document_id": "c" * 32, "source_file": "inside.txt", "source_sha256": "x",
    }})
    assert (await app.api_originals(Request()))["books"] == []


@pytest.mark.asyncio
async def test_import_without_vault_index_can_be_listed_and_deduped(tmp_path):
    class NoIndexApp(App):
        def vault_query(self, *, tags):
            return []

    app = NoIndexApp(tmp_path)
    request = Request(form={"file": Upload(b"plain text")})
    first = await app.api_import_original(request)
    assert first["book"]["title"] == "道德经"
    assert len((await app.api_originals(Request()))["books"]) == 1
    second = await app.api_import_original(request)
    assert second["existing"] is True
