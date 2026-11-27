"""braindump — meeting-capture endpoints (system-audio loopback + mic).

Thin bridge between the optional `meeting-capture` service plugin (owns the
recording) and braindump's existing audio pipeline (owns transcribe → summarize
→ extract → review). A stopped recording lands as a `raw.wav` artifact and runs
through the *exact* same `_run_pipeline` path as an uploaded voice memo — so the
whole review UI downstream is unchanged.

Soft dependency: the plugin is looked up via ``get_optional`` — braindump loads
and works without it (the Meeting surface just stays hidden). Gated on
braindump's own dark flag; recording is explicit start/stop, never ambient.

Cross-module callers reach these via ``self.X`` after re-binding in app.py.
Do not import from ``.app`` (it imports us, which would cycle).
"""
from __future__ import annotations

import asyncio
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING

from emptyos.sdk import web_route

if TYPE_CHECKING:  # for type hints only
    from .app import BrainDumpApp  # noqa: F401


# ─── Bind to BrainDumpApp class as ───────────────────────────────────────────
#   _meeting_svc              = _meeting._meeting_svc
#   api_meeting_capabilities  = _meeting.api_meeting_capabilities
#   api_meeting_start         = _meeting.api_meeting_start
#   api_meeting_status        = _meeting.api_meeting_status
#   api_meeting_stop          = _meeting.api_meeting_stop
# Adding a new method here? Add a matching binding line in app.py.
# ─────────────────────────────────────────────────────────────────────────────


def _meeting_svc(self):
    """The meeting-capture plugin service, or None when absent/uninstalled."""
    return self.kernel.services.get_optional("meeting-capture")


@web_route("GET", "/api/meeting/capabilities")
async def api_meeting_capabilities(self, request):
    """UI probe on load: is the Meeting surface usable, and which sources.
    Never errors — a missing plugin just reports available=False."""
    if not self._enabled():
        return {"enabled": False, "available": False, "sources": []}
    svc = self._meeting_svc()
    if svc is None:
        return {"enabled": True, "available": False, "sources": []}
    try:
        info = await svc.devices()
    except Exception as e:
        return {"enabled": True, "available": False, "sources": [], "error": str(e)}
    return {"enabled": True, "available": bool(info.get("available")),
            "sources": info.get("sources", []), "recording": bool(info.get("recording"))}


@web_route("POST", "/api/meeting/start")
async def api_meeting_start(self, request):
    """Begin capturing system audio + mic. Body: {sources?: ["loopback","mic"]}."""
    if not self._enabled():
        return {"error": "disabled"}
    svc = self._meeting_svc()
    if svc is None:
        return {"error": "meeting capture unavailable"}
    try:
        body = await request.json()
    except Exception:
        body = {}
    sources = body.get("sources") if isinstance(body, dict) else None
    return await svc.start(sources=sources)


@web_route("GET", "/api/meeting/status")
async def api_meeting_status(self, request):
    svc = self._meeting_svc()
    if svc is None:
        return {"recording": False}
    return await svc.status()


@web_route("POST", "/api/meeting/stop")
async def api_meeting_stop(self, request):
    """Stop the recording, hand the WAV to the standard audio pipeline, and
    return a run_id the existing poll/review UI drives. The temp WAV is deleted
    once copied into the run dir (leave no trace outside the reviewable run)."""
    if not self._enabled():
        return {"error": "disabled"}
    svc = self._meeting_svc()
    if svc is None:
        return {"error": "meeting capture unavailable"}
    body = await self.safe_json(request) or {}
    separate_tracks = isinstance(body, dict) and body.get("separate_tracks") is True
    result = asyncio.get_running_loop().create_future()
    handoff = asyncio.Event()
    accepted = False
    interrupted = False

    async def prepare():
        stopped = await svc.stop(separate_tracks=True) if separate_tracks else await svc.stop()
        if not stopped.get("ok"):
            return {"error": stopped.get("error") or "capture failed"}
        run_id = await asyncio.to_thread(_store_recording, self, stopped)
        if run_id is None:
            return {"error": "empty recording"}
        return {"run_id": run_id, "status": "running", "duration_s": stopped.get("duration_s", 0),
                "sources": stopped.get("sources", [])}

    async def finish():
        nonlocal interrupted
        prepared = {}
        worker = asyncio.create_task(prepare())
        try:
            prepared = await asyncio.shield(worker)
            if not result.done():
                result.set_result(prepared)
            await handoff.wait()
        except asyncio.CancelledError:
            interrupted = True
            result.cancel()
            # A cancelled waiter cannot stop the file writes owned by to_thread.
            while not worker.done():
                try:
                    await asyncio.shield(worker)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
            if not worker.cancelled() and worker.exception() is None:
                prepared = worker.result()
            raise
        except Exception:
            if not result.done():
                result.set_result({"error": "Could not prepare the meeting recording."})
            raise
        finally:
            if prepared.get("run_id") and not accepted:
                await self._discard_capture(prepared["run_id"])

    # Keep ownership of capture files when the HTTP request is cancelled.
    owner = self.spawn_background(finish())
    owner.add_done_callback(lambda _: result.cancel())
    try:
        prepared = await result
        if interrupted:
            return {"error": "Meeting processing was interrupted."}
        if run_id := prepared.get("run_id"):
            sources = prepared["sources"]
            inputs = {
                "mode": "audio", "audio_artifact": "raw.wav",
                "audio_sources": [src for src in sources if src in ("mic", "loopback")] if separate_tracks else [],
            }
            self.spawn_background(self.emit("braindump:started", {"mode": "meeting"}))
            self._spawn_capture_work(run_id, self._run_pipeline(inputs, run_id=run_id))
            accepted = True
        return prepared
    finally:
        handoff.set()


def _store_recording(app, stopped: dict) -> str | None:
    mixed = Path(stopped["wav_path"])
    tracks = {
        src: Path(path) for src, path in stopped.get("track_paths", {}).items()
        if src in ("mic", "loopback")
    }
    try:
        audio = mixed.read_bytes()
        if not audio:
            return None
        handle = app.runs("runs").new()
        try:
            handle.write_artifact("raw.wav", audio)
        except OSError:
            handle.artifact("raw.wav").unlink(missing_ok=True)
            handle.dir.rmdir()
            raise
        for source, path in tracks.items():
            name = f"raw.{source}.wav"
            try:
                handle.write_artifact(name, path.read_bytes())
            except OSError:
                with suppress(OSError):
                    handle.artifact(name).unlink(missing_ok=True)
        return handle.run_id
    finally:
        for path in [mixed, *tracks.values()]:
            with suppress(OSError):
                path.unlink(missing_ok=True)


@web_route("GET", "/api/runs/{run_id}/audio-source-transcripts")
async def api_audio_source_transcripts(self, request):
    if not self._enabled():
        return {"error": "disabled"}
    run_id = request.path_params["run_id"]
    handle = self._capture_handle(run_id)
    run = handle.read_state() if handle is not None else None
    if not run or run.get("status") == "discarded":
        return {"error": "unknown run"}
    transcribe = (run.get("results") or {}).get("transcribe") or {}
    labels = {"mic": "Microphone", "loopback": "System audio"}
    tracks = []
    for row in transcribe.get("track_status") or []:
        source = row.get("source")
        if source in labels:
            text = handle.read_artifact(f"transcript.{source}.txt") if row.get("status") == "ready" else ""
            tracks.append({"source": source, "label": labels[source], "text": text or ""})
    return {"tracks": tracks}
