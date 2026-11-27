"""Vault-index saved copy — a boot re-reads only the notes that changed.

Root cause it pins (2026-11-14): the boot scan opened and read every note on
every start, and :9000 does not bind until it finishes. For one unchanged vault
of ~31,400 notes that took 6-14 s with the files in the OS cache and 170-237 s
without (any boot after a reboot or memory pressure). The index is now saved
under the data dir with each note's size and mtime, and the next scan reads
only the notes whose size or mtime differ.

What must hold: the index a boot builds from the saved copy equals the one a
full read builds, for each change to the vault or the rules tested below. The
one change it cannot see is stated in vault_index.py: different content with
the same size and the same mtime, outside the racy window.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
import types

import pytest

from emptyos.runtime import vault_index as vi
from emptyos.runtime.vault_index import STRUCTURE_CONTRACT_REL, VaultIndex

A_OPEN = "---\ntags:\n  - job\nstatus: open\n---\n## Timeline\n- x\n"
A_DONE = "---\ntags:\n  - job\nstatus: done\n---\n## Timeline\n- x\n"  # same size


class _Syslog:
    def __init__(self):
        self.rows: list[tuple[str, str, str]] = []

    def info(self, source, message, **kw):
        self.rows.append(("info", source, message))

    def warn(self, source, message, **kw):
        self.rows.append(("warn", source, message))


def _boot(vault, data_dir=None):
    """Start an index as a fresh daemon would; returns (index, syslog)."""
    syslog = _Syslog()
    config = types.SimpleNamespace(notes_path=vault)
    if data_dir is not None:
        config.data_dir = data_dir
    kernel = types.SimpleNamespace(
        config=config,
        events=types.SimpleNamespace(on=lambda *a, **k: None),
        syslog=syslog,
    )
    idx = VaultIndex(kernel)

    async def go():
        await idx.start()
        idx._rescan_task.cancel()

    asyncio.run(go())
    return idx, syslog


def _note(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _age(path, seconds=3600.0):
    """Give a file an mtime well before any scan here. A note modified within
    the racy window of a scan is never taken from the saved copy, so a test
    about reuse needs notes older than that."""
    old = time.time() - seconds
    os.utime(path, (old, old))


def _restamp(path, stat_res, shift_ns=0):
    os.utime(path, ns=(stat_res.st_atime_ns, stat_res.st_mtime_ns + shift_ns))


def _saved_file(data):
    return data / "vault_index" / "index.json"


def _saved(data):
    return json.loads(_saved_file(data).read_text(encoding="utf-8"))


@pytest.fixture
def vault(tmp_path):
    v = tmp_path / "vault"
    _note(v / "a.md", A_OPEN)
    _note(v / "sub" / "b.md", "---\ntags: [kb, 中文]\nkind: concept\n---\nbody\n## One\n## Two\n")
    # Every value shape the parser has: bare empty, quoted empty, empty list,
    # a quoted string that looks like a list, and comma-string tags.
    _note(v / "plain.md", '---\ntags: x, y\nbare:\nquoted: ""\nnone: []\njson: "[1, 2]"\n---\n')
    for rel in ("a.md", "sub/b.md", "plain.md"):
        _age(v / rel)
    return v


@pytest.fixture
def data(tmp_path):
    return tmp_path / "data"


def _full_read(vault):
    """The index a boot with no saved copy builds: the reference answer."""
    idx, _ = _boot(vault)
    return idx._files, idx._by_tag


def test_second_boot_reads_nothing_and_builds_the_same_index(vault, data):
    first, _ = _boot(vault, data)
    assert (first._read_count, first._reused_count) == (3, 0)

    second, _ = _boot(vault, data)
    assert (second._read_count, second._reused_count) == (0, 3)
    files, by_tag = _full_read(vault)
    assert second._files == files
    assert second._by_tag == by_tag
    assert second._files["sub/b.md"]["tags"] == ["kb", "中文"]
    assert second._files["plain.md"]["tags"] == ["x", "y"]
    assert second._files["plain.md"]["properties"] == {
        "bare": "",
        "quoted": "",
        "none": [],
        "json": "[1, 2]",
    }


def test_an_unchanged_vault_leaves_the_saved_copy_alone(vault, data):
    _boot(vault, data)
    before = _saved_file(data).read_bytes()
    _age(_saved_file(data))
    stamp = _saved_file(data).stat().st_mtime_ns

    _boot(vault, data)
    assert _saved_file(data).stat().st_mtime_ns == stamp
    assert _saved_file(data).read_bytes() == before
    # No temp file left beside it either.
    assert [p.name for p in _saved_file(data).parent.iterdir()] == ["index.json"]


def test_a_changed_note_is_read_again(vault, data):
    _boot(vault, data)
    _note(vault / "a.md", "---\ntags:\n  - job\nstatus: offer\n---\n## Timeline\n- x\n- y\n")

    idx, _ = _boot(vault, data)
    assert (idx._read_count, idx._reused_count) == (1, 2)
    assert idx._files["a.md"]["properties"]["status"] == "offer"
    assert idx._files == _full_read(vault)[0]


def test_an_edit_that_keeps_the_mtime_is_read_again(vault, data):
    _boot(vault, data)
    before = (vault / "a.md").stat()
    _note(vault / "a.md", "---\ntags:\n  - job\nstatus: reopened\n---\n## Timeline\n- x\n")
    _restamp(vault / "a.md", before)
    assert (vault / "a.md").stat().st_mtime == before.st_mtime

    idx, _ = _boot(vault, data)
    assert idx._files["a.md"]["properties"]["status"] == "reopened"


@pytest.mark.parametrize("shift_ns", [1_000_000, 5_000_000_000, -86_400_000_000_000])
def test_a_same_size_edit_is_read_again_however_the_mtime_moved(vault, data, shift_ns):
    # A millisecond later, seconds later, or a day EARLIER (a restored copy).
    _boot(vault, data)
    before = (vault / "a.md").stat()
    _note(vault / "a.md", A_DONE)
    _restamp(vault / "a.md", before, shift_ns)
    assert (vault / "a.md").stat().st_size == before.st_size

    idx, _ = _boot(vault, data)
    assert idx._files["a.md"]["properties"]["status"] == "done"


def test_a_note_written_in_the_same_tick_as_the_scan_is_read_again(vault, data):
    # The racy case: a.md is modified right at the scan, then rewritten with
    # the same size inside the same mtime tick. Size and mtime both still
    # match the saved entry; only its closeness to the scan gives it away.
    _note(vault / "a.md", A_OPEN)
    stamp = (vault / "a.md").stat()
    first, _ = _boot(vault, data)
    assert first._files["a.md"]["properties"]["status"] == "open"
    _note(vault / "a.md", A_DONE)
    _restamp(vault / "a.md", stamp)
    assert (vault / "a.md").stat().st_size == stamp.st_size

    idx, _ = _boot(vault, data)
    assert idx._files["a.md"]["properties"]["status"] == "done"
    assert idx._reused_count == 2  # the two old notes are still taken as saved


def test_deleted_and_new_notes(vault, data):
    _boot(vault, data)
    (vault / "plain.md").unlink()
    _note(vault / "new.md", "---\ntags: [fresh]\n---\n")

    idx, _ = _boot(vault, data)
    assert "plain.md" not in idx._files
    assert idx._files["new.md"]["tags"] == ["fresh"]
    assert idx._by_tag["fresh"] == {"new.md"}
    assert idx._files == _full_read(vault)[0]


def test_a_boot_that_only_lost_a_note_still_updates_the_saved_copy(vault, data):
    _boot(vault, data)
    (vault / "plain.md").unlink()

    idx, _ = _boot(vault, data)
    assert idx._read_count == 0
    assert sorted(_saved(data)["entries"]) == ["a.md", "sub/b.md"]


def test_a_dir_put_on_or_taken_off_the_frontmatter_only_list_is_read_again(vault, data):
    first, _ = _boot(vault, data)
    assert first._files["sub/b.md"]["sections"] == ["One", "Two"]
    contract = vault / STRUCTURE_CONTRACT_REL
    contract.parent.mkdir(parents=True)
    contract.write_text('[index]\nfrontmatter_only = ["sub"]\n', encoding="utf-8")

    idx, _ = _boot(vault, data)
    assert idx._reused_count == 0
    assert idx._files["sub/b.md"]["sections"] == []

    # Off the list again, with another dir on it: the list still has one
    # entry, so only its contents say that sub/ changed.
    contract.write_text('[index]\nfrontmatter_only = ["elsewhere"]\n', encoding="utf-8")
    idx, _ = _boot(vault, data)
    assert idx._files["sub/b.md"]["sections"] == ["One", "Two"]


def test_a_dir_newly_declared_backup_drops_its_saved_notes(vault, data):
    _boot(vault, data)
    (vault / STRUCTURE_CONTRACT_REL).parent.mkdir(parents=True)
    (vault / STRUCTURE_CONTRACT_REL).write_text("[retention]\nsub = 90\n", encoding="utf-8")

    idx, _ = _boot(vault, data)
    assert "sub/b.md" not in idx._files
    assert "kb" not in idx._by_tag


def test_a_copy_saved_by_other_code_is_ignored(vault, data, monkeypatch):
    _boot(vault, data)
    monkeypatch.setattr(vi, "_code_fingerprint", lambda: "another-build")

    idx, _ = _boot(vault, data)
    assert (idx._read_count, idx._reused_count) == (3, 0)


def test_a_copy_saved_for_another_vault_is_ignored(vault, data, tmp_path):
    _boot(vault, data)
    # Another vault, at another path, whose a.md has the same relative path,
    # size and mtime: the vault path in the key tells the two apart.
    other = tmp_path / "other"
    _note(other / "a.md", A_DONE)
    _restamp(other / "a.md", (vault / "a.md").stat())
    assert (other / "a.md").stat().st_size == (vault / "a.md").stat().st_size

    idx, _ = _boot(other, data)
    assert idx._reused_count == 0
    assert idx._files["a.md"]["properties"]["status"] == "done"


@pytest.mark.parametrize(
    "damage",
    [
        lambda p: p.write_text("{not json", encoding="utf-8"),
        lambda p: p.write_text("[]", encoding="utf-8"),
        lambda p: p.write_bytes(p.read_bytes()[: len(p.read_bytes()) // 2]),
        lambda p: p.write_text(
            json.dumps({**json.loads(p.read_text("utf-8")), "entries": ["a.md"]}), "utf-8"
        ),
        lambda p: p.write_text(
            json.dumps({**json.loads(p.read_text("utf-8")), "scan_started": "soon"}), "utf-8"
        ),
    ],
)
def test_a_damaged_copy_means_a_full_read_not_a_failed_boot(vault, data, damage):
    _boot(vault, data)
    damage(_saved_file(data))

    idx, _ = _boot(vault, data)
    assert (idx._read_count, idx._reused_count) == (3, 0)
    assert idx._files == _full_read(vault)[0]


def _set(key, value):
    return lambda entry: entry.__setitem__(key, value)


@pytest.mark.parametrize(
    "spoil",
    [
        _set("tags", "job"),
        _set("tags", [["job"]]),  # unhashable as a tag: this one failed the boot
        _set("tags", [{}]),
        _set("sections", [1]),
        _set("properties", {"status": 1}),
        _set("properties", {"status": [1]}),
        _set("properties", ["status"]),
        _set("path", "elsewhere.md"),
        _set("name", None),
        _set("ext", None),
        _set("size", True),
        _set("size", "1"),
        _set("modified", "1"),
        lambda entry: entry.pop("modified"),
        lambda entry: entry.pop("size"),
        lambda entry: entry.pop("properties"),
        lambda entry: entry.pop("folder"),
    ],
)
def test_a_malformed_entry_is_read_from_disk(vault, data, spoil):
    _boot(vault, data)
    saved = _saved(data)
    spoil(saved["entries"]["a.md"])  # the note itself is unchanged
    _saved_file(data).write_text(json.dumps(saved), encoding="utf-8")

    idx, _ = _boot(vault, data)
    assert (idx._read_count, idx._reused_count) == (1, 2)
    assert idx._files == _full_read(vault)[0]


def test_an_edit_to_a_live_entry_does_not_reach_the_next_boot(vault, data):
    first, _ = _boot(vault, data)
    # find() hands out live entries; an app editing one must not change what
    # the next boot believes is on disk.
    first._files["a.md"]["properties"]["status"] = "edited in memory"
    first._index_one("sub/b.md", vault / "sub" / "b.md")
    first.stop()

    idx, _ = _boot(vault, data)
    assert idx._files["a.md"]["properties"]["status"] == "open"


def test_a_data_dir_that_cannot_be_written_warns_and_still_boots(vault, tmp_path):
    blocked = tmp_path / "data"
    blocked.write_text("a file where the data dir should be", encoding="utf-8")

    idx, syslog = _boot(vault, blocked)
    assert len(idx._files) == 3
    warnings = [m for level, _, m in syslog.rows if level == "warn"]
    assert len(warnings) == 1 and "could not save the index" in warnings[0]


def test_no_data_dir_means_no_saved_copy(vault, tmp_path):
    idx, syslog = _boot(vault)
    assert idx._saved_path is None
    assert not list(tmp_path.rglob("index.json"))
    assert "saved index" not in syslog.rows[0][2]


def test_the_boot_line_says_how_many_notes_were_read(vault, data):
    _boot(vault, data)
    _note(vault / "a.md", "changed\n")
    _, syslog = _boot(vault, data)

    (message,) = [m for level, _, m in syslog.rows if level == "info"]
    assert message.endswith("; read 1 from disk, took 2 unchanged from the saved index")
