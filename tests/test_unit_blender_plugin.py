"""plugins/blender — headless launch hygiene and the add-on's background guard.

No real Blender: the subprocess is a fake, and the add-on is imported against a
stub ``bpy``. What these pin is what went wrong in real use — a timed-out
headless Blender left running with nobody reading its pipes, and every
``--background`` run binding the add-on's :8400 RPC port.
"""
from __future__ import annotations

import asyncio
import importlib.util
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from plugins.blender.plugin import BlenderPlugin  # noqa: E402


def _plugin(executable="C:/Program Files/Blender Foundation/Blender 5.0/blender.exe"):
    p = BlenderPlugin(kernel=None, manifest={})
    p._config = {"executable": executable}
    return p


class _HangingProc:
    """A Blender that never finishes until it is killed."""

    def __init__(self):
        self.killed = False
        self.waited = False
        self.returncode = None

    async def communicate(self):
        await asyncio.sleep(3600)

    def kill(self):
        self.killed = True

    async def wait(self):
        self.waited = True
        return -9


@pytest.fixture
def fake_exec(monkeypatch):
    calls = {}

    async def _exec(*cmd, **kw):
        calls["cmd"] = list(cmd)
        calls["proc"] = _HangingProc()
        return calls["proc"]

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _exec)
    return calls


def test_run_script_kills_blender_on_timeout(fake_exec):
    with pytest.raises(asyncio.TimeoutError):
        asyncio.run(_plugin().run_script("print(1)", timeout=0.05))
    assert fake_exec["proc"].killed and fake_exec["proc"].waited
    assert "-noaudio" in fake_exec["cmd"]


def test_run_script_file_kills_and_reaps_on_timeout(fake_exec):
    rc, _, err = asyncio.run(_plugin().run_script_file("x.py", timeout=0.05))
    assert rc == 124 and "timed out" in err
    assert fake_exec["proc"].killed and fake_exec["proc"].waited


@pytest.mark.parametrize("factory", [True, False])
def test_run_script_file_argv(fake_exec, factory):
    asyncio.run(_plugin().run_script_file("x.py", ["--a", 1], timeout=0.01,
                                          factory_startup=factory))
    cmd = fake_exec["cmd"]
    assert cmd[cmd.index("--python-exit-code") + 1] == "1"
    assert cmd.index("--python-exit-code") < cmd.index("--python")
    assert ("--factory-startup" in cmd) is factory
    assert cmd[-3:] == ["--", "--a", "1"]


def _cancel_after_start(coro_fn):
    async def go():
        task = asyncio.ensure_future(coro_fn())
        await asyncio.sleep(0.05)
        task.cancel()
        await task
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(go())


@pytest.mark.parametrize("method", ["run_script", "run_script_file"])
def test_a_cancelled_caller_kills_and_reaps_blender(fake_exec, method):
    """An outer wait_for or a shutdown cancels us; Blender must not outlive it."""
    p = _plugin()
    call = (lambda: p.run_script("print(1)", timeout=60)) if method == "run_script" \
        else (lambda: p.run_script_file("x.py", timeout=60))
    _cancel_after_start(call)
    assert fake_exec["proc"].killed and fake_exec["proc"].waited


def test_a_blender_that_exits_before_the_kill_still_reports_the_timeout(monkeypatch):
    class _GoneProc(_HangingProc):
        def kill(self):
            raise ProcessLookupError

    async def _exec(*cmd, **kw):
        return _GoneProc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _exec)
    rc, _, err = asyncio.run(_plugin().run_script_file("x.py", timeout=0.02))
    assert rc == 124 and "timed out" in err


def test_run_script_file_reports_a_missing_blender_instead_of_raising(tmp_path):
    """Callers fall back on a non-zero rc (music-studio keeps I2V); a raise skipped that."""
    rc, _, err = asyncio.run(_plugin(str(tmp_path / "no-blender.exe")).run_script_file("x.py"))
    assert rc == 127 and "not runnable" in err


@pytest.mark.parametrize("exe,want", [
    ("C:/Program Files/Blender Foundation/Blender 5.0/blender.exe", "5.0"),
    ("C:/Program Files/Blender Foundation/Blender 4.5/blender.exe", "4.5"),
    ("/opt/blender-4.2.3-linux-x64/blender", "4.2"),
    ("/usr/bin/blender", "unknown"),
])
def test_version_reads_the_install_folder(exe, want):
    assert _plugin(exe).version() == want


_REAL_BLENDER = _plugin()._blender_exe()


@pytest.mark.skipif(not Path(_REAL_BLENDER).is_file(), reason="Blender not installed")
def test_render_animation_writes_a_video_on_the_installed_blender(tmp_path):
    """The default FFMPEG output must work on the Blender this box runs.

    Blender 5.0 removed FFMPEG from ``file_format``; the old script raised
    "enum not found" and rendered nothing. Real Blender, two tiny frames.
    """
    p = _plugin(_REAL_BLENDER)
    p.kernel = types.SimpleNamespace(syslog=types.SimpleNamespace(info=lambda *a, **k: None))
    out_dir = asyncio.run(p.render_animation(
        "", output_dir=str(tmp_path), frame_start=1, frame_end=2,
        resolution=(64, 64), fps=24))
    videos = [f for f in Path(out_dir).iterdir() if f.suffix.lower() == ".mp4"]  # MPEG4, as asked
    assert videos and videos[0].stat().st_size > 0, list(Path(out_dir).iterdir())


@pytest.mark.skipif(not Path(_REAL_BLENDER).is_file(), reason="Blender not installed")
def test_a_script_that_cannot_parse_is_a_failure_not_a_success():
    """A SyntaxError prints no "Traceback" line and Blender exited 0 — the
    render_animation path bug above hid behind exactly this."""
    with pytest.raises(RuntimeError, match="exited with code"):
        asyncio.run(_plugin(_REAL_BLENDER).run_script("print('unclosed"))


def _load_addon(monkeypatch, background: bool):
    bpy = types.ModuleType("bpy")
    bpy.app = types.SimpleNamespace(background=background)
    monkeypatch.setitem(sys.modules, "bpy", bpy)
    spec = importlib.util.spec_from_file_location(
        "eos_bridge_under_test", ROOT / "plugins" / "blender" / "addon" / "eos_bridge.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    started = []
    monkeypatch.setattr(mod, "start_server", lambda: started.append(True))
    return mod, started


def test_addon_does_not_open_its_port_in_a_background_run(monkeypatch):
    mod, started = _load_addon(monkeypatch, background=True)
    mod.register()
    assert started == []


def test_addon_serves_in_an_interactive_blender(monkeypatch):
    mod, started = _load_addon(monkeypatch, background=False)
    mod.register()
    assert started == [True]
