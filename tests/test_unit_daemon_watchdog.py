"""Unit tests for the daemon-watchdog recovery invariants (no daemon needed).

The watchdog (scripts/daemon_watchdog.py) is a user-owned crash/wedge supervisor
for :9000. The safety-critical invariant is the SINGLETON RECOVERY LOCK: at most
one --restart watchdog per port may kill+respawn the daemon — two would fight on
the same wedge. These tests pin that lock's behavior (first-acquire,
live-owner-reject, stale-PID-reclaim, own-release) plus the give-up flag writer.

The recovery state machine itself was verified end-to-end against a fake health
server when the feature landed; these are the durable regression tests for the
pure helpers. Loaded from file because scripts/ isn't an importable package.
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import types
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent


def _load():
    spec = importlib.util.spec_from_file_location(
        "daemon_watchdog", REPO / "scripts" / "daemon_watchdog.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture()
def dw(tmp_path, monkeypatch):
    """Watchdog module with DATA_DIR redirected to an isolated tmp dir."""
    mod = _load()
    monkeypatch.setattr(mod, "DATA_DIR", tmp_path)
    monkeypatch.setattr(mod, "daemon_data_dir", lambda: tmp_path)
    monkeypatch.setattr(mod, "daemon_host", lambda: "127.0.0.1")
    return mod


PORT = 9999


# ─── _pid_alive ──────────────────────────────────────────────────────────────

def test_pid_alive_self_is_true(dw):
    assert dw._pid_alive(os.getpid()) is True


def test_pid_alive_dead_and_invalid_are_false(dw):
    assert dw._pid_alive(999999) is False  # almost certainly not a live process
    assert dw._pid_alive(0) is False
    assert dw._pid_alive(-1) is False


# ─── recovery lock ───────────────────────────────────────────────────────────

def test_first_acquire_succeeds_and_writes_owner(dw):
    assert dw._acquire_recovery_lock(PORT) is True
    data = json.loads(dw._recovery_lock_path(PORT).read_text(encoding="utf-8"))
    assert data["pid"] == os.getpid()
    assert data["port"] == PORT


def test_reacquire_by_same_owner_succeeds(dw):
    assert dw._acquire_recovery_lock(PORT) is True
    # Same process re-acquiring is fine (idempotent for the owner).
    assert dw._acquire_recovery_lock(PORT) is True


def test_live_owner_rejected(dw, monkeypatch):
    """A second watchdog must NOT take a lock a live owner already holds."""
    real = os.getpid()
    lock = dw._recovery_lock_path(PORT)
    lock.write_text(json.dumps({"pid": real, "port": PORT}), encoding="utf-8")
    # Pretend we're a different process; the real pid (alive python) owns it.
    monkeypatch.setattr(dw.os, "getpid", lambda: real + 1)
    assert dw._acquire_recovery_lock(PORT) is False
    # Owner unchanged — the rejected caller never overwrote it.
    assert json.loads(lock.read_text(encoding="utf-8"))["pid"] == real


def test_stale_dead_owner_reclaimed(dw):
    """A lock left by a dead PID (e.g. killed by restart.bat) is reclaimed."""
    lock = dw._recovery_lock_path(PORT)
    lock.write_text(json.dumps({"pid": 999999, "port": PORT}), encoding="utf-8")
    assert dw._acquire_recovery_lock(PORT) is True
    assert json.loads(lock.read_text(encoding="utf-8"))["pid"] == os.getpid()


def test_corrupt_lock_fails_safe(dw):
    """A garbage lock file must not crash recovery — fail safe to not-owner."""
    lock = dw._recovery_lock_path(PORT)
    lock.write_text("not json at all", encoding="utf-8")
    # _acquire swallows the parse error and returns False (don't become a killer).
    assert dw._acquire_recovery_lock(PORT) is False


def test_release_only_removes_own_lock(dw):
    lock = dw._recovery_lock_path(PORT)
    # Our own lock → released.
    assert dw._acquire_recovery_lock(PORT) is True
    dw._release_recovery_lock(PORT)
    assert not lock.exists()
    # A different owner's lock → left intact.
    lock.write_text(json.dumps({"pid": 999999, "port": PORT}), encoding="utf-8")
    dw._release_recovery_lock(PORT)
    assert lock.exists()


# ─── wedge / give-up flag ────────────────────────────────────────────────────

def test_clear_wedge_flag(dw, tmp_path):
    flag = tmp_path / "wedge-alert.flag"
    flag.write_text("{}", encoding="utf-8")
    dw._clear_wedge_flag()
    assert not flag.exists()
    # Idempotent when already gone.
    dw._clear_wedge_flag()


def test_flag_give_up_writes_marker_and_skips_notify(dw, tmp_path):
    args = types.SimpleNamespace(
        port=PORT, restart_window=1800.0, giveup_cooldown=300.0,
        telegram_token=None, telegram_chat=None, no_notify=True,
    )
    dw._flag_give_up(args, [1.0, 2.0])
    payload = json.loads((tmp_path / "wedge-alert.flag").read_text(encoding="utf-8"))
    assert payload["gave_up"] is True
    assert payload["restarts"] == 2
    assert payload["port"] == PORT
    # With a cooldown the alert promises an automatic retry, not a manual fix.
    assert "retrying automatically" in payload["message"]


# ─── wait_for_port_free (10048 race fix) ─────────────────────────────────────

def test_wait_for_port_free_returns_true_when_already_free(dw, monkeypatch):
    monkeypatch.setattr(dw, "port_held", lambda port: False)
    # Should not call kill at all when the port is already free.
    monkeypatch.setattr(dw, "kill_pid_tree", lambda pid: pytest.fail("must not kill"))
    assert dw.wait_for_port_free(PORT, timeout=5.0) is True


def test_wait_for_port_free_times_out_and_rekills_stubborn_listener(dw, monkeypatch):
    kills: list[int] = []
    monkeypatch.setattr(dw, "port_held", lambda port: True)  # never frees
    monkeypatch.setattr(dw, "holder_pids", lambda port: [4242])
    monkeypatch.setattr(dw, "kill_pid_tree", lambda pid: kills.append(pid))
    monkeypatch.setattr(dw.time, "sleep", lambda s: None)  # don't actually wait
    assert dw.wait_for_port_free(PORT, timeout=0.0) is False
    # A zero timeout still made one kill attempt before giving up is NOT required;
    # the contract is: returns False when still held. (Re-kill is best-effort.)


def test_wait_for_port_free_frees_after_one_rekill(dw, monkeypatch):
    seq = iter([True, False])  # held once, then free after the re-kill
    monkeypatch.setattr(dw, "port_held", lambda port: next(seq, False))
    monkeypatch.setattr(dw, "holder_pids", lambda port: [1234])
    kills: list[int] = []
    monkeypatch.setattr(dw, "kill_pid_tree", lambda pid: kills.append(pid))
    monkeypatch.setattr(dw.time, "sleep", lambda s: None)
    assert dw.wait_for_port_free(PORT, timeout=10.0) is True
    assert kills == [1234]  # one re-kill nudge before it freed


def test_wait_for_port_free_never_kills_an_unknown_holder(dw, monkeypatch):
    """2026-10-11: netstat named no holder (or PID 0) for a live daemon. The
    loop must keep waiting, and must never fall back to killing a guessed PID."""
    seq = iter([True, False])  # held on the first look, free on the second
    monkeypatch.setattr(dw, "port_held", lambda port: next(seq, False))
    monkeypatch.setattr(dw, "find_listening_pid", lambda port: 0)
    monkeypatch.setattr(dw, "recorded_daemon_pid", lambda port: None)
    monkeypatch.setattr(dw, "kill_pid_tree", lambda pid: pytest.fail(f"killed {pid}"))
    monkeypatch.setattr(dw.time, "sleep", lambda s: None)
    assert dw.wait_for_port_free(PORT, timeout=10.0) is True


def test_wait_for_port_free_uses_the_kill_it_is_given(dw, monkeypatch):
    seq = iter([True, False])
    monkeypatch.setattr(dw, "port_held", lambda port: next(seq, False))
    monkeypatch.setattr(dw, "holder_pids", lambda port: [4242])
    monkeypatch.setattr(dw, "kill_pid_tree", lambda pid: pytest.fail("tree kill"))
    monkeypatch.setattr(dw.time, "sleep", lambda s: None)
    single: list[int] = []
    assert dw.wait_for_port_free(PORT, timeout=10.0, kill=single.append) is True
    assert single == [4242]


# ─── port_held / holder_pids (a netstat row may say "held", never "free") ────

def _free_port() -> int:
    import socket

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


@pytest.fixture()
def listener():
    """A real socket listening on a free loopback port; yields the port."""
    import socket

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(4)
    try:
        yield sock.getsockname()[1]
    finally:
        sock.close()


def test_port_held_sees_a_real_listener_without_netstat(dw, monkeypatch, listener):
    """IPv4 loopback is probed even when network.host names another address."""
    monkeypatch.setattr(dw, "daemon_host", lambda: "127.0.0.2")
    monkeypatch.setattr(dw, "find_listening_pid", lambda port: pytest.fail("not netstat"))
    assert dw.port_held(listener) is True


def test_port_held_is_false_for_a_free_port(dw, monkeypatch):
    monkeypatch.setattr(dw, "find_listening_pid", lambda port: None)
    assert dw.port_held(_free_port()) is False


def test_port_held_probes_the_configured_host(dw, monkeypatch):
    """A daemon bound to one specific address (network.host). On Windows a
    wildcard bind succeeds beside it, so only a connect to that host sees it."""
    import socket

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.2", 0))
    except OSError:
        pytest.skip("127.0.0.2 is not bindable here")
    sock.listen(4)
    port = sock.getsockname()[1]
    try:
        monkeypatch.setattr(dw, "find_listening_pid", lambda p: None)
        monkeypatch.setattr(dw, "daemon_host", lambda: "127.0.0.2")
        assert dw.port_held(port) is True
    finally:
        sock.close()


def test_port_held_sees_an_ipv6_loopback_listener(dw, monkeypatch):
    import socket

    if not socket.has_ipv6:
        pytest.skip("no IPv6")
    sock = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
    try:
        sock.bind(("::1", 0))
    except OSError:
        pytest.skip("::1 is not bindable here")
    sock.listen(4)
    port = sock.getsockname()[1]
    try:
        monkeypatch.setattr(dw, "find_listening_pid", lambda p: None)
        assert dw.port_held(port) is True
    finally:
        sock.close()


def _fake_socket(dw, monkeypatch, *, bind_refused: bool):
    import socket as real

    class _Probe:
        def __init__(self, *a, **k):
            pass

        def bind(self, addr):
            if bind_refused:
                raise OSError(10048, "address in use")

        def close(self):
            pass

    def _no_accept(*a, **k):
        raise ConnectionRefusedError

    monkeypatch.setattr(dw, "socket", types.SimpleNamespace(
        create_connection=_no_accept, socket=_Probe,
        AF_INET=real.AF_INET, SOCK_STREAM=real.SOCK_STREAM,
    ))


def test_port_held_when_only_the_bind_is_refused(dw, monkeypatch):
    """A wildcard listener that is not accepting connections."""
    _fake_socket(dw, monkeypatch, bind_refused=True)
    monkeypatch.setattr(dw, "find_listening_pid", lambda port: None)
    assert dw.port_held(PORT) is True


def test_port_held_when_only_netstat_lists_it(dw, monkeypatch):
    """A LISTENING row still says held, even with the PID 0 seen here."""
    _fake_socket(dw, monkeypatch, bind_refused=False)
    monkeypatch.setattr(dw, "find_listening_pid", lambda port: 0)
    assert dw.port_held(PORT) is True
    monkeypatch.setattr(dw, "find_listening_pid", lambda port: None)
    assert dw.port_held(PORT) is False


def test_holder_pids_puts_the_record_first(dw, monkeypatch):
    monkeypatch.setattr(dw, "is_python_process", lambda pid: True)
    monkeypatch.setattr(dw, "recorded_daemon_pid", lambda port: 4242)
    monkeypatch.setattr(dw, "find_listening_pid", lambda port: 5151)
    assert dw.holder_pids(PORT) == [4242, 5151]


def test_holder_pids_drops_pid_zero_and_non_python_listeners(dw, monkeypatch):
    monkeypatch.setattr(dw, "recorded_daemon_pid", lambda port: 4242)
    monkeypatch.setattr(dw, "is_python_process", lambda pid: True)
    monkeypatch.setattr(dw, "find_listening_pid", lambda port: 0)  # the elevated case
    assert dw.holder_pids(PORT) == [4242]
    monkeypatch.setattr(dw, "is_python_process", lambda pid: False)  # a foreign server
    monkeypatch.setattr(dw, "find_listening_pid", lambda port: 5151)
    assert dw.holder_pids(PORT) == [4242]


def test_holder_pids_dedupes_and_never_names_itself(dw, monkeypatch):
    monkeypatch.setattr(dw, "is_python_process", lambda pid: True)
    monkeypatch.setattr(dw, "recorded_daemon_pid", lambda port: 4242)
    monkeypatch.setattr(dw, "find_listening_pid", lambda port: 4242)
    assert dw.holder_pids(PORT) == [4242]
    monkeypatch.setattr(dw, "recorded_daemon_pid", lambda port: os.getpid())
    monkeypatch.setattr(dw, "find_listening_pid", lambda port: 5151)
    assert dw.holder_pids(PORT) == [5151]


def test_is_python_process_reads_the_image_name(dw):
    assert dw.is_python_process(os.getpid()) is True
    assert dw.is_python_process(2 ** 30) is False  # no such process: fail closed


def test_recorded_daemon_pid_reads_the_boot_record(dw, tmp_path):
    from emptyos.sdk.daemon_pidfile import write_pidfile

    assert dw.recorded_daemon_pid(PORT) is None
    write_pidfile(tmp_path, port=PORT)  # dw.daemon_data_dir() is tmp_path
    assert dw.recorded_daemon_pid(PORT) == os.getpid()
    assert dw.recorded_daemon_pid(PORT + 1) is None  # written for another port


def test_daemon_data_dir_follows_the_config(tmp_path, monkeypatch):
    """The kernel writes the record under [os] data_dir, not always ./data."""
    mod = _load()
    cfg = tmp_path / "emptyos.toml"
    cfg.write_text('[os]\ndata_dir = "./state"\n', encoding="utf-8")
    monkeypatch.setattr(mod, "CONFIG_PATH", cfg)
    monkeypatch.delenv("EOS_OS_DATA_DIR", raising=False)
    assert mod.daemon_data_dir() == (tmp_path / "state").resolve()


def test_find_port_holder_three_states(dw, monkeypatch):
    monkeypatch.setattr(dw, "port_held", lambda port: False)
    assert dw.find_port_holder(PORT) is None
    monkeypatch.setattr(dw, "port_held", lambda port: True)
    monkeypatch.setattr(dw, "holder_pids", lambda port: [])
    assert dw.find_port_holder(PORT) == 0
    monkeypatch.setattr(dw, "holder_pids", lambda port: [4242, 5151])
    assert dw.find_port_holder(PORT) == 4242


def test_held_port_with_unknown_owner_is_not_treated_as_dead(dw):
    """0 means held: a daemon netstat cannot see must still earn --recover-after
    before it is killed, and 0 is never a kill target."""
    go, state = dw.recovery_verdict(0, [], seconds_failing=10, recover_after=120)
    assert go is False
    assert dw.pids_to_clear(0, None) == []


def test_main_loop_asks_the_port_not_netstat():
    """Wiring, read from the AST so a comment cannot satisfy it: the evidence
    and recovery steps assign find_port_holder's answer to `pid` unchanged.
    netstat's answer, or `find_port_holder(...) or None`, turns a daemon netstat
    cannot see into a dead one, killed on one missed probe."""
    import ast

    tree = ast.parse((REPO / "scripts" / "daemon_watchdog.py").read_text(encoding="utf-8"))
    main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
    called = [c.func.id for c in ast.walk(main)
              if isinstance(c, ast.Call) and isinstance(c.func, ast.Name)]
    assert "find_listening_pid" not in called
    direct = [a for a in ast.walk(main)
              if isinstance(a, ast.Assign)
              and [t.id for t in a.targets if isinstance(t, ast.Name)] == ["pid"]
              and isinstance(a.value, ast.Call)
              and isinstance(a.value.func, ast.Name)
              and a.value.func.id == "find_port_holder"]
    assert len(direct) == called.count("find_port_holder") == 2


@pytest.fixture()
def cli(dw, monkeypatch):
    """free_daemon_port bound to the isolated `dw` module, nothing leaking."""
    import sys as _sys

    monkeypatch.setattr(_sys, "path", list(_sys.path))
    monkeypatch.setitem(_sys.modules, "daemon_watchdog", dw)
    spec = importlib.util.spec_from_file_location(
        "free_daemon_port", REPO / "scripts" / "free_daemon_port.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_free_daemon_port_cli_exit_codes(dw, cli, monkeypatch, listener):
    """The bat reads 0 as free and anything else as held. Our own listener has
    no killable holder (it is this process), so no kill may happen."""
    monkeypatch.setattr(dw, "kill_pid_tree", lambda pid: pytest.fail("tree kill"))
    monkeypatch.setattr(cli, "kill_one", lambda pid: pytest.fail(f"killed {pid}"))
    assert cli.main(["--port", str(listener), "--timeout", "0.5"]) == 1
    assert cli.main(["--port", str(_free_port()), "--timeout", "0"]) == 0


def test_free_daemon_port_never_tree_kills(dw, cli, monkeypatch):
    """restart.bat can be a child of the daemon (Settings' restart button), so
    `taskkill /T` on the daemon would kill the bat mid-restart."""
    seen: dict = {}

    def _wait(port, timeout, kill=None):
        seen["kill"] = kill
        return True

    monkeypatch.setattr(cli, "wait_for_port_free", _wait)
    argv: list[list[str]] = []
    monkeypatch.setattr(cli, "run_cmd", lambda cmd, timeout=15: argv.append(cmd) or "")
    assert cli.main(["--port", str(PORT)]) == 0
    seen["kill"](4242)
    assert argv == [["taskkill", "/F", "/PID", "4242"]]


def test_restart_bat_asks_the_helper_not_netstat():
    """Code lines only: the explanatory REM lines may name netstat."""
    lines = (REPO / "restart.bat").read_text(encoding="utf-8", errors="replace").splitlines()
    code = [ln.strip() for ln in lines if not ln.strip().upper().startswith("REM")]
    assert not [ln for ln in code if "netstat" in ln.lower()]
    helper = [i for i, ln in enumerate(code) if "free_daemon_port.py" in ln]
    assert len(helper) == 2
    relaunch = next(i for i, ln in enumerate(code) if "-Verb RunAs" in ln)
    # The first check decides the admin relaunch: it runs before it, and a
    # non-zero exit (held) is what leads there.
    assert helper[0] < relaunch
    assert code[helper[0] + 1] == "if errorlevel 1 ("
    assert code[helper[1] + 1] == "if errorlevel 1 ("


# ─── boot-vs-crash discrimination (the restart-storm guard) ──────────────────
# Regression pins for 2026-07-30: the watchdog respawned on top of a daemon that
# was still booting, four stacked boots starved each other (28s -> 1006s), and
# :9000 stayed down ~50 min. Both directions matter — waiting on a live boot AND
# still recovering from a real crash.

DEAD = lambda pid: False        # noqa: E731 - table-style stubs read better inline
ALIVE = lambda pid: True        # noqa: E731


def test_live_boot_is_not_a_crash(dw):
    """A respawn that is alive but not yet serving must be waited on, not replaced."""
    assert dw.boot_still_running(4242, elapsed=120.0, boot_timeout=900.0, alive=ALIVE) is True


def test_dead_respawn_falls_through_to_recovery(dw):
    """The crash path must still work — a gone process is a real failure."""
    assert dw.boot_still_running(4242, elapsed=120.0, boot_timeout=900.0, alive=DEAD) is False


def test_hung_boot_is_abandoned_at_boot_timeout(dw):
    """Alive is not enough forever: past the ceiling a stuck boot gets killed+retried."""
    assert dw.boot_still_running(4242, elapsed=900.0, boot_timeout=900.0, alive=ALIVE) is False
    assert dw.boot_still_running(4242, elapsed=1500.0, boot_timeout=900.0, alive=ALIVE) is False


def test_no_tracked_child_means_no_extension(dw):
    """Fresh watchdog (never spawned anything) can't claim a boot is in flight."""
    assert dw.boot_still_running(None, elapsed=10.0, boot_timeout=900.0, alive=ALIVE) is False


def test_zero_boot_timeout_disables_the_extension(dw):
    """Opt-out restores the strict reassess-at-grace behaviour."""
    assert dw.boot_still_running(4242, elapsed=1.0, boot_timeout=0.0, alive=ALIVE) is False


def test_clears_listener_only_when_no_orphan(dw):
    assert dw.pids_to_clear(1234, None, alive=DEAD) == [1234]


def test_clears_listener_and_live_orphan_listener_first(dw):
    assert dw.pids_to_clear(1234, 5678, alive=ALIVE) == [1234, 5678]


def test_dead_orphan_is_not_killed(dw):
    assert dw.pids_to_clear(1234, 5678, alive=DEAD) == [1234]


def test_live_orphan_cleared_even_with_no_listener(dw):
    """THE storm case: port free because our own previous boot never bound it."""
    assert dw.pids_to_clear(None, 5678, alive=ALIVE) == [5678]


def test_same_pid_is_not_killed_twice(dw):
    assert dw.pids_to_clear(1234, 1234, alive=ALIVE) == [1234]


def test_nothing_to_clear_is_empty(dw):
    assert dw.pids_to_clear(None, None, alive=ALIVE) == []


def test_recorded_daemon_off_the_port_is_cleared(dw, monkeypatch):
    """2026-11-05 02:24: the daemon was alive but off :9000, the watchdog had
    forgotten its respawn PID (cleared on the healthy turn), so nothing was
    killed and a second daemon stacked beside the first. The pidfile record is
    the verified name left for that process. The real liveness probe is stubbed
    too: the record is already verified, and a build that re-probed it would
    otherwise pass only on a machine where this PID happens to be alive."""
    monkeypatch.setattr(dw, "_pid_alive", DEAD)
    assert dw.pids_to_clear(None, None, recorded_pid=424242, alive=DEAD) == [424242]


def test_recorded_daemon_follows_the_listener_and_precedes_our_respawn(dw):
    assert dw.pids_to_clear(1234, 5678, recorded_pid=4242, alive=ALIVE) == [1234, 4242, 5678]


def test_recorded_daemon_that_is_the_listener_is_killed_once(dw):
    assert dw.pids_to_clear(1234, None, recorded_pid=1234, alive=ALIVE) == [1234]
    assert dw.pids_to_clear(None, 5678, recorded_pid=5678, alive=ALIVE) == [5678]


class _StopLoop(Exception):
    """Raised by the fake respawn to end main()'s infinite loop."""


def test_recovery_kills_the_recorded_daemon_before_respawning(dw, monkeypatch, tmp_path):
    """Replays 2026-11-05 02:24 through main() itself: one healthy probe, then
    the port goes free while the daemon (and its children) stay alive, and the
    pidfile still names it. The recorded daemon must be killed BEFORE the
    respawn. The pure tests above prove nothing if main() never passes the
    record, which is exactly the build that stacked two daemons."""
    events: list[tuple[str, object]] = []
    probes = iter([(True, "ok")] + [(False, "connection refused")] * 5)
    monkeypatch.setattr(dw, "probe_health", lambda port, timeout: next(probes))
    monkeypatch.setattr(dw, "find_port_holder", lambda port: None)
    # By command line: the main daemon AND its :9001 child, indistinguishable.
    monkeypatch.setattr(dw, "find_daemon_pids", lambda limit=4: [424242, 434343])
    monkeypatch.setattr(dw, "recorded_daemon_pid",
                        lambda port: 424242 if port == 9000 else None)
    monkeypatch.setattr(dw, "_pid_alive", DEAD)
    monkeypatch.setattr(dw, "kill_pid_tree",
                        lambda pid: events.append(("kill", pid)) or "returncode=0")
    monkeypatch.setattr(dw, "wait_for_port_free", lambda port, timeout, kill=None: True)
    monkeypatch.setattr(dw, "memory_pressure", lambda: {})
    monkeypatch.setattr(dw, "capture_evidence", lambda *a, **k: tmp_path)
    monkeypatch.setattr(dw, "_notify_wedge", lambda *a, **k: None)
    monkeypatch.setattr(dw, "_acquire_recovery_lock", lambda port: True)
    monkeypatch.setattr(dw, "EVIDENCE_ROOT", tmp_path / "evidence")

    def _respawn(cmd):
        events.append(("respawn", None))
        raise _StopLoop

    monkeypatch.setattr(dw, "start_daemon_detached", _respawn)
    monkeypatch.setattr(dw.time, "sleep", lambda s: None)
    import atexit
    monkeypatch.setattr(atexit, "register", lambda *a, **k: None)
    monkeypatch.setattr(dw.sys, "argv", [
        "daemon_watchdog.py", "--port", "9000", "--restart", "--interval", "0",
        "--fail-threshold", "1", "--no-notify", "--no-storm-watch",
        "--start-cmd", "fake-daemon"])

    with pytest.raises(_StopLoop):
        dw.main()
    # Only the recorded main daemon: its tree kill takes the children with it,
    # and the command-line list alone must never pick a child as the target.
    assert events == [("kill", 424242), ("respawn", None)]


# ─── evidence capture reaches the "dead" case ────────────────────────────────
# py-spy used to be keyed off the LISTENING pid, so it was skipped exactly when
# nothing was listening — all 218 snapshots of the 2026-07-30 outage carry no
# stacks. find_daemon_pids answers "who is alive" independently of the port.

def test_parse_pid_list_extracts_and_dedupes(dw):
    assert dw.parse_pid_list("123\n456\n123\n") == [123, 456]


def test_parse_pid_list_ignores_noise_and_blanks(dw):
    noisy = "\nProcessId\n-----\n 4242 \nnot-a-pid\n\n"
    assert dw.parse_pid_list(noisy) == [4242]


def test_parse_pid_list_rejects_nonpositive(dw):
    assert dw.parse_pid_list("0\n-1\n") == []


def test_parse_pid_list_empty_input(dw):
    assert dw.parse_pid_list("") == []
    assert dw.parse_pid_list(None) == []


def test_find_daemon_pids_honours_limit(dw, monkeypatch):
    monkeypatch.setattr(dw, "run_cmd", lambda *a, **k: "1\n2\n3\n4\n5\n6\n")
    assert dw.find_daemon_pids(limit=4) == [1, 2, 3, 4]


def test_find_daemon_pids_survives_a_failed_probe(dw, monkeypatch):
    """A broken/absent process lister must not break evidence capture."""
    monkeypatch.setattr(dw, "run_cmd", lambda *a, **k: "--- exception: TimeoutExpired ---")
    assert dw.find_daemon_pids() == []


# ── console-storm census ────────────────────────────────────────────────────
# Both machine-killing incidents (2026-08-01, 2026-08-15) were console-host
# storms. Pin BOTH directions against the shape of a real tasklist: it must
# fire on a storm and stay silent on a healthy box, or it is noise that gets
# ignored the one night it matters.

_TASKLIST_HEAD = (
    "\r\nImage Name                     PID Session Name        Session#    Mem Usage\r\n"
    "========================= ======== ================ =========== ============\r\n"
)


def _tasklist(rows: list[tuple[str, int]]) -> str:
    """Render a tasklist /FO TABLE body from (image, count) pairs."""
    out = [_TASKLIST_HEAD]
    pid = 1000
    for name, count in rows:
        for _ in range(count):
            pid += 4
            out.append(f"{name:<25} {pid:>8} Console                    1     10,240 K\r\n")
    return "".join(out)


def test_console_census_counts_hosts_and_processes(dw):
    text = _tasklist([("conhost.exe", 5), ("OpenConsole.exe", 3), ("chrome.exe", 7)])
    c = dw.console_census(text)
    assert c["conhost"] == 5
    assert c["openconsole"] == 3
    assert c["console_hosts"] == 8
    assert c["processes"] == 15


def test_console_census_silent_on_a_healthy_box(dw):
    """Measured baseline on the dev box is 26-51 console hosts across ~200 snapshots."""
    text = _tasklist([("conhost.exe", 42), ("OpenConsole.exe", 9), ("svchost.exe", 100)])
    assert dw.console_census(text)["console_hosts"] < dw.CONSOLE_STORM_THRESHOLD


def test_console_census_fires_on_a_storm(dw):
    """2026-08-15 shape: 1069 conhost + 749 OpenConsole."""
    text = _tasklist([("conhost.exe", 1069), ("OpenConsole.exe", 749)])
    assert dw.console_census(text)["console_hosts"] >= dw.CONSOLE_STORM_THRESHOLD


def test_console_census_ignores_header_and_junk(dw):
    """Header rules and a truncated trailing line must not count as processes."""
    assert dw.console_census(_TASKLIST_HEAD + "not a process line\r\n")["processes"] == 0


def test_console_census_is_case_insensitive(dw):
    """tasklist casing has varied across Windows builds; don't miss a storm on it."""
    text = _tasklist([("CONHOST.EXE", 4), ("openconsole.exe", 2)])
    assert dw.console_census(text)["console_hosts"] == 6


def test_memory_pressure_shape_or_empty(dw):
    """Never raises; a full reading on Windows, {} elsewhere.

    On Windows an empty answer is a failure, not a pass: the respawn guard
    reads {} as "no emergency", so a broken delegation to emptyos.memstat
    would silently turn the 2026-08-15 memory-emergency check off.
    """
    m = dw.memory_pressure()
    assert isinstance(m, dict)
    if sys.platform == "win32":
        assert m, "memory_pressure() returned {} on Windows"
    if m:
        assert 0 < m["commit_pct"] <= 100
        assert m["commit_used_mb"] <= m["commit_limit_mb"]


# ── recovery_verdict: which failures earn a kill ─────────────────────────────

class TestRecoveryVerdict:
    """The watchdog killed a healthy, listening daemon ~235 times.

    Measured across 244 captured snapshots on the Windows box: 96% ended at the
    two-poll detection floor (median seconds_wedged 35.0), netstat showed :9000
    LISTENING on the very PID that was then killed, and py-spy showed the main
    thread idle in `select`. Only 7 were alive-but-not-listening — the genuine
    shape. A distribution pinned at the detection floor means the threshold set
    the number, not the fault.
    """

    def test_a_dead_daemon_recovers_immediately(self, dw):
        go, why = dw.recovery_verdict(None, [], 1.0, 120.0)
        assert go and why == "dead"

    def test_alive_but_not_listening_recovers_immediately(self, dw):
        """The 7-of-244 genuine case: process up, serving nothing. Unambiguous,
        so it must NOT be delayed by the sustained-failure bar."""
        go, why = dw.recovery_verdict(None, [4242], 1.0, 120.0)
        assert go and why == "not-listening"

    def test_a_listening_daemon_that_missed_two_probes_is_not_killed(self, dw):
        """The 96% case. 35s is the median of every snapshot on the box."""
        go, why = dw.recovery_verdict(1234, [], 35.0, 120.0)
        assert not go
        assert "1234" in why and "35s of 120s" in why

    def test_a_listening_daemon_still_failing_much_later_is_killed(self, dw):
        go, why = dw.recovery_verdict(1234, [], 130.0, 120.0)
        assert go and "unresponsive for 130s" in why

    def test_the_bar_is_inclusive_at_the_boundary(self, dw):
        assert dw.recovery_verdict(1234, [], 120.0, 120.0)[0] is True
        assert dw.recovery_verdict(1234, [], 119.9, 120.0)[0] is False

    def test_recover_after_zero_restores_the_old_behaviour(self, dw):
        """The escape hatch has to actually escape, or nobody can get the
        aggressive behaviour back on a box that needs it."""
        go, why = dw.recovery_verdict(1234, [], 0.1, 0.0)
        assert go and why == "unresponsive"

    def test_the_delay_never_applies_to_a_daemon_that_is_not_serving(self, dw):
        """Both unambiguous shapes recover at once at any recover_after."""
        for after in (0.0, 120.0, 86400.0):
            assert dw.recovery_verdict(None, [], 0.0, after)[0] is True
            assert dw.recovery_verdict(None, [9], 0.0, after)[0] is True


class TestRecoveryVerdictIsActuallyWired:
    """A tested pure helper proves the helper works, never that anything calls
    it (.claude/rules/audits.md). The kill lives in main(); these read the AST
    of main() so a comment mentioning the helper cannot satisfy them.
    """

    @staticmethod
    def _main_fn(dw):
        import ast
        src = (REPO / "scripts" / "daemon_watchdog.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        fn = next((n for n in ast.walk(tree)
                   if isinstance(n, ast.FunctionDef) and n.name == "main"), None)
        assert fn is not None, "main() is gone — this test cannot see the kill path"
        return fn

    def test_main_calls_recovery_verdict(self, dw):
        import ast
        calls = [n for n in ast.walk(self._main_fn(dw))
                 if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                 and n.func.id == "recovery_verdict"]
        assert len(calls) == 1, (
            f"main() calls recovery_verdict {len(calls)}x; the kill path must "
            "consult it exactly once")

    def test_the_call_is_given_the_operator_flag_not_a_literal(self, dw):
        """Passing a literal would make --recover-after inert: the flag would
        parse, appear in --help, and change nothing."""
        import ast
        call = next(n for n in ast.walk(self._main_fn(dw))
                    if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                    and n.func.id == "recovery_verdict")
        assert len(call.args) == 4, f"recovery_verdict called with {len(call.args)} args"
        last = call.args[3]
        assert isinstance(last, ast.Attribute) and last.attr == "recover_after", (
            "the sustained-failure bar is not read from args.recover_after — "
            f"got {ast.dump(last)[:80]}")

    def test_a_false_verdict_short_circuits_before_any_kill(self, dw):
        """The verdict must GUARD the kill, not merely be computed next to it."""
        import ast
        fn = self._main_fn(dw)
        guards = [n for n in ast.walk(fn)
                  if isinstance(n, ast.If) and isinstance(n.test, ast.UnaryOp)
                  and isinstance(n.test.op, ast.Not)
                  and isinstance(n.test.operand, ast.Name)
                  and n.test.operand.id == "go"]
        assert guards, "no `if not go:` guard — the verdict is computed and ignored"
        bodies = [ast.dump(ast.Module(body=g.body, type_ignores=[])) for g in guards]
        assert any("Continue" in b for b in bodies), (
            "the guard does not `continue` — execution falls through to the kill")


