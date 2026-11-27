"""A logging change must never be able to stop ComfyUI from starting.

``auto_start`` is the unattended launch path — it fires when ComfyUI has died
mid-session and nobody is watching. Redirecting its output to a file bought the
boot/crash text that ``DEVNULL`` was throwing away (the per-prompt timings were
never at stake; ComfyUI writes those itself to ``ComfyUI/user/comfyui.log``).

That trade is only worth it while it stays strictly subordinate to launching.
A read-only directory, a log held open by another process, a full disk — none of
those are reasons to leave the GPU idle, so the open is allowed to fail and the
launch proceeds on DEVNULL. The parent's handle must also be released once the
child owns its inherited copy, or the daemon pins the file for the whole 60s
startup wait and the next restart cannot rotate it.
"""

from __future__ import annotations

import asyncio
import importlib.util
import subprocess
import sys
import types
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parent.parent / "plugins" / "comfyui" / "plugin.py"


def _load():
    name = "eos_comfyui_plugin_launchlog_test"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, PLUGIN)
    m = importlib.util.module_from_spec(spec)
    sys.modules[name] = m
    spec.loader.exec_module(m)
    return m


mod = _load()


_REAL_POPEN = subprocess.Popen


class _FakePopen:
    """Record what the launch asked for, without spawning anything."""

    calls: list[dict] = []

    def __init__(self, argv, **kw):
        _FakePopen.calls.append({"argv": argv, **kw})


def _plugin(launcher: Path):
    p = mod.ComfyUIPlugin.__new__(mod.ComfyUIPlugin)
    p.kernel = types.SimpleNamespace(
        capabilities=types.SimpleNamespace(get=lambda _n: None),
        syslog=types.SimpleNamespace(
            info=lambda *a, **k: None, warning=lambda *a, **k: None,
            error=lambda *a, **k: None),
    )
    p._config = {"launcher": str(launcher)}
    p._draw_registered = False
    p.config = lambda key, default=None: p._config.get(key, default)
    p._register_draw = lambda: None

    seen = {"n": 0}

    async def available():
        # False once so the launch happens, then True so the wait loop exits.
        seen["n"] += 1
        return seen["n"] > 1

    p.available = available
    return p


@pytest.fixture(autouse=True)
def _fast_and_fake(monkeypatch):
    _FakePopen.calls = []
    monkeypatch.setattr(subprocess, "Popen", _FakePopen)
    # The sage probe is its own subject below; elsewhere it answers "absent"
    # without spawning anything.
    monkeypatch.setattr(mod, "_sage_importable", lambda *_a: False)

    async def _no_sleep(_s):
        return None

    monkeypatch.setattr(asyncio, "sleep", _no_sleep)


def _launcher(tmp_path: Path) -> Path:
    (tmp_path / "python_embeded").mkdir()
    (tmp_path / "ComfyUI").mkdir()
    return tmp_path / "run.bat"


def test_launch_output_lands_in_the_log_and_stderr_joins_it(tmp_path):
    launcher = _launcher(tmp_path)
    assert asyncio.run(_plugin(launcher).auto_start()) is True

    call = _FakePopen.calls[0]
    log = tmp_path / "comfyui.log"
    assert call["stdout"] is not subprocess.DEVNULL
    assert call["stdout"].name == str(log)
    # A traceback splits across both streams; one file or it is unreadable.
    assert call["stderr"] is subprocess.STDOUT


def test_the_log_is_appended_never_truncated(tmp_path):
    launcher = _launcher(tmp_path)
    log = tmp_path / "comfyui.log"
    log.write_bytes(b"BOOT FROM THE PREVIOUS LAUNCH\n")

    assert asyncio.run(_plugin(launcher).auto_start()) is True

    # Assert the mode, not merely that the bytes survived: with no redirect at
    # all nothing writes to the file either, so a surviving-content check passes
    # against the very behaviour this is meant to pin.
    # restart.bat rotates and writes this same path; truncating here would erase
    # the boot that preceded a mid-session death — the context that explains it.
    handle = _FakePopen.calls[0]["stdout"]
    assert handle.mode == "ab"
    assert log.read_bytes().startswith(b"BOOT FROM THE PREVIOUS LAUNCH")


