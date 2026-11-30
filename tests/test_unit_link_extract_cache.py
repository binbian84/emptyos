"""The link index re-parses only the notes that changed.

WHY THIS EXISTS
---------------
`LinkApp.index()` used to read and parse every vault note on every rebuild,
and a rebuild follows every `vault:changed`. On the live vault that is
`find_links` over ~1 GB of markdown: 37 s of pure-Python CPU (measured
2026-11-28). It runs in a worker thread, but a CPU-bound thread still holds the
GIL, so the event loop got the GIL back only in turns: a py-spy recording
caught one worker thread busy in 2,382 of ~2,500 samples while `/api/health`
took 1-26 s after a boot.

`_scan_links` keeps each note's raw link targets keyed by (mtime, size), saved
under the app's data dir, so a rebuild stats every note and parses only the
changed ones, and a restart does not pay the full parse either.

No daemon: the app module is loaded standalone, as in test_unit_link_scan.py.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

from helpers import load_app_module  # noqa: E402


@pytest.fixture(scope="module")
def link_mod():
    return load_app_module("link", "app", preload=("linkindex",))


def _write(p: Path, text: str, *, age_s: float = 60.0):
    """Write a note dated `age_s` in the past, outside the 2 s racy window, so
    a test can tell "cached" from "too fresh to trust" on purpose."""
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    if age_s:
        t = time.time_ns() - int(age_s * 1e9)
        os.utime(p, ns=(t, t))


@pytest.fixture
def vault(tmp_path):
    v = tmp_path / "vault"
    _write(v / "hub.md", "See [[nested/alpha]] and [[beta]].\n")
    _write(v / "nested/alpha.md", "Links back to [[hub]].\n```\n[[in-code]]\n```\n")
    _write(v / "beta.md", "No outgoing links here.\n")
    _write(v / "dangling.md", "Points at [[nothing-at-all]].\n")
    return v


def _app(link_mod, vault, cache_file: Path | None = None):
    app = object.__new__(link_mod.LinkApp)
    app._notes_dir = lambda: vault
    app._index = None
    app._write_locks = {}
    app._link_cache = None
    app._link_cache_saved = 0.0
    app._link_cache_path = lambda: cache_file
    return app


@pytest.fixture
def parses(link_mod, monkeypatch):
    """Every note `find_links` was asked to parse, in order."""
    seen: list[str] = []
    real = link_mod.linkindex.find_links

    def counting(text):
        seen.append(text)
        return real(text)

    monkeypatch.setattr(link_mod.linkindex, "find_links", counting)
    return seen


def _texts(vault: Path) -> dict[str, str]:
    return {p.relative_to(vault).as_posix(): p.read_text(encoding="utf-8")
            for p in vault.rglob("*.md")}


def test_index_matches_a_full_parse(link_mod, vault):
    ix = asyncio.run(_app(link_mod, vault).index())
    full = link_mod.linkindex.build_index(_texts(vault))
    assert ix == full
    assert ix["total_links"] == 4      # the [[in-code]] link is ignored


def test_unchanged_notes_are_not_parsed_again(link_mod, vault, parses):
    app = _app(link_mod, vault)
    first = asyncio.run(app.index())
    assert len(parses) == 4
    asyncio.run(app.on_vault_changed({}))
    again = asyncio.run(app.index())
    assert len(parses) == 4, "a rebuild with no file changes re-parsed notes"
    assert again == first


def test_a_changed_note_is_parsed_and_its_links_move(link_mod, vault, parses):
    app = _app(link_mod, vault)
    asyncio.run(app.index())
    _write(vault / "beta.md", "Now links to [[dangling]] as well.\n")
    asyncio.run(app.on_vault_changed({}))
    ix = asyncio.run(app.index())
    assert parses[-1] == "Now links to [[dangling]] as well.\n" and len(parses) == 5
    assert ix["out"]["beta.md"] == {"dangling.md"}
    assert ix["inn"]["dangling.md"] == {"beta.md"}


def test_same_size_edit_with_a_new_mtime_is_parsed(link_mod, vault, parses):
    app = _app(link_mod, vault)
    asyncio.run(app.index())
    p = vault / "hub.md"
    st = p.stat()
    _write(p, "See [[nested/alpha]] and [[gone]].\n")
    assert p.stat().st_size == st.st_size
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
    asyncio.run(app.on_vault_changed({}))
    ix = asyncio.run(app.index())
    assert ix["out"]["hub.md"] == {"nested/alpha.md"} and "gone" in ix["unresolved"]


def test_deleted_and_added_notes(link_mod, vault):
    app = _app(link_mod, vault)
    asyncio.run(app.index())
    (vault / "dangling.md").unlink()
    _write(vault / "new.md", "[[beta]]\n")
    asyncio.run(app.on_vault_changed({}))
    ix = asyncio.run(app.index())
    assert "dangling.md" not in ix["paths"] and "nothing-at-all" not in ix["unresolved"]
    assert ix["inn"]["beta.md"] == {"hub.md", "new.md"}


def test_saved_cache_spares_a_restart_the_full_parse(link_mod, vault, parses, tmp_path):
    cache_file = tmp_path / "data" / "link-extract.json"
    cache_file.parent.mkdir()
    first = asyncio.run(_app(link_mod, vault, cache_file).index())
    assert cache_file.exists() and len(parses) == 4
    restarted = asyncio.run(_app(link_mod, vault, cache_file).index())
    assert len(parses) == 4, "a new instance re-parsed notes the saved cache covers"
    assert restarted == first


@pytest.mark.parametrize("field,value", [("parser", "0000"), ("root", "D:/elsewhere")])
def test_cache_from_another_vault_or_parser_is_ignored(link_mod, vault, parses, tmp_path, field, value):
    cache_file = tmp_path / "link-extract.json"
    asyncio.run(_app(link_mod, vault, cache_file).index())
    data = json.loads(cache_file.read_text(encoding="utf-8"))
    data[field] = value
    cache_file.write_text(json.dumps(data), encoding="utf-8")
    asyncio.run(_app(link_mod, vault, cache_file).index())
    assert len(parses) == 8


def test_unreadable_cache_file_falls_back_to_a_full_parse(link_mod, vault, parses, tmp_path):
    cache_file = tmp_path / "link-extract.json"
    cache_file.write_text("{not json", encoding="utf-8")
    ix = asyncio.run(_app(link_mod, vault, cache_file).index())
    assert len(parses) == 4 and ix["total_links"] == 4


def test_saves_are_throttled_after_the_first(link_mod, vault, tmp_path):
    cache_file = tmp_path / "link-extract.json"
    app = _app(link_mod, vault, cache_file)
    asyncio.run(app.index())
    saved = cache_file.read_text(encoding="utf-8")
    _write(vault / "beta.md", "Changed [[hub]].\n")
    asyncio.run(app.on_vault_changed({}))
    ix = asyncio.run(app.index())
    assert ix["out"]["beta.md"] == {"hub.md"}             # the in-memory cache is current
    assert cache_file.read_text(encoding="utf-8") == saved  # the file waits for the next window


FRESH = "[[beta]]\n"


def test_a_note_too_fresh_to_trust_is_read_again(link_mod, vault, parses):
    _write(vault / "fresh.md", FRESH, age_s=0)
    app = _app(link_mod, vault)
    asyncio.run(app.index())
    asyncio.run(app.on_vault_changed({}))
    asyncio.run(app.index())
    assert [t for t in parses if t == FRESH] == [FRESH, FRESH]
    assert len(parses) == 6          # the four aged notes once, the fresh one twice


def test_same_mtime_new_size_is_parsed(link_mod, vault):
    app = _app(link_mod, vault)
    asyncio.run(app.index())
    p = vault / "beta.md"
    st = p.stat()
    p.write_text("This note grew a link to [[hub]].\n", encoding="utf-8")
    assert p.stat().st_size != st.st_size
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))
    asyncio.run(app.on_vault_changed({}))
    ix = asyncio.run(app.index())
    assert ix["out"]["beta.md"] == {"hub.md"}


def test_an_unreadable_note_is_left_out_as_before(link_mod, vault):
    (vault / "bad.md").write_bytes(bytes([0xFF, 0xFE]) + b" [[hub]] " + bytes([0x80]))
    ix = asyncio.run(_app(link_mod, vault).index())
    assert "bad.md" not in ix["paths"] and ix["inn"]["hub.md"] == {"nested/alpha.md"}


def test_an_unmounted_vault_keeps_the_saved_cache(link_mod, vault, parses, tmp_path):
    cache_file = tmp_path / "link-extract.json"
    app = _app(link_mod, vault, cache_file)
    asyncio.run(app.index())
    saved = cache_file.read_text(encoding="utf-8")
    away = vault.with_name("vault-away")
    vault.rename(away)
    try:
        asyncio.run(app.on_vault_changed({}))
        assert asyncio.run(app.index())["paths"] == []
    finally:
        away.rename(vault)
    assert cache_file.read_text(encoding="utf-8") == saved
    # Back again: the same instance must not re-parse a vault it already holds.
    asyncio.run(app.on_vault_changed({}))
    assert len(asyncio.run(app.index())["paths"]) == 4
    assert len(parses) == 4


def test_a_malformed_cache_entry_is_parsed_again(link_mod, vault, parses, tmp_path):
    cache_file = tmp_path / "link-extract.json"
    asyncio.run(_app(link_mod, vault, cache_file).index())
    data = json.loads(cache_file.read_text(encoding="utf-8"))
    data["entries"]["hub.md"][2] = "nested/alpha"      # a string, not a list
    cache_file.write_text(json.dumps(data), encoding="utf-8")
    ix = asyncio.run(_app(link_mod, vault, cache_file).index())
    assert len(parses) == 5 and ix["out"]["hub.md"] == {"nested/alpha.md", "beta.md"}


def test_fingerprint_covers_both_parser_modules(link_mod, monkeypatch, tmp_path):
    """A change to `strip_code` (shared markdown module) changes what
    `find_links` returns, so it must invalidate a saved cache too."""
    from emptyos.sdk import markdown_render

    monkeypatch.setattr(link_mod, "_FINGERPRINT", None)
    before = link_mod._extract_fingerprint()
    copy = tmp_path / "markdown_render.py"
    copy.write_bytes(Path(markdown_render.__file__).read_bytes() + b"\n# changed\n")
    monkeypatch.setattr(markdown_render, "__file__", str(copy))
    monkeypatch.setattr(link_mod, "_FINGERPRINT", None)
    assert link_mod._extract_fingerprint() != before
