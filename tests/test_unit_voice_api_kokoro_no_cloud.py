"""A request for local speech (Kokoro or XTTS) never reaches edge-tts (cloud) — improv plan T2, EmptyOS rule 18.

Before: the voice-api service sent every Kokoro request through `_tts_kokoro_or_fallback`, which called edge-tts
whenever Kokoro raised, even for an explicit `engine: "kokoro"`; the XTTS provider sent no engine, so an
unregistered voice went straight to edge; and the Kokoro provider sent no engine at all. Now the service enforces
a named local engine BEFORE synthesising anything (an error, never edge; an unknown engine is refused), both
providers name their engine, and the plugin additionally refuses an answer edge made (which only detects an old
service: by then the text has left).
"""
from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ------------------------------------------------------------------------------------------- the service
def _server(monkeypatch, kokoro_ok):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    monkeypatch.delenv("VOICE_API_TOKEN", raising=False)
    srv = _load("voice_api_server_t2", ROOT / "services" / "voice-api" / "server.py")
    calls = {"edge": 0, "kokoro": [], "xtts": []}

    async def kokoro(text, voice, speed, language=""):
        calls["kokoro"].append(voice)
        if not kokoro_ok:
            raise RuntimeError("kokoro model files not found")
        return {"path": "k.mp3", "audio_path": "k.mp3", "engine": "kokoro", "voice": voice}

    async def edge(text, voice, speed):
        calls["edge"] += 1
        return {"path": "edge.mp3", "audio_path": "edge.mp3", "engine": "edge", "voice": voice}

    async def xtts(text, info, speed):
        calls["xtts"].append(info["id"])
        return {"path": "x.wav", "audio_path": "x.wav", "engine": "xtts"}

    monkeypatch.setattr(srv, "_tts_kokoro", kokoro)
    monkeypatch.setattr(srv, "_tts_edge", edge)
    monkeypatch.setattr(srv, "_tts_xtts", xtts)
    monkeypatch.setattr(srv, "_load_custom_voices", lambda: {"my-clone": {"id": "my-clone"}})
    from starlette.testclient import TestClient
    return TestClient(srv.app), calls


@pytest.fixture
def failing(monkeypatch):
    return _server(monkeypatch, kokoro_ok=False)


@pytest.fixture
def working(monkeypatch):
    return _server(monkeypatch, kokoro_ok=True)


@pytest.mark.parametrize("body", [
    {"text": "hello", "engine": "kokoro"},
    {"text": "hello", "engine": "KOKORO", "voice": "af_heart"},
    {"text": "hello", "voice": "af_heart"},                     # a Kokoro voice id names Kokoro too
    {"text": "hello", "voice": "kokoro:af_heart"},
    {"text": "hello", "voice": "Kokoro:af_heart"},              # the prefix in any case
    {"text": "hello", "voice": "kokoro:"},                      # Kokoro's default voice
])
def test_a_failed_kokoro_request_is_an_error_not_a_cloud_call(failing, body):
    client, calls = failing
    r = client.post("/tts", json=body)
    assert len(calls["kokoro"]) == 1, "the request never reached Kokoro: the test does not exercise the path"
    assert calls["edge"] == 0
    assert r.status_code == 503 and "kokoro failed" in r.json()["error"]


@pytest.mark.parametrize("body, voice", [
    ({"text": "hello", "engine": "kokoro"}, None),
    ({"text": "hello", "engine": "kokoro", "voice": "kokoro:zf_xiaoxiao"}, "zf_xiaoxiao"),
    ({"text": "hello", "engine": "kokoro", "voice": "af_heart"}, "af_heart"),
    ({"text": "hello", "voice": "KOKORO:bm_george"}, "bm_george"),
])
def test_a_working_kokoro_request_speaks_with_the_voice_asked_for(working, body, voice):
    client, calls = working
    r = client.post("/tts", json=body)
    assert r.status_code == 200 and r.json()["engine"] == "kokoro"
    assert calls["kokoro"] == [voice] and calls["edge"] == 0


@pytest.mark.parametrize("body, status", [
    ({"text": "hello", "engine": "kokor"}, 400),                         # a typo of a local engine
    ({"text": "hello", "engine": "local", "voice": "emma"}, 400),
    ({"text": "hello", "engine": "kokoro", "voice": "en-US-AriaNeural"}, 400),   # not a Kokoro voice
    ({"text": "hello", "engine": "xtts", "voice": "emma"}, 404),           # not a registered clone
    ({"text": "hello", "engine": "xtts"}, 404),
])
def test_a_named_local_engine_that_cannot_speak_is_refused_before_any_send(working, body, status):
    client, calls = working
    r = client.post("/tts", json=body)
    assert r.status_code == status
    assert calls == {"edge": 0, "kokoro": [], "xtts": []}


@pytest.mark.parametrize("body", [{"text": "hello", "engine": "xtts", "voice": "my-clone"},
                                  {"text": "hello", "voice": "my-clone"}])      # a registered clone, no engine
def test_a_registered_xtts_voice_is_spoken_by_xtts(working, body):
    client, calls = working
    r = client.post("/tts", json=body)
    assert r.status_code == 200 and r.json()["engine"] == "xtts"
    assert calls == {"edge": 0, "kokoro": [], "xtts": ["my-clone"]}


def test_a_null_voice_is_read_as_no_voice(working):
    client, calls = working
    r = client.post("/tts", json={"text": "hello", "voice": None})
    assert r.status_code == 200 and calls["kokoro"] == [None] and calls["edge"] == 0