def test_parent_releases_the_handle_so_the_next_restart_can_rotate(tmp_path):
    launcher = _launcher(tmp_path)
    assert asyncio.run(_plugin(launcher).auto_start()) is True

    handle = _FakePopen.calls[0]["stdout"]
    assert handle.closed, "daemon pinned the log for the whole startup wait"


def test_auto_start_launches_without_pinned_memory(tmp_path):
    # Pinned memory is ComfyUI's default, budgeted against free physical RAM
    # rather than the commit limit; on 2026-11-06 renders exhausted commit and
    # took the terminal down.
    launcher = _launcher(tmp_path)
    assert asyncio.run(_plugin(launcher).auto_start()) is True

    argv = _FakePopen.calls[0]["argv"]
    assert argv[1:3] == ["-s", str(tmp_path / "ComfyUI" / "main.py")]
    assert "--disable-pinned-memory" in argv[3:]
    assert "--windows-standalone-build" in argv[3:]


def _probe(monkeypatch, result: bool) -> list:
    """Replace the sageattention import probe; record where and how it ran."""
    import threading

    seen = []

    def fake(python_exe, cwd):
        seen.append((python_exe, cwd, threading.current_thread() is threading.main_thread()))
        return result

    monkeypatch.setattr(mod, "_sage_importable", fake)
    return seen


def test_auto_start_adds_sage_attention_when_comfyui_can_import_it(tmp_path, monkeypatch):
    # SageAttention measured 3-4x faster than SDPA on Flux/Wan-shaped attention
    # (2026-11-16); a revival through auto_start must not silently drop it.
    seen = _probe(monkeypatch, True)
    launcher = _launcher(tmp_path)
    assert asyncio.run(_plugin(launcher).auto_start()) is True

    assert mod.COMFYUI_SAGE_ARG in _FakePopen.calls[0]["argv"][3:]
    # The probe asks ComfyUI's own interpreter, from ComfyUI's directory...
    assert seen[0][:2] == (str(tmp_path / "python_embeded" / "python.exe"), str(tmp_path))
    # ...and off the event loop: it imports torch, which takes seconds.
    assert seen[0][2] is False


def test_auto_start_leaves_sage_attention_out_when_the_import_fails(tmp_path, monkeypatch):
    # With the flag and no importable package ComfyUI exits at boot; a stock
    # install has no sageattention, so the flag must not reach it.
    _probe(monkeypatch, False)
    launcher = _launcher(tmp_path)
    assert asyncio.run(_plugin(launcher).auto_start()) is True

    assert mod.COMFYUI_SAGE_ARG not in _FakePopen.calls[0]["argv"]
    assert tuple(_FakePopen.calls[0]["argv"][3:]) == mod.COMFYUI_LAUNCH_ARGS


_REAL_PROBE = mod._sage_importable


def test_sage_probe_imports_sageattention_with_comfyuis_interpreter(monkeypatch):
    monkeypatch.setattr(mod, "_sage_importable", _REAL_PROBE)
    calls = []

    def fake_run(argv, **kw):
        calls.append(argv)
        return types.SimpleNamespace(returncode=0 if argv[0] == "ok.exe" else 1)

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert mod._sage_importable("ok.exe", ".") is True
    assert mod._sage_importable("broken.exe", ".") is False
    assert calls[0] == ["ok.exe", "-s", "-c", "import sageattention"]


def test_sage_probe_reads_a_missing_interpreter_as_unavailable(tmp_path, monkeypatch):
    monkeypatch.setattr(subprocess, "Popen", _REAL_POPEN)
    assert _REAL_PROBE(str(tmp_path / "nope" / "python.exe"), str(tmp_path)) is False


