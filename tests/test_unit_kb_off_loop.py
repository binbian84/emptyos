"""KB's whole-corpus backlink pass runs off the event loop.

The backlink map reads every KB note's body. On 2026-11-28 a py-spy dump of
:9000 caught the asyncio main thread inside `api_notes -> list_notes ->
_build_backlink_map -> vault_read_body`, i.e. the daemon frozen for the length
of that read. These tests run the real route bodies against a fake app and
check, by thread id, that the index snapshot is taken on the loop and the file
pass happens in a worker thread. The result is the same either way, so the
thread is the only thing that can tell a fixed route from a broken one.

Kernel-free: notes.py is loaded the same way tests/test_unit_kb_verification.py
loads it.
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import threading
import types

from helpers import app_path

_KB = app_path("kb")
_pkg = types.ModuleType("eos_kb_pkg_offloop")
_pkg.__path__ = [str(_KB)]
sys.modules["eos_kb_pkg_offloop"] = _pkg


def _load(name):
    spec = importlib.util.spec_from_file_location(f"eos_kb_pkg_offloop.{name}", str(_KB / f"{name}.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[f"eos_kb_pkg_offloop.{name}"] = mod
    spec.loader.exec_module(mod)
    return mod


_load("shared")
notes_mod = _load("notes")
graph_mod = _load("graph")

NOTES = [
    {"path": "30_Resources/EmptyOS/kb/notes/a.md", "name": "a",
     "properties": {"kind": "concept", "domain": "d"}, "sections": []},
    {"path": "30_Resources/EmptyOS/kb/notes/b.md", "name": "b",
     "properties": {"kind": "concept", "domain": "d"}, "sections": []},
]
SOURCE = {"path": "10_Projects/p/docs/sources/s.md", "name": "s",
          "properties": {"kind": "clause", "domain": "d", "project": "p"}, "sections": []}
BODIES = {"30_Resources/EmptyOS/kb/notes/a.md": "see [[b]]", "30_Resources/EmptyOS/kb/notes/b.md": ""}


class _App:
    """The attributes the three routes reach, each recording its thread."""

    kernel = types.SimpleNamespace(config=types.SimpleNamespace(path=str(_KB.parents[3] / "emptyos.toml")))

    def __init__(self):
        self.threads: dict[str, list[int]] = {}
        self._inbound_citations = {}

    def _mark(self, name):
        self.threads.setdefault(name, []).append(threading.get_ident())

    def _all_notes(self, include_project=False):
        self._mark("all_notes")
        return [dict(n) for n in NOTES + ([SOURCE] if include_project else [])]

    # The real backlink pass, so the test pins where note bodies are read.
    def _build_backlink_map(self, all_notes):
        self._mark("backlink_map")
        return graph_mod._build_backlink_map(self, all_notes)

    def _kb_backlinks(self, slug, all_notes):
        self._mark("backlinks")
        return graph_mod._kb_backlinks(self, slug, all_notes)

    def _supersession_enabled(self):
        return False

    def _summarize(self, n):
        return notes_mod._summarize(self, n)

    def _note_health_flags(self, all_notes, cited_by=None):
        return notes_mod._note_health_flags(self, all_notes, cited_by)

    def list_notes(self, **kw):
        return notes_mod.list_notes(self, **kw)

    @staticmethod
    def _parse_impl_ref(ref):
        return "path", str(ref).split("::")[0], ""

    @staticmethod
    def setting_or_config(_key, default=None):
        return default

    def vault_get_properties(self, path):
        return dict(NOTES[0]["properties"])

    def vault_read_body(self, path):
        self._mark("body_read")
        return BODIES.get(path, "")

    def _kind_index(self, all_notes):
        return {}

    def _check_implemented_in(self, refs):
        return []


def _req(**q):
    return types.SimpleNamespace(query_params=q)


def _run(coro_fn):
    async def go():
        result = await coro_fn()
        return result, threading.get_ident()

    return asyncio.run(go())


def test_enriched_listing_reads_bodies_off_the_loop():
    app = _App()
    out, loop = _run(lambda: notes_mod.api_notes(app, _req(enrich="1")))
    assert {n["slug"] for n in out["notes"]} == {"a", "b"}
    assert app.threads["all_notes"] == [loop]          # the index snapshot: on the loop
    assert app.threads["body_read"] and loop not in app.threads["body_read"]
    assert next(n for n in out["notes"] if n["slug"] == "b")["backlink_count"] == 1


def test_enriched_project_listing_includes_that_projects_sources():
    app = _App()
    out, _loop = _run(lambda: notes_mod.api_notes(app, _req(enrich="1", project="p")))
    assert [n["slug"] for n in out["notes"]] == ["s"]


def test_plain_listing_never_builds_the_backlink_map():
    app = _App()
    out, _loop = _run(lambda: notes_mod.api_notes(app, _req()))
    assert len(out["notes"]) == 2
    assert "backlink_map" not in app.threads and "body_read" not in app.threads


def test_health_reads_bodies_off_the_loop():
    app = _App()
    out, loop = _run(lambda: notes_mod.health(app))
    assert set(notes_mod._HEALTH_SEVERITY) <= set(out)
    assert app.threads["all_notes"] == [loop]
    assert app.threads["body_read"] and loop not in app.threads["body_read"]


def test_note_detail_reads_backlinks_off_the_loop():
    app = _App()
    out, loop = _run(lambda: notes_mod.get_note(app, "b"))
    assert out["slug"] == "b" and [r["slug"] for r in out["backlinks"]] == ["a"]
    assert app.threads["all_notes"] == [loop]
    assert app.threads["backlinks"] and loop not in app.threads["backlinks"]
