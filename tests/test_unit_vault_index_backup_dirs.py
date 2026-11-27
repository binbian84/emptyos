"""Vault index leaves the vault's backup dirs out.

Root cause it pins (2026-11-09): `99_Attachments/temp-backup` held 4,299
pre-edit copies of live notes. Each copy keeps its original tags, so
the index returned 314 `kb` copies as KB notes (kb/notes.py and search/app.py
each filtered the folder out by hand), and reading them all slowed the boot
scan that :9000 waits on. The backup dirs are the keys of `[retention]` in the
vault-structure contract; the index now skips them on every path that adds an
entry: the boot scan, the 30 s rescan, and writes / vault:changed.
"""

from __future__ import annotations

import asyncio
import types

from emptyos.runtime import vault_index as vi_mod
from emptyos.runtime.vault_index import (
    STRUCTURE_CONTRACT_REL,
    VaultIndex,
    load_index_dirs,
)


def load_backup_dirs(vault):
    backup, _, error = load_index_dirs(vault)
    return backup, error

KB = "---\ntags:\n  - kb\n---\n## Body\n"


def _contract(vault, text):
    p = vault / STRUCTURE_CONTRACT_REL
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def _note(vault, rel, text=KB):
    p = vault / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


class _Syslog:
    def __init__(self):
        self.rows = []

    def info(self, source, message, **kw):
        self.rows.append(("info", source, message))

    def warn(self, source, message, **kw):
        self.rows.append(("warn", source, message))


def _started(vault):
    syslog = _Syslog()
    kernel = types.SimpleNamespace(
        config=types.SimpleNamespace(notes_path=vault),
        events=types.SimpleNamespace(on=lambda *a, **k: None),
        syslog=syslog,
    )
    idx = VaultIndex(kernel)

    async def go():
        await idx.start()
        idx._rescan_task.cancel()  # keep the index; stop() would clear it

    asyncio.run(go())
    return idx, syslog


def _kb_paths(idx):
    return sorted(e["path"] for e in idx.find(tags=["kb"]))


def _assert_absent(idx, rel):
    """Out of every index-backed read, not only the tag index."""
    assert rel not in idx._files
    assert idx.get_properties(rel) == {}
    assert rel not in [e["path"] for e in idx.find()]


# ── reading the contract ──────────────────────────────────────────────


def test_no_contract_means_no_backup_dirs(tmp_path):
    assert load_backup_dirs(tmp_path) == ((), None)


def test_contract_keys_are_normalised(tmp_path):
    _contract(
        tmp_path,
        '[retention]\n"99_Attachments/temp-backup" = 90\n'
        '"\\\\Scratch\\\\Old\\\\" = 30\n"" = 1\n"../outside" = 1\n',
    )
    dirs, error = load_backup_dirs(tmp_path)
    assert error is None
    assert dirs == ("99_Attachments/temp-backup", "Scratch/Old")


def test_malformed_contract_reports_and_excludes_nothing(tmp_path):
    _contract(tmp_path, "[retention\nnot toml")
    dirs, error = load_backup_dirs(tmp_path)
    assert dirs == ()
    assert error and "TOMLDecodeError" in error


def test_retention_not_a_table_is_an_error(tmp_path):
    _contract(tmp_path, 'retention = "99_Attachments/temp-backup"\n')
    assert load_backup_dirs(tmp_path) == ((), "[retention] is not a table")


# ── the boot scan ─────────────────────────────────────────────────────


def _vault(tmp_path):
    _contract(tmp_path, '[retention]\n"99_Attachments/temp-backup" = 90\n')
    _note(tmp_path, "30_Resources/kb/real.md")
    _note(tmp_path, "99_Attachments/temp-backup/real.md")
    _note(tmp_path, "99_Attachments/temp-backup/run-1/deep/real.md")
    # Same prefix, different folder: must still be indexed.
    _note(tmp_path, "99_Attachments/temp-backup-old/keep.md")
    _note(tmp_path, "99_Attachments/keep.md")
    return tmp_path


