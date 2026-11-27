"""Free the daemon's port for restart.bat, using the watchdog's port checks.

restart.bat used to decide "is :9000 still held, and by whom?" by grepping
`netstat -ano`, which on this machine stopped being a reliable witness
(2026-10-11): the bat saw a free port, skipped its relaunch-as-admin step,
ran `taskkill /PID 0`, and started a daemon that died on bind while the old
one kept serving. The checks live in `daemon_watchdog.py` (`port_held`,
`holder_pids`, `wait_for_port_free`) so the bat and the watchdog cannot drift
apart again.

The kill here is one process, never a tree: restart.bat may itself be a child
of the daemon (Settings' restart button spawns it), and `taskkill /T` on the
daemon would take the bat down with it. The bat's own blanket python.exe kill
already covers the daemon's children.

Exit 0 when the port is free, 1 when it is still held. A crash also exits
non-zero, which the bat reads as held: the safe direction (one extra UAC
prompt), never a second daemon started on top of a live one.

    python scripts/free_daemon_port.py --port 9000 --timeout 20
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from daemon_watchdog import holder_pids, run_cmd, wait_for_port_free  # noqa: E402


def kill_one(pid: int) -> str:
    return run_cmd(["taskkill", "/F", "/PID", str(pid)], timeout=20)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=9000)
    ap.add_argument("--timeout", type=float, default=20.0,
                    help="seconds to keep killing the holder and re-checking")
    args = ap.parse_args(argv)

    if wait_for_port_free(args.port, args.timeout, kill=kill_one):
        return 0
    who = ", ".join(map(str, holder_pids(args.port))) or "a process restart.bat will not kill"
    print(f"  :{args.port} still held after {args.timeout:.0f}s by {who}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