def test_the_real_xtts_path_marks_its_answer(monkeypatch, tmp_path):
    """The provider refuses an XTTS answer without engine "xtts", so the service's own XTTS code must say it."""
    pytest.importorskip("fastapi")
    srv = _load("voice_api_server_t2x", ROOT / "services" / "voice-api" / "server.py")
    ref = tmp_path / "ref.wav"
    ref.write_bytes(b"RIFF")

    class FakeXTTS:
        def tts_to_file(self, text, file_path, speaker_wav, language, speed):
            Path(file_path).write_bytes(b"RIFF")

    monkeypatch.setattr(srv, "get_xtts", lambda: FakeXTTS())
    monkeypatch.setattr(srv, "AUDIO_DIR", tmp_path)
    out = asyncio.run(srv._tts_xtts("hello", {"reference": str(ref), "language": "en"}, 1.0))
    assert out["engine"] == "xtts" and Path(out["path"]).exists()


def test_a_form_post_is_held_to_the_same_rule(failing):
    client, calls = failing
    r = client.post("/tts", data={"text": "hello", "engine": "kokoro"})
    assert (r.status_code, calls["edge"], len(calls["kokoro"])) == (503, 0, 1)


def test_edge_is_reached_only_when_asked_for_or_by_an_edge_voice_or_the_unnamed_default(failing):
    """The service's own API: engine "edge", any other voice string with no engine (read as an Edge voice name,
    typos included), or no engine and no voice (Kokoro first, then the old fallback). The capability's
    providers never send these shapes: both always name their engine."""
    client, calls = failing
    assert client.post("/tts", json={"text": "hello", "engine": "edge"}).status_code == 200
    assert client.post("/tts", json={"text": "hello", "voice": "en-US-AriaNeural"}).status_code == 200
    assert client.post("/tts", json={"text": "hello"}).status_code == 200
    assert calls["edge"] == 3 and len(calls["kokoro"]) == 1


# ------------------------------------------------------------------------------------------ the provider
class _Resp:
    def __init__(self, status, data):
        self.status, self._data = status, data

    async def json(self):
        return self._data

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class _Session:
    def __init__(self, status, data):
        self.status, self.data, self.posts = status, data, []

    def post(self, url, json=None, headers=None, timeout=None):
        self.posts.append(json)
        return _Resp(self.status, self.data)


def _plugin(status, data):
    mod = _load("voice_api_plugin_t2", ROOT / "plugins" / "voice-api" / "plugin.py")
    plugin = object.__new__(mod.VoiceAPIPlugin)
    plugin._session = _Session(status, data)
    plugin._host = lambda: "http://127.0.0.1:8602"
    plugin._auth_headers = lambda: {}
    provider = object.__new__(mod.KokoroTTSProvider)
    provider.plugin = plugin
    provider.host = plugin._host()
    return mod, plugin, provider


@pytest.mark.parametrize("voice, sent", [("emma", "af_heart"), ("kokoro:zf_xiaoxiao", "zf_xiaoxiao"),
                                         ("KOKORO:bm_george", "bm_george"), ("af_bella", "af_bella"), ("", None)])
def test_the_provider_asks_for_kokoro_by_name(voice, sent):
    _, plugin, provider = _plugin(200, {"path": "k.mp3", "engine": "kokoro"})
    assert asyncio.run(provider.execute(text="hello", voice=voice)) == "k.mp3"
    (payload,) = plugin._session.posts
    assert payload["engine"] == "kokoro" and payload.get("voice") == sent


@pytest.mark.parametrize("engine", ["edge", None, "xtts"])
def test_the_provider_refuses_audio_kokoro_did_not_make(engine):
    """An older service that still falls back answers 200 with engine "edge": the provider must not hand that
    file on as if Kokoro had spoken."""
    data = {"path": "x.mp3"} | ({"engine": engine} if engine else {})
    _, _, provider = _plugin(200, data)
    with pytest.raises(RuntimeError, match="refused"):
        asyncio.run(provider.execute(text="hello"))


def test_the_xtts_provider_names_its_engine_and_refuses_any_other_answer():
    mod, plugin, _ = _plugin(200, {"path": "x.wav", "engine": "xtts"})
    xtts = object.__new__(mod.XTTSProvider)
    xtts.plugin = plugin
    assert asyncio.run(xtts.execute(text="hello", voice="my-clone")) == "x.wav"
    assert plugin._session.posts[-1] == {"text": "hello", "voice": "my-clone", "engine": "xtts"}
    for answer in ({"path": "e.mp3", "engine": "edge"}, {"path": "x.wav"}):
        plugin._session.data = answer
        with pytest.raises(RuntimeError, match="refused"):
            asyncio.run(xtts.execute(text="hello", voice="my-clone"))


def test_an_edge_answer_is_refused_even_when_no_engine_is_expected():
    """_tts_post's floor for any future caller that names no engine: the service's cloud engine is never
    passed off as local."""
    _, plugin, _ = _plugin(200, {"path": "e.mp3", "engine": "edge"})
    with pytest.raises(RuntimeError, match="refused"):
        asyncio.run(plugin._tts_post({"text": "hello"}))
    plugin._session.data = {"path": "k.mp3", "engine": "kokoro"}
    assert asyncio.run(plugin._tts_post({"text": "hello"})) == "k.mp3"


def test_a_service_error_carries_its_reason():
    _, _, provider = _plugin(503, {"error": "kokoro failed: no model"})
    with pytest.raises(RuntimeError, match=r"503 \(kokoro failed: no model\)"):
        asyncio.run(provider.execute(text="hello"))