def test_boot_scan_leaves_backup_dirs_out(tmp_path):
    idx, syslog = _started(_vault(tmp_path))
    assert _kb_paths(idx) == [
        "30_Resources/kb/real.md",
        "99_Attachments/keep.md",
        "99_Attachments/temp-backup-old/keep.md",
    ]
    assert idx._skipped_backup == 2
    assert idx.file_count() == 3
    _assert_absent(idx, "99_Attachments/temp-backup/real.md")
    _assert_absent(idx, "99_Attachments/temp-backup/run-1/deep/real.md")
    [row] = [r for r in syslog.rows if r[1] == "vault_index"]
    assert row[0] == "info"
    assert row[2].endswith("; left out 2 in backup dirs (99_Attachments/temp-backup)")


def test_backup_dir_match_is_case_sensitive_like_the_scanner(tmp_path):
    # scripts/check_vault_structure.py matches [retention] keys case-sensitively;
    # one key must name the same dir for both readers of the contract.
    _contract(tmp_path, '[retention]\n"99_attachments/TEMP-BACKUP" = 90\n')
    _note(tmp_path, "99_Attachments/temp-backup/real.md")
    _note(tmp_path, "keep.md")
    idx, _ = _started(tmp_path)
    assert _kb_paths(idx) == ["99_Attachments/temp-backup/real.md", "keep.md"]


def test_contract_that_would_block_is_not_read(tmp_path, monkeypatch):
    _contract(tmp_path, '[retention]\n"99_Attachments/temp-backup" = 90\n')
    monkeypatch.setattr(vi_mod, "_read_may_block", lambda st: True)
    opened = []
    real_open = open

    def spy_open(*a, **k):
        opened.append(str(a[0]))
        return real_open(*a, **k)

    monkeypatch.setattr("builtins.open", spy_open)
    dirs, error = load_backup_dirs(tmp_path)
    assert dirs == ()
    assert "not available locally" in error
    assert not [p for p in opened if p.endswith("_vault-structure.toml")]


def test_without_contract_everything_is_indexed(tmp_path):
    _note(tmp_path, "99_Attachments/temp-backup/real.md")
    _note(tmp_path, "keep.md")
    idx, syslog = _started(tmp_path)
    assert _kb_paths(idx) == ["99_Attachments/temp-backup/real.md", "keep.md"]
    assert "left out" not in [r for r in syslog.rows if r[1] == "vault_index"][0][2]


def test_malformed_contract_warns_and_indexes_everything(tmp_path):
    _contract(tmp_path, "[retention\nnot toml")
    _note(tmp_path, "99_Attachments/temp-backup/real.md")
    idx, syslog = _started(tmp_path)
    assert _kb_paths(idx) == ["99_Attachments/temp-backup/real.md"]
    warns = [r for r in syslog.rows if r[0] == "warn" and r[1] == "vault_index"]
    assert len(warns) == 1 and STRUCTURE_CONTRACT_REL in warns[0][2]


# ── after boot: writes, vault:changed, rescan ─────────────────────────


def test_note_written_into_backup_dir_after_boot_stays_out(tmp_path):
    idx, _ = _started(_vault(tmp_path))
    _note(tmp_path, "99_Attachments/temp-backup/later.md")
    idx.index_file("99_Attachments/temp-backup/later.md")  # write / vault:changed path
    _note(tmp_path, "30_Resources/kb/later.md")
    idx.index_file("30_Resources/kb/later.md")
    assert "99_Attachments/temp-backup/later.md" not in _kb_paths(idx)
    _assert_absent(idx, "99_Attachments/temp-backup/later.md")
    assert "30_Resources/kb/later.md" in _kb_paths(idx)


def test_hidden_gallery_references_stay_out_after_direct_file_event(tmp_path):
    idx, _ = _started(_vault(tmp_path))
    rel = "30_Resources/EmptyOS/.gallery-references/reference.md"
    _note(tmp_path, rel)
    idx.index_file(rel)
    assert rel not in _kb_paths(idx)
    assert rel not in idx._walk_mtimes()


def test_rescan_walk_leaves_backup_dirs_out(tmp_path):
    idx, _ = _started(_vault(tmp_path))
    walk = idx._walk_mtimes()
    assert not [p for p in walk if p.startswith("99_Attachments/temp-backup/")]
    assert "99_Attachments/temp-backup-old/keep.md" in walk
    # Applying the walk changes nothing: the index already matches it.
    assert idx._apply_scan(walk) == 0
