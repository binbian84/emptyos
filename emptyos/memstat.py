"""System memory pressure as Windows measures it: the commit charge.

Stdlib-only and import-free at module level, so both the daemon watchdog
(which must keep running when the daemon's environment is what broke) and
the daemon's own plugins can use it.

Two consumers:

- ``scripts/daemon_watchdog.py`` declines to respawn a daemon while commit is
  near its limit. On 2026-08-15 it respawned a 1.1 GB daemon while commit was
  already 11 GB past physical RAM and climbing ~5 GB/min, and that was the
  last thing written to disk before the machine died.
- ``plugins/comfyui`` retries a render whose weight load failed only while
  commit is actually high, because the same error string also comes from a
  damaged model file (2026-11-17).

ctypes rather than psutil: psutil reports *physical* memory, while the number
that runs out on this box is the **commit charge**, which only MEMORYSTATUSEX
exposes as a limit/used pair.
"""

from __future__ import annotations

import sys


def memory_pressure() -> dict:
    """System-wide commit + physical headroom, or ``{}`` where unavailable.

    One syscall; cheap enough to call per poll. ``{}`` off Windows and on any
    failure, so a caller must treat "unknown" as its own case.
    """
    if sys.platform != "win32":
        return {}
    try:
        import ctypes

        class _MemStatus(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        st = _MemStatus()
        st.dwLength = ctypes.sizeof(_MemStatus)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
            return {}
        mb = 1024 * 1024
        # ullTotalPageFile is the *commit limit*, ullAvailPageFile the free
        # commit — not the pagefile size, despite the names.
        used = st.ullTotalPageFile - st.ullAvailPageFile
        return {
            "commit_pct": round(100.0 * used / st.ullTotalPageFile, 1),
            "commit_used_mb": used // mb,
            "commit_limit_mb": st.ullTotalPageFile // mb,
            "avail_phys_mb": st.ullAvailPhys // mb,
            "mem_load_pct": st.dwMemoryLoad,
        }
    except Exception:
        return {}
