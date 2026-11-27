"""A plugin's connect() must not wait on a peer that is not answering.

Root cause it pins (2026-11-14): the plugin loader awaits each plugin's
connect() in turn, before :9000 binds. Eight plugins probed an outside service
inside connect(). Read from the gaps between `Loaded plugin` rows in syslog for
the 11:39 boot that day: 19.7 s of plugin loading, of which sandbox-pool 4.0 s,
blender 2.3 s, android-control 2.2 s, dogfood-demo, applio and
external-lab-host 2.0 s each, telegram 1.3 s and markitdown 1.2 s. Each of
those probes now runs detached (`spawn_background`).

Two things are pinned. connect() returns while the probe is still waiting (the
probe is replaced with one that never answers, and it must have been started:
a case whose probe is never reached would pass for the wrong reason). And what
the probe used to decide inside connect() is still done once it answers.
"""

from __future__ import annotations

import asyncio
import json
import sys
import threading
import time
import types
from pathlib import Path

import pytest

from emptyos.kernel.module_import import load_module
from emptyos.kernel.plugin_loader import PluginManifest

ROOT = Path(__file__).resolve().parents[1]

# How long connect() may take with its peer silent. The cheapest wait this
# replaces was 1.2 s, and a connect() that waits for nothing returns in
# milliseconds, so the budget sits under the first and far above the second.
CONNECT_BUDGET_S = 1.0


class _Capability:
    def __init__(self, name, registered):
        self._name, self._registered = name, registered

    def add_provider(self, provider, priority=None):
        name = getattr(provider, "name", type(provider).__name__)
        self._registered.append((self._name, name, priority))


class _Kernel:
    def __init__(self, root: Path):
        self.config = types.SimpleNamespace(
            path=root / "emptyos.toml",
            data_dir=root / "data",
            notes_path=root / "vault",
            demo_enabled=False,
            get=lambda key, default=None: {"os.data_dir": str(root / "data")}.get(key, default),
            get_section=lambda key: {},
        )
        # A detached task that raises is reported here, and only here.
        self.warnings: list[str] = []
        self.syslog = types.SimpleNamespace(
            info=lambda *a, **k: None,
            warn=lambda source, message, **k: self.warnings.append(message),
            error=lambda *a, **k: None,
        )
        # (capability, provider name, priority) in the order plugins registered them.
        self.registered: list[tuple[str, str, object]] = []
        self.capabilities = types.SimpleNamespace(
            get=lambda name: _Capability(name, self.registered), has=lambda name: True
        )
        self.services = types.SimpleNamespace(
            get=lambda *a, **k: None, get_optional=lambda *a, **k: None
        )
        self.settings = types.SimpleNamespace(get=lambda k, d=None: d, set=lambda k, v: None)
        self.events = types.SimpleNamespace(on=lambda *a, **k: None)


def _load(plugin_id, tmp_path, monkeypatch, config=None):
    # Each supervisor plugin stands down inside a daemon another one spawned.
    for var in ("EOS_SANDBOX_POOL_MEMBER", "EOS_DEMO_INSTANCE", "EOS_LAB_HOST_INSTANCE"):
        monkeypatch.delenv(var, raising=False)
    manifest = PluginManifest.from_toml(ROOT / "plugins" / plugin_id / "manifest.toml")
    plugin = load_module(
        manifest.path / f"{manifest.entry_module}.py",
        f"eos_plugins_connect_test.{plugin_id.replace('-', '_')}",
        manifest.path,
        manifest.entry_class,
        _Kernel(tmp_path),
        manifest,
    )
    plugin._config = dict(config or {})
    return plugin


def _module(plugin):
    return sys.modules[type(plugin).__module__]


def _answers(value):
    async def answer(*a, **k):
        return value

    return answer


def _records(calls, value=None):
    async def record(*a, **k):
        calls.append(a)
        return value

    return record


async def _settle(plugin):
    """Let every detached task finish. A task still running after 5 s fails
    the test rather than being cancelled quietly."""
    tasks = list(plugin._bg_tasks)
    if tasks:
        _, pending = await asyncio.wait(tasks, timeout=5)
        assert not pending, f"detached task did not finish: {pending}"


async def _close(plugin):
    tasks = list(plugin._bg_tasks) + [
        t for t in [getattr(plugin, "_poll_task", None)] if t is not None
    ]
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    session = getattr(plugin, "_session", None)
    if session is not None:
        await session.close()


# ── connect() returns while the probe waits ──────────────────────────────


