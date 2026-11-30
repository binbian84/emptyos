"""Applio plugin — AI voice conversion via the external Applio app.

Two things live here:

* **On-demand launch** (``start`` / ``stop`` / ``status``) — Applio is a heavy
  Gradio app that nothing needs at boot, so it is no longer auto-started at
  login. Settings → System starts and stops it from any device that reaches
  EmptyOS. The launch runs Applio's own interpreter with
  ``app.py --port <port>`` and never ``--open``, so it does not pop a browser
  tab on the PC. Applio itself still binds 127.0.0.1: opening its page from
  another device needs a tailnet-only proxy to that port, not a wider bind
  (Applio has no login of its own).
* **The old voice-conversion HTTP client** (``available`` / ``models`` /
  ``convert``) — unchanged. It calls ``/health``, ``/models`` and ``/convert``,
  which a normal Applio launch does not serve (see the Applio row in
  ``docs/DEFERRED-WORK.md``). ``ui_running`` is the probe that matches a normal
  launch: the Gradio page at ``/``.
"""

from __future__ import annotations

import asyncio
import subprocess
import time
from pathlib import Path
from urllib.parse import urlparse

import aiohttp

from emptyos.headless import no_window_flags
from emptyos.sdk import BasePlugin

DEFAULT_PORT = 6969
LOG_NAME = "applio.log"
# A launch whose page has not answered by now is reported as stuck rather than
# "starting" forever. Measured boot on this machine: 35 s (2026-11-26).
STARTUP_TIMEOUT_S = 180


def launch_command(app_dir: Path, port: int) -> list[str]:
    """The argv that starts Applio's UI without opening a browser.

    Pure so a test can pin it: ``--open`` is what made every login pop a tab.
    """
    return [str(app_dir / "env" / "python.exe"), "app.py", "--port", str(port)]


