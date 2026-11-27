"""Vault-index boot scan — its duration reaches syslog.

Root cause it pins (2026-11-09): :9000 took ~4.5 min to bind after a restart
and nothing recorded why. The daemon awaits `VaultIndex.start()` (a full read of
every vault note; 35,609 notes / 1.1 GB that day) before plugins and apps load
and before the port binds. The scan time went only to a `logging` logger that
has no handler, so the one number that explained the gap was never written
anywhere. It now goes to syslog too.
"""

from __future__ import annotations

import asyncio
import re
import types

from emptyos.runtime.vault_index import VaultIndex


class _Syslog:
    def __init__(self):
        self.rows: list[tuple[str, str, str]] = []

    def info(self, source, message, **kw):
        self.rows.append(("info", source, message))

    def warn(self, source, message, **kw):
        self.rows.append(("warn", source, message))


def _kernel(vault, syslog):
    return types.SimpleNamespace(
        config=types.SimpleNamespace(notes_path=vault),
        events=types.SimpleNamespace(on=lambda *a, **k: None),
        syslog=syslog,
    )


def test_start_logs_scan_count_and_time_to_syslog(tmp_path):
    (tmp_path / "a.md").write_text("## S\n", encoding="utf-8")
    (tmp_path / "b.md").write_text("x\n", encoding="utf-8")
    (tmp_path / ".hidden").mkdir()
    (tmp_path / ".hidden" / "c.md").write_text("x\n", encoding="utf-8")  # not indexed
    syslog = _Syslog()
    idx = VaultIndex(_kernel(tmp_path, syslog))

    async def go():
        await idx.start()
        idx.stop()

    asyncio.run(go())

    rows = [r for r in syslog.rows if r[1] == "vault_index"]
    assert len(rows) == 1, syslog.rows
    level, _, message = rows[0]
    assert level == "info"
    m = re.fullmatch(r"indexed (\d+) files in (\d+)ms \(boot waits for this scan\)", message)
    assert m, message
    assert int(m.group(1)) == 2
    # A real duration, not a timestamp or a stray constant.
    assert 0 <= int(m.group(2)) < 60_000