def test_a_crashing_probe_still_launches_comfyui(tmp_path, monkeypatch):
    # The probe is an optimisation; nothing it does may cost the launch.
    monkeypatch.setattr(mod, "_sage_importable", _REAL_PROBE)

    def boom(*_a, **_k):
        raise RuntimeError("probe exploded")

    monkeypatch.setattr(subprocess, "run", boom)
    launcher = _launcher(tmp_path)
    assert asyncio.run(_plugin(launcher).auto_start()) is True
    assert tuple(_FakePopen.calls[0]["argv"][3:]) == mod.COMFYUI_LAUNCH_ARGS


def _restart_bat_comfyui_launch() -> str:
    """The restart.bat line that starts ComfyUI.

    Matched on the `start /b` command itself, not on mentions of main.py: a
    launch commented out with `::` or turned into an `echo` mentions the same
    path and flags while starting nothing.
    """
    bat = PLUGIN.parent.parent.parent / "restart.bat"
    lines = [ln.strip() for ln in bat.read_text(encoding="utf-8", errors="replace").splitlines()]
    mentions = [ln for ln in lines if "ComfyUI\\main.py" in ln
                and not ln.upper().startswith(("REM", "@REM", "::"))]
    launches = [ln for ln in mentions if ln.lower().startswith(('start /b "" ', 'call start /b "" '))]
    assert len(launches) == 1 and mentions == launches, mentions
    return launches[0]


_SAGE_VAR = "%%COMFY_SAGE%%"


def test_restart_bat_launches_comfyui_with_the_same_flags_as_the_plugin():
    # restart.bat is the boot path, auto_start the revival path; a flag on one
    # and not the other means pinned memory comes back on every restart.
    launch = _restart_bat_comfyui_launch()
    args = launch.split("ComfyUI\\main.py", 1)[1].split(">>", 1)[0].split()
    assert tuple(a for a in args if a != _SAGE_VAR) == mod.COMFYUI_LAUNCH_ARGS


def test_restart_bat_adds_sage_attention_behind_the_same_import_probe():
    # The sage flag is conditional in both paths. Inside the bat's ( ... )
    # block a single-% reference expands before the probe runs, so the launch
    # must be CALLed with the doubled form to see the probe's result.
    launch = _restart_bat_comfyui_launch()
    assert launch.lower().startswith('call start /b "" ')
    assert _SAGE_VAR in launch.split(">>", 1)[0].split()
    assert mod.COMFYUI_SAGE_ARG not in launch
    bat = PLUGIN.parent.parent.parent / "restart.bat"
    probe = f'-c "import sageattention" >nul 2>nul && set "COMFY_SAGE={mod.COMFYUI_SAGE_ARG}"'
    lines = [ln.strip() for ln in bat.read_text(encoding="utf-8", errors="replace").splitlines()]
    assert sum(1 for ln in lines if ln.endswith(probe) and "python_embeded" in ln) == 1


def test_an_unopenable_log_still_launches_comfyui(tmp_path, monkeypatch):
    launcher = _launcher(tmp_path)
    real_open = Path.open

    refused = []

    def refuse(self, *a, **kw):
        if self.name == "comfyui.log":
            refused.append(self)
            raise OSError("read-only directory")
        return real_open(self, *a, **kw)

    monkeypatch.setattr(Path, "open", refuse)

    # The GPU is the point; the log is a nicety. Never invert that.
    assert asyncio.run(_plugin(launcher).auto_start()) is True
    # Without this the test also passes against a build that never opens a log
    # at all — it would assert the fallback while proving only the absence.
    assert refused, "the log open was never attempted, so no fallback was taken"
    call = _FakePopen.calls[0]
    assert call["stdout"] is subprocess.DEVNULL
    assert call["stderr"] is subprocess.DEVNULL
