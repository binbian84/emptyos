"""A weight load refused while system commit is exhausted is retried; nothing else is.

On 2026-11-17 07:02-07:04 three of four podcast renders (four different
prompts) failed with ``hostbuf_file_reader_read failed``, each within 2 s of a
Windows Resource-Exhaustion (2004) event: ComfyUI and Ollama's llama-server
loading together against a 111.7 GB commit limit. comfy-aimdo raises that
string whenever its native read of a weight file returns False, so a damaged
model file raises it too. ``_submit_and_poll`` therefore resubmits only when
the message matches AND measured commit is at the retry floor, after evicting
Ollama and unloading ComfyUI's models (keeping its node cache).

The error record below is the shape ComfyUI's /history returned for prompt
48d88c30 that morning (traceback trimmed).
"""

from __future__ import annotations

import asyncio
import importlib.util
import types
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[1] / "plugins" / "comfyui" / "plugin.py"


@pytest.fixture(scope="module")
def mod():
    spec = importlib.util.spec_from_file_location("eos_comfy_load_retry_test", PLUGIN)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _error_entry(message: str) -> dict:
    return {
        "outputs": {},
        "status": {
            "status_str": "error",
            "completed": False,
            "messages": [
                ["execution_start", {"prompt_id": "p", "timestamp": 1}],
                ["execution_cached", {"nodes": [], "prompt_id": "p", "timestamp": 2}],
                ["execution_error", {
                    "prompt_id": "p",
                    "node_id": "3",
                    "node_type": "KSampler",
                    "executed": ["4", "7", "10", "5", "6"],
                    "exception_message": message,
                    "exception_type": "RuntimeError",
                    "traceback": ["  File \"execution.py\", line 545, in execute\n"],
                }],
            ],
        },
    }


LOAD_FAILURE = "hostbuf_file_reader_read failed\n"
SLICE_FAILURE = "HostBuffer.read_file_slice failed\n"
IMAGE = {"filename": "eos_00001_.png", "subfolder": "", "type": "output"}
SUCCESS = {"outputs": {"9": {"images": [IMAGE]}}}


class _Response:
    def __init__(self, payload):
        self.payload = payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_a):
        return False

    async def json(self):
        return self.payload


class _Session:
    """One scripted /history entry per submission; records every call in order."""

    def __init__(self, entries, events):
        self.entries = list(entries)
        self.events = events
        self.submitted = 0
        self.free_bodies = []
        self.current = None

    def post(self, url, json=None, **_kw):
        if url.endswith("/free"):
            self.free_bodies.append(json)
            self.events.append("free")
            return _Response({})
        self.submitted += 1
        self.events.append("submit")
        self.current = self.entries.pop(0)
        return _Response({"prompt_id": f"p{self.submitted}"})

    def get(self, url, **_kw):
        prompt_id = url.rsplit("/", 1)[-1]
        return _Response({prompt_id: self.current})


class _Syslog:
    def __init__(self):
        self.lines = []

    def _record(self, source, message, **_kw):
        self.lines.append(message)

    debug = info = warn = warning = error = _record


class _Health:
    def __init__(self, events):
        self.events = events
        self.calls = []

    async def gpu_free(self, targets=None):
        self.calls.append(targets)
        self.events.append("evict")
        return {}


DELAYS = (7.0, 11.0)  # distinct, non-zero, and not the defaults


@pytest.fixture
def events():
    return []


@pytest.fixture
def sleeps(monkeypatch, events):
    waited = []

    async def fake_sleep(seconds):
        if seconds:  # poll_interval=0 sleeps are polling, not retry waits
            waited.append(seconds)
            events.append(f"sleep {seconds:g}")

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    return waited


@pytest.fixture
def commit(monkeypatch):
    """Set the measured commit percentage the retry gate sees."""
    import emptyos.memstat as memstat

    state = {"pct": 99.0}

    def fake():
        return {} if state["pct"] is None else {"commit_pct": state["pct"]}

    monkeypatch.setattr(memstat, "memory_pressure", fake)
    return state


def _plugin(mod, session, health=None, config=None):
    p = mod.ComfyUIPlugin.__new__(mod.ComfyUIPlugin)
    p._session = session
    p._host = lambda: "http://comfy.test"
    p._config = {"load_retry_delays": list(DELAYS), **(config or {})}
    services = {"health": health} if health else {}
    p.kernel = types.SimpleNamespace(syslog=_Syslog(), services=services)
    return p


def _run(p):
    return asyncio.run(p._submit_and_poll({"1": {}}, output_keys=("images",), poll_interval=0))


@pytest.mark.parametrize("message", [LOAD_FAILURE, SLICE_FAILURE])
def test_a_load_refused_under_high_commit_is_resubmitted_after_relief(
    mod, sleeps, commit, events, message
):
    session = _Session([_error_entry(message), SUCCESS], events)
    p = _plugin(mod, session, _Health(events))

    assert _run(p) == IMAGE
    # Relief comes BEFORE the wait, so the wait gives the freed memory time to settle.
    assert events == ["submit", "evict", "free", f"sleep {DELAYS[0]:g}", "submit"]
    # Unload only: free_memory would reset ComfyUI's node cache and make a
    # video retry recompute its finished stages.
    assert session.free_bodies == [{"unload_models": True}]


