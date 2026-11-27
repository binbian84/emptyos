"""Unit tests for the VaultIndex rescan split (async-wedge fix).

_periodic_rescan now runs _walk_mtimes (pure IO) on a thread and _apply_scan
(self._files mutation) on the loop. These tests pin that the split detects
new/changed/deleted files identically and that _walk_mtimes never mutates state.
"""

from __future__ import annotations

import asyncio
import os

import pytest

from emptyos.runtime.vault_index import VaultIndex


def _vi(tmp_path):
    vi = VaultIndex(kernel=None)
    vi._vault = tmp_path
    return vi


def test_walk_mtimes_is_pure(tmp_path):
    (tmp_path / "a.md").write_text("---\nkind: doc\n---\nbody", encoding="utf-8")
    vi = _vi(tmp_path)
    walk = vi._walk_mtimes()
    assert "a.md" in walk
    abs_path, mtime = walk["a.md"]
    assert abs_path.name == "a.md" and isinstance(mtime, float)
    # pure: did not populate the index
    assert vi._files == {}


def test_incremental_scan_detects_new_changed_deleted(tmp_path):
    (tmp_path / "a.md").write_text("---\nstatus: open\n---\nx", encoding="utf-8")
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "b.md").write_text("y", encoding="utf-8")

    vi = _vi(tmp_path)
    assert vi._incremental_scan() == 2
    assert set(vi._files) == {"a.md", "sub/b.md"}
    assert vi._files["a.md"]["properties"]["status"] == "open"

    # unchanged → 0 updates
    assert vi._incremental_scan() == 0

    # change a.md with a forced-future mtime so the mtime check fires
    (tmp_path / "a.md").write_text("---\nstatus: closed\n---\nx", encoding="utf-8")
    future = os.path.getmtime(tmp_path / "a.md") + 100
    os.utime(tmp_path / "a.md", (future, future))
    assert vi._incremental_scan() == 1
    assert vi._files["a.md"]["properties"]["status"] == "closed"

    # delete b.md → removed
    (sub / "b.md").unlink()
    assert vi._incremental_scan() == 1
    assert set(vi._files) == {"a.md"}


def test_apply_scan_runs_on_prebuilt_walk(tmp_path):
    (tmp_path / "a.md").write_text("z", encoding="utf-8")
    vi = _vi(tmp_path)
    walk = vi._walk_mtimes()
    assert vi._apply_scan(walk) == 1
    assert "a.md" in vi._files


def test_a_note_created_while_the_walk_ran_is_kept(tmp_path):
    # The periodic rescan walks on a thread while the loop keeps serving. A
    # note created in between is indexed but missing from the walk; dropping
    # it hid the note for 30 s and made an app create a second one.
    (tmp_path / "a.md").write_text("x", encoding="utf-8")
    vi = _vi(tmp_path)
    vi._incremental_scan()
    since = vi._index_seq
    walk = vi._walk_mtimes()                      # the thread's snapshot...
    (tmp_path / "new.md").write_text("---\ntags:\n  - t\n---\nb", encoding="utf-8")
    vi._index_one("new.md", tmp_path / "new.md")  # ...then a note is created
    vi._apply_scan(walk, since)
    assert "new.md" in vi._files
    assert vi.find(tags=["t"])                     # and a query still finds it
    # once deleted, the next rescan drops it as before
    (tmp_path / "new.md").unlink()
    since = vi._index_seq
    vi._apply_scan(vi._walk_mtimes(), since)
    assert "new.md" not in vi._files


def test_stale_entries_the_walk_misses_are_still_dropped(tmp_path):
    # Entries indexed BEFORE the walk started and missing from it are wrong
    # keys or gone: a dot-folder, a backslash key, another case than on disk
    # (a case-only rename whose event was missed). The rescan exists to
    # clean these up, and must keep doing so.
    (tmp_path / ".trash").mkdir()
    (tmp_path / ".trash" / "x.md").write_text("x", encoding="utf-8")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "y.md").write_text("y", encoding="utf-8")
    vi = _vi(tmp_path)
    vi._incremental_scan()
    vi._index_one(".trash/x.md", tmp_path / ".trash" / "x.md")
    vi._index_one("sub" + "\\" + "y.md", tmp_path / "sub" / "y.md")
    vi._index_one("SUB/Y.md", tmp_path / "SUB" / "Y.md")
    stale = {".trash/x.md", "sub\\y.md", "SUB/Y.md"} & set(vi._files)
    assert ".trash/x.md" in stale and "sub\\y.md" in stale  # the case key needs a case-blind disk
    since = vi._index_seq
    vi._apply_scan(vi._walk_mtimes(), since)
    assert set(vi._files) == {"sub/y.md"}


@pytest.mark.asyncio
async def test_periodic_rescan_keeps_a_note_created_during_its_walk(tmp_path, monkeypatch):
    # the wiring, not just the helper: the loop must read the counter before
    # its walk and hand it to _apply_scan
    (tmp_path / "a.md").write_text("x", encoding="utf-8")
    vi = _vi(tmp_path)
    vi._incremental_scan()
    sleeps = []

    async def one_round(_s):
        sleeps.append(_s)
        if len(sleeps) > 1:
            raise asyncio.CancelledError

    async def walk_then_create(fn, *args, **kwargs):
        walk = fn(*args, **kwargs)
        (tmp_path / "new.md").write_text("n", encoding="utf-8")
        vi._index_one("new.md", tmp_path / "new.md")  # created mid-walk
        return walk

    monkeypatch.setattr(asyncio, "sleep", one_round)
    monkeypatch.setattr(asyncio, "to_thread", walk_then_create)
    with pytest.raises(asyncio.CancelledError):
        await vi._periodic_rescan()
    assert "new.md" in vi._files


@pytest.mark.asyncio
async def test_full_scan_builds_off_loop_then_swaps(tmp_path, monkeypatch):
    (tmp_path / "a.md").write_text("---\ntags: [one]\n---\nz", encoding="utf-8")
    vi = _vi(tmp_path)
    calls = []
    real_to_thread = asyncio.to_thread

    async def recording_to_thread(fn, *args, **kwargs):
        calls.append(fn.__name__)
        return await real_to_thread(fn, *args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", recording_to_thread)
    assert await vi._full_scan() == 1
    assert calls == ["_scan_all"]
    assert vi._files["a.md"]["tags"] == ["one"]
    assert vi._by_tag == {"one": {"a.md"}}
