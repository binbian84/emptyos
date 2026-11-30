"""Start the :9000 daemon detached from the terminal, then follow its output.

restart.bat used to run `python -m emptyos start` in the foreground of its
terminal tab, so the daemon was a child of that terminal and died with it. On
2026-11-28 that happened twice (22:49 and 00:01): WezTerm panicked in its own
window code (`window.rs:1538`, a re-entrant borrow while placing an input-method
candidate window), the whole GUI went down, and the daemon went with it without
writing a line, since a killed process gets no chance to log.

Being in a terminal reaches a process two ways on Windows, and each needs its
own flag:

- the console: closing it sends CTRL_CLOSE_EVENT to every process attached.
  DETACHED_PROCESS gives the daemon no console at all, and
  CREATE_NEW_PROCESS_GROUP keeps the tab's Ctrl+C away from it.
- the job object: wezterm-gui and everything under it sit in one Windows job
  (measured with IsProcessInJob, 2026-11-29), and a job set to kill on close
  takes every member with it, detached or not. CREATE_BREAKAWAY_FROM_JOB puts
  the daemon outside it. A job that does not allow breakaway refuses that flag
  (CreateProcess fails with access denied), so the start is retried without it
  and the report says the daemon is still inside the terminal's job.

The daemon's output goes to data/daemon-console.log (the previous run's file is
kept as daemon-console.prev.log), and this script prints that file as it grows,
so the restart tab still shows the boot. Ctrl+C here stops following only: the
daemon keeps running, and stop.bat or restart.bat stops it.

It is still an ordinary python.exe, so restart.bat's kill reaches it, and it
records its own PID in data/daemon.pid.json as before. The daemon installs the
console guard in emptyos/headless.py first thing on `eos start`, which is what
makes a console-less daemon safe (see start_daemon_detached in
scripts/daemon_watchdog.py for the storm history behind that).

Stdlib only: restart.bat ships in release builds that do not carry the
watchdog, so this file cannot import it.

Usage:
    python scripts/start_daemon_detached.py
"""

from __future__ import annotations

import codecs
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = REPO_ROOT / "data"
LOG_NAME = "daemon-console.log"
PREV_LOG_NAME = "daemon-console.prev.log"

DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_BREAKAWAY_FROM_JOB = 0x01000000
ERROR_ACCESS_DENIED = 5


def child_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """The daemon's environment: the tab's own, plus two settings a file needs.

    With output going to a file instead of a console, Python buffers it in
    blocks (so the tab would show the boot in lumps, or not at all before a
    crash) and encodes it in the locale's code page, where printing a Chinese
    note title raises UnicodeEncodeError. A console avoided both."""
    env = dict(os.environ if base is None else base)
    env["PYTHONUNBUFFERED"] = "1"
    env.setdefault("PYTHONIOENCODING", "utf-8")
    return env


def rotate_log(data_dir: Path) -> tuple[Path, int]:
    """Keep one previous run's output and start this run's file empty.

    Returns the log and the offset this run's output starts at. A file still
    open in a process that survived restart.bat's kill cannot be moved on
    Windows; the run then appends to it rather than not starting the daemon."""
    data_dir.mkdir(parents=True, exist_ok=True)
    log = data_dir / LOG_NAME
    if log.exists():
        try:
            os.replace(log, data_dir / PREV_LOG_NAME)
        except OSError:
            return log, log.stat().st_size
    return log, 0


def _windows_flags(breakaway: bool) -> int:
    flags = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    return flags | CREATE_BREAKAWAY_FROM_JOB if breakaway else flags


def spawn(cmd: list[str], log: Path, *, popen=subprocess.Popen,
          platform: str = sys.platform) -> tuple[subprocess.Popen, bool]:
    """Start `cmd` detached with output appended to `log`.

    Returns the process and whether it was started with breakaway from the
    caller's job (always False off Windows, where there is no job to leave)."""
    logf = log.open("ab")
    logf.write(f"===== start {datetime.now().isoformat()} : {' '.join(cmd)} =====\n"
               .encode("utf-8"))
    logf.flush()
    kwargs = dict(cwd=str(REPO_ROOT), stdin=subprocess.DEVNULL, stdout=logf,
                  stderr=subprocess.STDOUT, env=child_env())
    try:
        if platform != "win32":
            return popen(list(cmd), start_new_session=True, **kwargs), False
        try:
            return popen(list(cmd), creationflags=_windows_flags(True), **kwargs), True
        except OSError as e:
            if getattr(e, "winerror", None) != ERROR_ACCESS_DENIED:
                raise
            return popen(list(cmd), creationflags=_windows_flags(False), **kwargs), False
    finally:
        logf.close()  # the child holds its own handle


def in_job(pid: int) -> bool | None:
    """Whether `pid` is inside a Windows job object; None if it cannot be asked."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenProcess.restype = wintypes.HANDLE
        h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return None
        try:
            result = wintypes.BOOL()
            if not k.IsProcessInJob(h, None, ctypes.byref(result)):
                return None
            return bool(result.value)
        finally:
            k.CloseHandle(h)
    except Exception:
        return None


def describe(pid: int, broke_away: bool, job: bool | None) -> str:
    """One line on how well the daemon is cut off from this terminal."""
    if job is False:
        where = "outside the terminal's job: it survives the terminal closing or crashing"
    elif job is True and broke_away:
        where = "detached and broken away, but Windows still lists it in a job"
    elif job is True:
        where = ("detached from the console but STILL in the terminal's job, which refused "
                 "breakaway: a terminal crash can still take it down")
    else:
        where = "detached (whether it left the terminal's job could not be checked)"
    return f"daemon pid {pid}, {where}"


def follow(log: Path, proc: subprocess.Popen, *, start: int = 0, out=None,
           poll_s: float = 0.5, sleep=time.sleep) -> int | None:
    """Print `log` from `start` as it grows until the daemon exits, then
    return its exit code."""
    out = out or sys.stdout
    pos = start
    # Incremental: a read can end inside a multi-byte character.
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    while True:
        exited = proc.poll()
        try:
            with log.open("rb") as f:
                f.seek(pos)
                chunk = f.read()
        except OSError:
            chunk = b""
        if chunk:
            pos += len(chunk)
            out.write(decoder.decode(chunk))
            out.flush()
        if exited is not None:
            out.write(decoder.decode(b"", final=True))
            return exited
        sleep(poll_s)


def main() -> int:
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass

    log, start = rotate_log(DATA_DIR)
    proc, broke_away = spawn([sys.executable, "-m", "emptyos", "start"], log)
    print(f"  {describe(proc.pid, broke_away, in_job(proc.pid))}")
    print(f"  output: {log}")
    print("  Following the daemon's output. Ctrl+C stops following; the daemon keeps running.\n",
          flush=True)
    try:
        code = follow(log, proc, start=start)
    except KeyboardInterrupt:
        print(f"\n  Stopped following. The daemon (pid {proc.pid}) is still running;"
              " stop.bat or restart.bat stops it.")
        return 0
    print(f"\n  The daemon exited with code {code}. Its output is in {log}.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