class ApplioPlugin(BasePlugin):
    name = "applio"

    def __init__(self, kernel, manifest):
        super().__init__(kernel, manifest)
        self._session = None
        # The one process this plugin may stop. An Applio someone started by
        # hand is never ours to kill.
        self._proc: subprocess.Popen | None = None
        self._started_at = 0.0

    def _host(self) -> str:
        return self.config("host", "http://localhost:6969")

    def _port(self) -> int:
        try:
            return urlparse(self._host()).port or DEFAULT_PORT
        except ValueError:
            return DEFAULT_PORT

    def _app_dir(self) -> Path | None:
        launcher = self.config("launcher", "")
        return Path(launcher).parent if launcher else None

    @staticmethod
    def _installed(app_dir: Path | None) -> bool:
        if app_dir is None:
            return False
        return (app_dir / "app.py").is_file() and Path(launch_command(app_dir, 0)[0]).is_file()

    async def connect(self):
        self._session = aiohttp.ClientSession()
        # The probe only reports; a closed port costs ~2 s, and plugins connect
        # one after another before :9000 binds.
        self.spawn_background(self._report_availability(), label="applio probe")

    async def _report_availability(self):
        is_up = await self.available()
        if is_up:
            print(f"[Applio] Connected to {self._host()}")
        else:
            print(f"[Applio] Not reachable at {self._host()}")

    async def disconnect(self):
        if self._session:
            try:
                await self._session.close()
            except Exception:
                pass
            self._session = None
        await super().disconnect()

    async def available(self) -> bool:
        try:
            async with self._session.get(
                f"{self._host()}/health",
                timeout=aiohttp.ClientTimeout(total=2),
            ) as resp:
                return resp.status == 200
        except Exception:
            return False

    async def models(self) -> list[str]:
        """List available voice models."""
        try:
            async with self._session.get(f"{self._host()}/models") as resp:
                data = await resp.json()
                return data if isinstance(data, list) else data.get("models", [])
        except Exception:
            return []

    async def convert(
        self,
        audio_path: str,
        model: str = "",
        pitch: int = 0,
    ) -> str:
        """Convert voice in audio file. Returns path to converted audio."""
        payload = {"audio_path": audio_path}
        if model:
            payload["model"] = model
        if pitch:
            payload["pitch"] = pitch

        async with self._session.post(
            f"{self._host()}/convert",
            json=payload,
            timeout=aiohttp.ClientTimeout(total=120),
        ) as resp:
            if resp.status != 200:
                raise RuntimeError(f"Applio convert failed: {resp.status}")
            data = await resp.json()
            return data.get("path", data.get("output_path", ""))

    # ── On-demand launch ────────────────────────────────────────────────

    async def ui_running(self) -> bool:
        """Is Applio's web page answering? (What a normal launch serves.)"""
        try:
            async with self._session.get(
                f"{self._host()}/",
                timeout=aiohttp.ClientTimeout(total=2),
            ) as resp:
                return resp.status == 200
        except Exception:
            return False

    def _owned_alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    async def status(self) -> dict:
        up = await self.ui_running()
        owned = self._owned_alive()
        if up:
            state = "running"
        elif owned and time.monotonic() - self._started_at > STARTUP_TIMEOUT_S:
            state = "stuck"  # alive but its page never answered on our port
        elif owned:
            state = "starting"
        else:
            state = "stopped"
        return {
            "state": state,
            "owned": owned,
            "port": self._port(),
            "installed": self._installed(self._app_dir()),
        }

    async def start(self) -> dict:
        """Launch Applio in the background. Returns at once; poll ``status``."""
        if await self.ui_running():
            return {"ok": True, "state": "running"}
        if self._owned_alive():
            return {"ok": True, "state": "starting"}
        app_dir = self._app_dir()
        if app_dir is None:
            return {"ok": False, "error": "No launcher set ([plugins.applio] launcher in emptyos.toml)."}
        if not self._installed(app_dir):
            return {"ok": False, "error": f"Applio is not installed at {app_dir}."}
        argv = launch_command(app_dir, self._port())
        try:
            log = (app_dir / LOG_NAME).open("ab")
        except OSError:
            log = None
        try:
            self._proc = subprocess.Popen(  # noqa: ASYNC220 — returns immediately
                argv,
                cwd=str(app_dir),
                creationflags=no_window_flags(),
                stdout=log or subprocess.DEVNULL,
                stderr=subprocess.STDOUT if log else subprocess.DEVNULL,
            )
        except OSError as e:
            return {"ok": False, "error": f"Could not start Applio: {e}"}
        finally:
            # The child holds its own copy of the handle.
            if log is not None:
                log.close()
        self._started_at = time.monotonic()
        return {"ok": True, "state": "starting"}

    async def stop(self) -> dict:
        """Stop the Applio this plugin started — never one started by hand."""
        if not self._owned_alive():
            self._proc = None
            if await self.ui_running():
                return {
                    "ok": False,
                    "error": "Applio was started outside EmptyOS, so it is left running. Close it on the PC.",
                }
            return {"ok": True, "state": "stopped"}
        proc = self._proc
        ended = await asyncio.to_thread(_terminate_tree, proc)
        # A start() that ran while we waited owns a new process; keep its handle.
        if self._proc is proc:
            self._proc = None
        if not ended:
            return {"ok": False, "error": "Applio did not exit when asked. Close it on the PC."}
        return {"ok": True, "state": "stopped"}


def _terminate_tree(proc: subprocess.Popen) -> bool:
    """End ``proc`` and its descendants; True once ``proc`` has exited.

    Descendants come from psutil, which drops any process created before its
    claimed parent, so a stale parent id left by an unrelated orphan cannot
    pull that orphan in (``taskkill /T`` walks parent ids alone). ``proc``
    itself is killed through its Popen handle, which pins its PID.
    """
    import psutil

    if proc.poll() is not None:
        return True
    try:
        kids = psutil.Process(proc.pid).children(recursive=True)
    except psutil.Error:
        kids = []
    proc.kill()
    for child in kids:
        try:
            child.kill()
        except psutil.Error:
            pass
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        return False
    psutil.wait_procs(kids, timeout=5)
    return True