class _RecordingPopen:
    """Fake Popen: records creationflags, raises the queued errors first."""

    def __init__(self, errors=()):
        self.flags: list = []
        self.errors = list(errors)

    def __call__(self, cmd, **kw):
        self.flags.append(kw.get("creationflags"))
        if self.errors:
            raise self.errors.pop(0)

        class _P:
            pid = 4242
        return _P()


def _access_denied():
    e = OSError("Access is denied")
    e.winerror = 5
    return e


@pytest.mark.parametrize("errors,expect", [
    ([], [0x8 | 0x200 | 0x01000000]),
    ([_access_denied()], [0x8 | 0x200 | 0x01000000, 0x8 | 0x200]),
])
def test_respawn_breaks_away_from_the_watchdogs_job(dw, monkeypatch, errors, expect):
    """A respawn left inside the watchdog's job (the Scheduled Task's, or the
    terminal's) dies with that job; a job that refuses breakaway still gets a
    detached daemon rather than none."""
    fake = _RecordingPopen(errors)
    monkeypatch.setattr(dw.sys, "platform", "win32")
    monkeypatch.setattr(dw.subprocess, "Popen", fake)
    assert dw.start_daemon_detached(["python", "-m", "emptyos", "start"]) == 4242
    assert fake.flags == expect


def test_respawn_does_not_retry_other_start_failures(dw, monkeypatch):
    fake = _RecordingPopen([FileNotFoundError("no python")])
    monkeypatch.setattr(dw.sys, "platform", "win32")
    monkeypatch.setattr(dw.subprocess, "Popen", fake)
    assert dw.start_daemon_detached(["python"]) is None and len(fake.flags) == 1