def _stall_method(*names):
    """Replace async methods with ones that record the call and never return."""

    def arm(plugin, entered: threading.Event, release: threading.Event):
        async def never(*a, **k):
            entered.set()
            await asyncio.Event().wait()

        for name in names:
            setattr(plugin, name, never)

    return arm


def _stall_adb(plugin, entered: threading.Event, release: threading.Event):
    # android-control asks adb from a worker thread, so the stall is a thread
    # held until the test lets it go.
    def held(*a, **k):
        entered.set()
        release.wait(30)
        return "offline"

    _module(plugin).adbm.device_state = held


def _stall_blender(plugin, entered, release):
    # Keep its bridge token and output dir out of the home dir and the repo.
    scratch = Path(plugin.kernel.config.data_dir)
    plugin._token_path = lambda: scratch / "blender-bridge.token"
    plugin._config["output_dir"] = str(scratch / "blender-output")
    _stall_method("available")(plugin, entered, release)


def _stall_telegram(plugin, entered, release):
    # Two-way on, as on a real install: both Bot API calls are stalled, and
    # the long-poll loop is replaced so no request leaves the machine.
    async def idle():
        await asyncio.Event().wait()

    plugin._poll_loop = idle
    _stall_method("available", "set_commands")(plugin, entered, release)


def _pool_state(root: Path, **member):
    # One recorded member: without it there is nothing to re-attach and no
    # probe to wait for.
    path = root / "data" / "sandbox" / "pool.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = {"port": 9002, "state": "idle", **member}
    path.write_text(json.dumps({"members": [entry]}), encoding="utf-8")


TELEGRAM_TWO_WAY = {
    "bot_token": "1:x",
    "chat_id": "1",
    "feature": {"telegram-two-way": {"enabled": True}},
}

CASES = {
    "applio": dict(arm=_stall_method("available")),
    "blender": dict(arm=_stall_blender),
    "dogfood-demo": dict(arm=_stall_method("available"), config={"enabled": True}),
    "external-lab-host": dict(arm=_stall_method("available"), config={"enabled": True}),
    "sandbox-pool": dict(arm=_stall_method("_probe_port"), prepare=_pool_state),
    "markitdown": dict(arm=_stall_method("_probe_launch"), config={"python_exe": sys.executable}),
    "android-control": dict(arm=_stall_adb, config={"adb_path": sys.executable}),
    "telegram": dict(arm=_stall_telegram, config=TELEGRAM_TWO_WAY),
    # Second pass, the same day: probes that are quick only while their peer
    # is up. comfyui's `Loaded plugin` gap in syslog was 0.26 s on the 11:39
    # boot (ComfyUI running) and 2.3 s on the 12:22 boot (still starting).
    # Deliberately NOT detached: gmail and youtube (their probe refreshes and
    # rewrites the token file, and a second reader overlapping that write can
    # latch "auth is dead"), cadquery / ocr / manim (a probe that times out
    # while apps load would mark the venv unusable until restart) and
    # voice-api / pronounce (they start a child, and a start still in flight
    # at disconnect would leave it running).
    "comfyui": dict(arm=_stall_method("available")),
    "ollama": dict(arm=_stall_method("available")),
    "tailscale": dict(arm=_stall_method("_raw_status"), config={"binary": sys.executable}),
}


def _connect_with_stalled_probe(plugin_id, tmp_path, monkeypatch, while_stalled=None):
    """Load the plugin, stall its probe, run connect(). Returns whether the
    probe was started. ``while_stalled(plugin)`` runs once it has."""
    case = CASES[plugin_id]
    if "prepare" in case:
        case["prepare"](tmp_path)
    plugin = _load(plugin_id, tmp_path, monkeypatch, case.get("config"))
    entered, release = threading.Event(), threading.Event()
    case["arm"](plugin, entered, release)

    async def go():
        try:
            await asyncio.wait_for(plugin.connect(), CONNECT_BUDGET_S)
            # connect() is back; give the detached probe a moment to start.
            for _ in range(200):
                if entered.is_set():
                    break
                await asyncio.sleep(0.01)
            if while_stalled is not None and entered.is_set():
                while_stalled(plugin)
        finally:
            release.set()
            await _close(plugin)

    asyncio.run(go())
    return entered.is_set()


@pytest.mark.parametrize("plugin_id", sorted(CASES))
def test_connect_returns_while_its_probe_is_still_waiting(plugin_id, tmp_path, monkeypatch):
    started = _connect_with_stalled_probe(plugin_id, tmp_path, monkeypatch)
    assert started, f"{plugin_id}: connect() returned without starting its probe"


