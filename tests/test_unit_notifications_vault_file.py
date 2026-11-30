"""Notifications plugin — each machine can append to its own vault note.

Two daemons sharing one synced vault both appended every notification to
``00_Inbox/_eos-notifications.md``, so the sync tool kept a conflict copy each
time both wrote between syncs: eight in three days (2026-11-25 to 11-27), after
the scheduler on the second machine was already off. Pinned:

  - the default is unchanged (``00_Inbox/_eos-notifications.md``), and a
    ``None`` config value means the default;
  - ``[plugins.notifications] vault_file`` moves the note, and an empty string
    turns the vault copy off;
  - a value that is not a plain ``.md`` path inside the vault (absolute,
    ``..``, backslash traversal, a drive letter, UNC, ``.``, a directory, a
    Windows device name, a trailing dot, a link out of the vault) turns the
    vault copy OFF. It never falls back to the default, which is the note the
    other machine writes, and never raises out of ``send``.

Kernel-free: the plugin module is loaded from its file and config is stubbed.
"""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "notifications_plugin_vault_file", REPO / "plugins" / "notifications" / "plugin.py")
notif_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(notif_mod)
Plugin = notif_mod.NotificationsPlugin

_UNSET = object()


def _plugin(vault: Path, vault_file=_UNSET):
    cfg = {} if vault_file is _UNSET else {"vault_file": vault_file}
    p = object.__new__(Plugin)
    p.kernel = SimpleNamespace(config=SimpleNamespace(notes_path=vault))
    p.config = lambda key, default=None: cfg.get(key, default)
    p._warned_vault_file = False
    return p


def _files(root: Path):
    return sorted(str(f.relative_to(root)) for f in root.rglob("*") if f.is_file())


def _vault(tmp_path: Path) -> Path:
    v = tmp_path / "vault"
    (v / "00_Inbox").mkdir(parents=True)
    return v


def test_default_note_is_unchanged(tmp_path):
    v = _vault(tmp_path)
    _plugin(v)._append_to_vault("- one\n")
    assert (v / "00_Inbox/_eos-notifications.md").read_text(encoding="utf-8").endswith("- one\n")
    assert _files(tmp_path) == ["vault/00_Inbox/_eos-notifications.md"]


def test_none_means_the_default(tmp_path):
    v = _vault(tmp_path)
    _plugin(v, None)._append_to_vault("- one\n")
    assert _files(tmp_path) == ["vault/00_Inbox/_eos-notifications.md"]


def test_vault_file_moves_the_note(tmp_path):
    v = _vault(tmp_path)
    _plugin(v, " 00_Inbox/_eos-notifications-mac.md ")._append_to_vault("- two\n")
    assert _files(tmp_path) == ["vault/00_Inbox/_eos-notifications-mac.md"]
    assert (v / "00_Inbox/_eos-notifications-mac.md").read_text(encoding="utf-8").endswith("- two\n")


def test_a_windows_style_path_moves_the_note(tmp_path):
    v = _vault(tmp_path)
    _plugin(v, "00_Inbox\\_eos-notifications-mac.md")._append_to_vault("- two\n")
    assert _files(tmp_path) == ["vault/00_Inbox/_eos-notifications-mac.md"]


def test_a_non_markdown_target_is_refused(tmp_path):
    v = _vault(tmp_path)
    _plugin(v, "00_Inbox/notifications.txt")._append_to_vault("- two\n")
    assert _files(tmp_path) == []


def test_empty_vault_file_writes_nothing(tmp_path):
    v = _vault(tmp_path)
    _plugin(v, "")._append_to_vault("- three\n")
    assert _files(tmp_path) == []


@pytest.mark.parametrize("bad", [
    "../outside.md", "/etc/notes.md", "C:/notes.md", "C:notes.md", "00_Inbox/../../x.md",
    "..\\outside.md", "00_Inbox\\..\\..\\x.md", "\\\\srv\\share\\x.md",
    ".", "./", "00_Inbox", "00_Inbox/", "00_Inbox/nul.md", "00_Inbox/x.md.",
    "00_Inbox/C:foo.md",
])
def test_a_bad_path_turns_the_vault_copy_off(tmp_path, bad):
    v = _vault(tmp_path)
    p = _plugin(v, bad)
    p._append_to_vault("- four\n")  # must not raise
    p._append_to_vault("- five\n")
    assert _files(tmp_path) == [], "never the shared default, never outside the vault"


@pytest.mark.skipif(os.name == "nt", reason="symlink creation needs privileges on Windows")
def test_a_link_out_of_the_vault_turns_the_vault_copy_off(tmp_path):
    v = _vault(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (v / "linked").symlink_to(outside, target_is_directory=True)
    _plugin(v, "linked/notes.md")._append_to_vault("- six\n")
    assert list(outside.iterdir()) == []
    assert not (v / "00_Inbox/_eos-notifications.md").exists()


def test_send_survives_a_bad_path(tmp_path):
    import asyncio
    v = _vault(tmp_path)
    p = _plugin(v, ".")
    emitted = []

    async def emit(*a, **k):
        emitted.append(a)

    p.kernel.events = SimpleNamespace(emit=emit)
    p._telegram_available = False
    asyncio.run(p.send("hello"))
    assert emitted and emitted[0][0] == "notification:sent"
