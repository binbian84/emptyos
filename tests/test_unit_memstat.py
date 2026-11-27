"""``emptyos.memstat.memory_pressure`` reads the real commit charge on Windows.

Both consumers treat ``{}`` as "unknown": the daemon watchdog then allows a
respawn, the ComfyUI load retry then declines. So a reader that silently
returned ``{}`` on Windows would switch both guards off with every caller's
tests still green; this is the one test that calls the ctypes path unmocked.
"""

from __future__ import annotations

import sys

import pytest

from emptyos import memstat


@pytest.mark.skipif(sys.platform != "win32", reason="commit charge is read via the Win32 API")
def test_windows_reading_is_complete_and_consistent():
    m = memstat.memory_pressure()
    assert set(m) == {"commit_pct", "commit_used_mb", "commit_limit_mb", "avail_phys_mb", "mem_load_pct"}
    assert 0 < m["commit_pct"] <= 100
    assert 0 < m["commit_used_mb"] <= m["commit_limit_mb"]
    # commit_pct is derived from the same two numbers, not read separately
    assert m["commit_pct"] == pytest.approx(100.0 * m["commit_used_mb"] / m["commit_limit_mb"], abs=0.2)


@pytest.mark.skipif(sys.platform != "win32", reason="commit charge is read via the Win32 API")
def test_used_commit_agrees_with_an_independent_api():
    # GetPerformanceInfo reports the commit charge through a different call;
    # physical memory in use would differ from it by tens of GB on any box
    # with a pagefile in use, so this pins *which* quantity is reported.
    import ctypes
    from ctypes import wintypes

    class _PerfInfo(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("CommitTotal", ctypes.c_size_t),
            ("CommitLimit", ctypes.c_size_t),
            ("CommitPeak", ctypes.c_size_t),
            ("PhysicalTotal", ctypes.c_size_t),
            ("PhysicalAvailable", ctypes.c_size_t),
            ("SystemCache", ctypes.c_size_t),
            ("KernelTotal", ctypes.c_size_t),
            ("KernelPaged", ctypes.c_size_t),
            ("KernelNonpaged", ctypes.c_size_t),
            ("PageSize", ctypes.c_size_t),
            ("HandleCount", wintypes.DWORD),
            ("ProcessCount", wintypes.DWORD),
            ("ThreadCount", wintypes.DWORD),
        ]

    info = _PerfInfo()
    info.cb = ctypes.sizeof(_PerfInfo)
    assert ctypes.windll.psapi.GetPerformanceInfo(ctypes.byref(info), info.cb)
    mb = 1024 * 1024
    commit_mb = info.CommitTotal * info.PageSize // mb
    limit_mb = info.CommitLimit * info.PageSize // mb

    m = memstat.memory_pressure()
    assert abs(m["commit_limit_mb"] - limit_mb) <= 64
    # the two calls are not simultaneous; commit moves by tens of MB a second
    assert abs(m["commit_used_mb"] - commit_mb) <= 1024


def test_other_platforms_answer_unknown(monkeypatch):
    monkeypatch.setattr(memstat.sys, "platform", "linux")
    assert memstat.memory_pressure() == {}


def test_the_module_imports_nothing_from_the_sdk():
    # The watchdog must run when the daemon's environment is what broke.
    import ast
    from pathlib import Path

    tree = ast.parse(Path(memstat.__file__).read_text(encoding="utf-8"))
    names = [a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names]
    names += [n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
    assert not [x for x in names if x.startswith("emptyos")], names