def test_telegram_starts_its_poll_loop_without_waiting_for_the_api(tmp_path, monkeypatch):
    seen = []
    started = _connect_with_stalled_probe(
        "telegram", tmp_path, monkeypatch, lambda plugin: seen.append(plugin._poll_task)
    )
    assert started
    assert seen and seen[0] is not None


def test_sandbox_pool_holds_its_lease_lock_until_members_are_reattached(tmp_path, monkeypatch):
    # lease/restart/release all take this lock. A lease that ran before the
    # re-attach would hand out a member someone else still holds.
    seen = []
    started = _connect_with_stalled_probe(
        "sandbox-pool", tmp_path, monkeypatch, lambda plugin: seen.append(plugin._lock.locked())
    )
    assert started
    assert seen == [True]


# ── what the probe decided is still done once it answers ─────────────────


def _run(plugin, body=None, failing_task_expected=False):
    async def go():
        try:
            await asyncio.wait_for(plugin.connect(), CONNECT_BUDGET_S)
            await _settle(plugin)
            if body is not None:
                return await body()
        finally:
            await _close(plugin)

    result = asyncio.run(go())
    failed = [w for w in plugin.kernel.warnings if "background task failed" in w]
    assert bool(failed) is failing_task_expected, failed
    return result


@pytest.mark.parametrize("addon_up", [True, False])
def test_blender_registers_its_draw_provider_only_when_the_addon_answers(
    addon_up, tmp_path, monkeypatch
):
    plugin = _load("blender", tmp_path, monkeypatch)
    _stall_blender(plugin, threading.Event(), threading.Event())
    plugin.available = _answers(addon_up)

    _run(plugin)
    assert plugin._draw_registered is addon_up


@pytest.mark.parametrize(
    "running, autostart, starts",
    [(False, True, 1), (True, True, 0), (False, False, 0)],
)
def test_dogfood_demo_starts_the_sidecar_only_when_it_is_down(
    running, autostart, starts, tmp_path, monkeypatch
):
    plugin = _load("dogfood-demo", tmp_path, monkeypatch, {"enabled": True, "autostart": autostart})
    plugin.available = _answers(running)
    calls = []
    plugin.auto_start = _records(calls, True)

    _run(plugin)
    assert len(calls) == starts


@pytest.mark.parametrize(
    "running, autostart, starts, reattaches",
    [(False, True, 1, 0), (True, True, 0, 1), (False, False, 0, 0)],
)
def test_external_lab_host_reattaches_or_starts(
    running, autostart, starts, reattaches, tmp_path, monkeypatch
):
    plugin = _load(
        "external-lab-host", tmp_path, monkeypatch, {"enabled": True, "autostart": autostart}
    )
    plugin.available = _answers(running)
    started, reattached = [], []
    plugin.auto_start = _records(started, True)
    plugin._reattach = _records(reattached, False)

    _run(plugin)
    assert (len(started), len(reattached)) == (starts, reattaches)


def test_sandbox_pool_reattaches_a_leased_member_then_autoboots(tmp_path, monkeypatch):
    _pool_state(
        tmp_path,
        state="leased",
        pid=4242,
        lease_id="lease-kept",
        lease_expires_at=time.time() + 600,
        session_id="s1",
    )
    plugin = _load("sandbox-pool", tmp_path, monkeypatch, {"autoboot_members": True})
    plugin._probe_port = _answers(True)
    booted = []
    plugin._ensure_member_running = _records(booted, True)

    async def lease_again():
        # The session that held 9002 before the restart gets it back.
        return await plugin.lease(session_id="s1")

    plugin._probe_ready = _answers(True)
    result = _run(plugin, lease_again)
    member = plugin._members[9002]
    assert (member.state, member.lease_id, member.pid) == ("leased", "lease-kept", 4242)
    assert [a[0] for a in booted] == plugin._iter_ports()
    assert result.get("port") == 9002 and result.get("reacquired") is True


def test_sandbox_pool_refuses_leases_when_its_state_file_could_not_be_applied(
    tmp_path, monkeypatch
):
    path = tmp_path / "data" / "sandbox" / "pool.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps([{"port": 9002}]), encoding="utf-8")  # a list, not a table
    plugin = _load("sandbox-pool", tmp_path, monkeypatch)
    # A lease that is wrongly let through must answer here, not start a daemon.
    plugin._probe_port = plugin._probe_ready = plugin._spawn_member = _answers(True)

    async def lease():
        return await plugin.lease(purpose="x")

    result = _run(plugin, lease, failing_task_expected=True)
    assert result["ok"] is False and result["error"] == "reattach_failed"


