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
fulltext_mod = _load("fulltext")
compose_mod = _load("compose")

NOTES = [
    {"path": "30_Resources/EmptyOS/kb/notes/a.md", "name": "a",
     "properties": {"kind": "concept", "domain": "d"}, "sections": []},
    {"path": "30_Resources/EmptyOS/kb/notes/b.md", "name": "b",
     "properties": {"kind": "concept", "domain": "d"}, "sections": []},
]
SOURCE = {"path": "10_Projects/p/docs/sources/s.md", "name": "s",
          "properties": {"kind": "clause", "domain": "d", "project": "p"}, "sections": []}
REFERENCE = {"path": "30_Resources/EmptyOS/kb/notes/ref.md", "name": "ref",
             "properties": {"kind": "reference", "domain": "d", "standard_id": "STD-1",
                            "local_text": "fulltext/STD-1.md"}, "sections": []}
BODIES = {"30_Resources/EmptyOS/kb/notes/a.md": "see [[b]]", "30_Resources/EmptyOS/kb/notes/b.md": ""}


class _App:
    """The attributes the KB routes under test reach, each recording its thread."""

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
        for n in NOTES + [REFERENCE]:
            if n["path"] == path:
                return dict(n["properties"])
        return {}

    # A reference note's landing TOC: the real compose/fulltext helpers, with
    # the full-text read recording its thread.
    def _clauses_for_standard(self, standard_id, standard="", edition=""):
        return [{"slug": "c1", "clause": "1.1"}]

    def _chapter_titles(self, props):
        return compose_mod._chapter_titles(self, props)

    def _read_fulltext_for(self, props):
        self._mark("fulltext_read")
        return fulltext_mod._read_fulltext_for(self, props)

    def vault_read_body(self, path):
        self._mark("body_read")
        return BODIES.get(path, "")

    def _kind_index(self, all_notes):
        return {}

    def _check_implemented_in(self, refs):
        return []


def _req(**q):
    return types.SimpleNamespace(query_params=q)


def _req_path(slug, **q):
    return types.SimpleNamespace(path_params={"slug": slug}, query_params=q)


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


def test_reference_note_reads_its_full_text_off_the_loop(tmp_path):
    (tmp_path / "fulltext").mkdir()
    (tmp_path / "fulltext" / "STD-1.md").write_text("Contents\n1 Scope ..... 1\n", encoding="utf-8")
    app = _App()
    app.vault_root = tmp_path
    app._all_notes = lambda include_project=False: (app._mark("all_notes"), [dict(REFERENCE)])[1]
    out, loop = _run(lambda: notes_mod.get_note(app, "ref"))
    assert out["slug"] == "ref" and [c["no"] for c in out["chapters"]] == ["1"]
    assert app.threads["fulltext_read"] and loop not in app.threads["fulltext_read"]


# ── full-text reader, compose and atomize routes (fulltext.py, compose.py) ──

ARCHIVE = "Contents\n1 Scope ..... 1\n1.1 General ..... 1\n\n1 Scope\n1.1 General\nThe body of clause 1.1.\n"


class _RefApp(_App):
    """A reference note with a stored archive and one clause note."""

    def __init__(self, root):
        super().__init__()
        self.vault_root = root
        (root / "fulltext").mkdir()
        (root / "fulltext" / "STD-1.md").write_text(ARCHIVE, encoding="utf-8")
        self.emitted = []

    def _fulltext_enabled(self):
        return True

    def _composed_enabled(self):
        return True

    def _note_by_slug(self, slug):
        return dict(REFERENCE) if slug == "ref" else None

    def _clauses_for_standard(self, standard_id, standard="", edition=""):
        return [{"slug": "c1", "clause": "1.1", "clause_title": "General", "edition": ""}]

    def _compose_clauses(self, slug):
        return compose_mod._compose_clauses(self, slug)

    def _slug_to_path(self):
        return {"c1": "30_Resources/EmptyOS/kb/sources/c1.md"}

    def _write_clause_specs(self, specs, *, dry_run):
        return compose_mod._write_clause_specs(self, specs, dry_run=dry_run)

    async def emit(self, *a, **k):
        self.emitted.append(a)


def _off_loop(app, name, loop):
    return bool(app.threads.get(name)) and loop not in app.threads[name]


def test_fulltext_index_reads_the_archive_off_the_loop(tmp_path):
    app = _RefApp(tmp_path)
    out, loop = _run(lambda: fulltext_mod.api_fulltext_index(app, _req_path("ref")))
    assert out.get("ok") and out["has_fulltext"] is True
    assert _off_loop(app, "fulltext_read", loop)


def test_fulltext_section_reads_the_archive_off_the_loop(tmp_path):
    app = _RefApp(tmp_path)
    out, loop = _run(lambda: fulltext_mod.api_fulltext_section(app, _req_path("ref", no="1.1")))
    assert out.get("ok") and out["no"] == "1.1"
    assert _off_loop(app, "fulltext_read", loop)