def test_retries_are_bounded_with_relief_and_each_configured_wait(mod, sleeps, commit, events):
    session = _Session([_error_entry(LOAD_FAILURE)] * 10, events)
    health = _Health(events)
    p = _plugin(mod, session, health)

    assert _run(p) is None
    assert session.submitted == len(DELAYS) + 1
    assert sleeps == list(DELAYS)
    assert health.calls == [("ollama",)] * len(DELAYS)
    assert len(session.free_bodies) == len(DELAYS)
    assert any("exhausted at the first failure" in line for line in p.kernel.syslog.lines)


def test_the_same_error_with_commit_low_is_not_retried(mod, sleeps, commit, events):
    # A damaged weight file raises the identical string; with memory to spare,
    # rendering it again would only fail again.
    commit["pct"] = 60.0
    session = _Session([_error_entry(LOAD_FAILURE), SUCCESS], events)
    health = _Health(events)
    p = _plugin(mod, session, health)

    assert _run(p) is None
    assert session.submitted == 1 and health.calls == [] and sleeps == []
    assert any("check the model file" in line for line in p.kernel.syslog.lines)


def test_unmeasurable_commit_is_not_read_as_pressure(mod, sleeps, commit, events):
    commit["pct"] = None
    session = _Session([_error_entry(LOAD_FAILURE), SUCCESS], events)
    p = _plugin(mod, session, _Health(events))

    assert _run(p) is None
    assert session.submitted == 1


@pytest.mark.parametrize("pct, retried", [(92.0, True), (91.9, False)])
def test_the_default_floor_is_92_inclusive(mod, sleeps, commit, events, pct, retried):
    commit["pct"] = pct
    session = _Session([_error_entry(LOAD_FAILURE), SUCCESS], events)
    p = _plugin(mod, session, _Health(events))

    assert (_run(p) == IMAGE) is retried
    assert session.submitted == (2 if retried else 1)


def test_the_first_reading_decides_even_after_eviction_lowers_commit(
    mod, sleeps, commit, events, monkeypatch
):
    # Evicting Ollama drops commit ~9 points here, so a re-reading would fall
    # under the floor and blame the model file for a memory failure.
    import emptyos.memstat as memstat

    readings = iter([99.0, 80.0, 80.0])
    monkeypatch.setattr(memstat, "memory_pressure", lambda: {"commit_pct": next(readings)})
    session = _Session([_error_entry(LOAD_FAILURE)] * 5, events)
    p = _plugin(mod, session, _Health(events))

    assert _run(p) is None
    assert session.submitted == len(DELAYS) + 1
    assert not any("check the model file" in line for line in p.kernel.syslog.lines)
    assert any("exhausted at the first failure" in line for line in p.kernel.syslog.lines)


def test_a_bad_floor_setting_falls_back_to_the_default(mod, sleeps, commit, events):
    commit["pct"] = 95.0
    session = _Session([_error_entry(LOAD_FAILURE), SUCCESS], events)
    p = _plugin(mod, session, _Health(events), config={"load_retry_min_commit_pct": "high"})

    assert _run(p) == IMAGE


def test_the_commit_floor_is_configurable(mod, sleeps, commit, events):
    commit["pct"] = 88.0
    session = _Session([_error_entry(LOAD_FAILURE), SUCCESS], events)
    p = _plugin(mod, session, _Health(events), config={"load_retry_min_commit_pct": 85})

    assert _run(p) == IMAGE
    assert session.submitted == 2


def test_another_failed_error_is_not_resubmitted(mod, sleeps, commit, events):
    # Contains "failed" and runs under high commit, so only the marker match
    # can keep it from being retried.
    session = _Session([_error_entry("CUDA error: an illegal memory access failed\n")] * 3, events)
    health = _Health(events)
    p = _plugin(mod, session, health)

    assert _run(p) is None
    assert session.submitted == 1
    assert health.calls == [] and session.free_bodies == []
    # The real cause reaches the syslog instead of "check the output directory".
    assert any("illegal memory access" in line for line in p.kernel.syslog.lines)


def test_an_execution_error_stops_polling_at_once(mod, sleeps, commit, events):
    # An error is final (ComfyUI writes outputs and status together under one
    # mutex); the old path waited out 20 more polls before giving up.
    session = _Session([_error_entry("boom")], events)
    p = _plugin(mod, session)
    calls = {"n": 0}
    real_get = session.get

    def counting_get(url, **kw):
        calls["n"] += 1
        return real_get(url, **kw)

    session.get = counting_get
    assert _run(p) is None
    assert calls["n"] == 1


def test_a_retry_without_a_health_service_still_unloads_comfyui(mod, sleeps, commit, events):
    session = _Session([_error_entry(LOAD_FAILURE), SUCCESS], events)
    p = _plugin(mod, session, health=None)

    assert _run(p) == IMAGE
    assert session.free_bodies == [{"unload_models": True}]


def test_bad_configured_delays_fall_back_to_the_defaults(mod):
    p = _plugin(mod, None, config={"load_retry_delays": ["soon", "later"]})
    assert p._load_retry_delays() == mod.ComfyUIPlugin._LOAD_RETRY_DELAYS
    p = _plugin(mod, None, config={"load_retry_delays": [-5, 30]})
    assert p._load_retry_delays() == (0.0, 30.0)


def test_a_success_never_touches_the_retry_machinery(mod, sleeps, commit, events):
    session = _Session([SUCCESS], events)
    health = _Health(events)
    p = _plugin(mod, session, health)
    del p._config  # nothing on the success path may read config

    assert _run(p) == IMAGE
    assert events == ["submit"]