def test_markitdown_keeps_the_probe_verdict(tmp_path, monkeypatch):
    plugin = _load("markitdown", tmp_path, monkeypatch, {"python_exe": sys.executable})

    async def broken_venv(*a, **k):
        return False, "ModuleNotFoundError: markitdown"

    monkeypatch.setattr(_module(plugin), "probe_launch", broken_venv)

    async def ask():
        return await plugin.available()

    assert _run(plugin, ask) is False
    assert "ModuleNotFoundError" in plugin._launch_err


def test_comfyui_registers_both_providers_before_its_probe_answers(tmp_path, monkeypatch):
    # A provider reports its own availability per call, so it belongs in the
    # chain from boot, at the front (index 0, ahead of the paid cloud
    # provider). Registered after a detached probe it would land wherever the
    # probe happened to finish.
    seen = []
    started = _connect_with_stalled_probe(
        "comfyui", tmp_path, monkeypatch, lambda plugin: seen.extend(plugin.kernel.registered)
    )
    assert started
    assert seen == [("draw", "comfyui", 0), ("animate", "comfyui-ltx", 0)]


TAILSCALE_RUNNING = {
    "BackendState": "Running",
    "Self": {"HostName": "box", "TailscaleIPs": ["100.64.0.1"]},
}


@pytest.mark.parametrize(
    "plugin_id, probe, answer, config",
    [
        ("comfyui", "available", True, {}),
        ("comfyui", "available", False, {}),
        ("ollama", "available", True, {}),
        ("ollama", "available", False, {}),
        ("tailscale", "_raw_status", TAILSCALE_RUNNING, {"binary": sys.executable}),
        ("tailscale", "_raw_status", {}, {"binary": sys.executable}),
    ],
)
def test_a_reporting_probe_runs_to_the_end_either_way(
    plugin_id, probe, answer, config, tmp_path, monkeypatch
):
    # The code after the probe now runs detached, where an exception becomes a
    # syslog warning instead of a failed connect(). _run() fails on one.
    plugin = _load(plugin_id, tmp_path, monkeypatch, config)
    calls = []
    setattr(plugin, probe, _records(calls, answer))

    _run(plugin)
    assert len(calls) == 1


# ── a start still in flight does not spawn after disconnect() ────────────


def _spawn_recorder(plugin, monkeypatch):
    spawned = []

    def spawn(*a, **k):
        spawned.append(k)
        raise RuntimeError("test: no child is started")

    monkeypatch.setattr(_module(plugin), "spawn_emptyos_daemon", spawn)
    return spawned


@pytest.mark.parametrize("closing, spawns", [(False, 1), (True, 0)])
def test_dogfood_demo_does_not_spawn_once_disconnected(closing, spawns, tmp_path, monkeypatch):
    (tmp_path / "dogfood" / "vault").mkdir(parents=True)
    (tmp_path / "dogfood" / "vault" / "README.md").write_text("x", encoding="utf-8")
    (tmp_path / "dogfood" / "emptyos.toml").write_text("", encoding="utf-8")
    plugin = _load("dogfood-demo", tmp_path, monkeypatch, {"enabled": True})
    spawned = _spawn_recorder(plugin, monkeypatch)
    probing, answer = asyncio.Event, None

    async def go():
        nonlocal answer
        answer = probing()

        async def slow_probe():
            await answer.wait()
            return False

        plugin.available = slow_probe
        try:
            await asyncio.wait_for(plugin.connect(), CONNECT_BUDGET_S)
            await asyncio.sleep(0)  # the detached start is now waiting on its probe
            if closing:
                await plugin.disconnect()
            answer.set()
            await _settle(plugin)
        finally:
            await _close(plugin)

    asyncio.run(go())
    assert len(spawned) == spawns


@pytest.mark.parametrize("closing, spawns", [(False, 1), (True, 0)])
def test_external_lab_host_does_not_spawn_once_closing(closing, spawns, tmp_path, monkeypatch):
    entry = tmp_path / "services" / "external_lab" / "main.py"
    entry.parent.mkdir(parents=True)
    entry.write_text("", encoding="utf-8")
    plugin = _load("external-lab-host", tmp_path, monkeypatch, {"enabled": True})
    monkeypatch.setattr(plugin, "_project_root", lambda: tmp_path)
    spawned = _spawn_recorder(plugin, monkeypatch)
    plugin.available = _answers(False)
    plugin._port_conflict = _answers(False)
    plugin._closing = closing

    assert asyncio.run(plugin.auto_start()) is False
    assert len(spawned) == spawns