def test_fulltext_index_without_an_archive_still_answers(tmp_path):
    app = _RefApp(tmp_path)
    (tmp_path / "fulltext" / "STD-1.md").unlink()
    out, _loop = _run(lambda: fulltext_mod.api_fulltext_index(app, _req_path("ref")))
    assert out == {"error": "no full text stored", "has_fulltext": False}


def test_compose_index_reads_the_archive_off_the_loop(tmp_path):
    app = _RefApp(tmp_path)
    out, loop = _run(lambda: compose_mod.api_compose_index(app, _req_path("ref")))
    assert out.get("ok") and [c["no"] for c in out["chapters"]] == ["1"]
    assert _off_loop(app, "fulltext_read", loop)


def test_compose_chapter_reads_clause_bodies_off_the_loop(tmp_path):
    app = _RefApp(tmp_path)
    out, loop = _run(lambda: compose_mod.api_compose_chapter(app, _req_path("ref", chapter="1")))
    assert out.get("ok") and [s["slug"] for s in out["sections"]] == ["c1"]
    assert _off_loop(app, "body_read", loop)


def test_atomize_reads_the_archive_off_the_loop(tmp_path):
    app = _RefApp(tmp_path)
    out, loop = _run(lambda: compose_mod.atomize_standard(app, "ref", dry_run=True))
    assert out.get("ok") and out["dry_run"] is True
    assert _off_loop(app, "fulltext_read", loop)


def test_atomize_plans_off_the_loop(tmp_path, monkeypatch):
    app = _RefApp(tmp_path)
    real = compose_mod.plan_atomization

    def recording(*a, **k):
        app._mark("plan")
        return real(*a, **k)

    monkeypatch.setattr(compose_mod, "plan_atomization", recording)
    out, loop = _run(lambda: compose_mod.atomize_standard(app, "ref", dry_run=True))
    assert out.get("ok")
    assert _off_loop(app, "plan", loop)


# ── a source's clause list (sources.py) ──

sources_mod = _load("sources")

SRC_REF = {"path": "10_Projects/p/docs/sources/doc.md", "name": "doc",
           "properties": {"kind": "reference", "standard_id": "SPEC-1", "project": "p"}}
SRC_CLAUSES = [
    {"path": f"10_Projects/p/docs/sources/doc-{no}.md", "name": f"doc-{no}",
     "properties": {"kind": "clause", "standard_id": "spec-1", "project": "p", "clause": no}}
    for no in ("2.1", "1.10", "1.2")
]


class _SrcApp(_App):
    """One project-scoped source with three clause notes, listed out of order."""

    def _note_by_slug(self, slug):
        self._mark("all_notes")                         # a whole-index walk too
        return dict(SRC_REF) if slug == "doc" else None

    def _all_notes(self, include_project=False):
        self._mark("all_notes")
        return [dict(n) for n in SRC_CLAUSES] if include_project else []

    def vault_read_body(self, path):
        self._mark("body_read")
        return "body of " + path.rsplit("-", 1)[-1]

    def source_clauses(self, slug, bodies=True):
        return sources_mod.source_clauses(self, slug, bodies=bodies)


def test_source_clauses_reads_bodies_off_the_loop():
    app = _SrcApp()
    out, loop = _run(lambda: sources_mod.source_clauses(app, "doc"))
    assert [c["clause"] for c in out["clauses"]] == ["1.2", "1.10", "2.1"]
    assert [c["body"] for c in out["clauses"]] == ["body of 1.2.md", "body of 1.10.md", "body of 2.1.md"]
    assert app.threads["all_notes"] == [loop, loop]    # slug lookup + index walk: on the loop
    assert _off_loop(app, "body_read", loop)
    assert len(app.threads["body_read"]) == 3


def test_source_clauses_unknown_source_answers_in_band():
    app = _SrcApp()
    out, _loop = _run(lambda: sources_mod.api_source_clauses(app, _req_path("nope")))
    assert out == {"error": "source not found", "slug": "nope"}
    assert "body_read" not in app.threads


def test_source_clauses_outline_reads_no_bodies():
    app = _SrcApp()
    out, _loop = _run(lambda: sources_mod.source_clauses(app, "doc", bodies=False))
    assert out["count"] == 3 and all("body" not in c for c in out["clauses"])
    assert "body_read" not in app.threads


def test_source_clauses_route_answers_the_list_not_a_coroutine():
    app = _SrcApp()
    out, loop = _run(lambda: sources_mod.api_source_clauses(app, _req_path("doc", bodies="1")))
    assert out.get("ok") and out["count"] == 3 and out["clauses"][0]["body"] == "body of 1.2.md"
    assert _off_loop(app, "body_read", loop)
