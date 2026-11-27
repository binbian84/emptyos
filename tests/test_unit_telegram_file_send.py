"""Telegram file-send wiring — the guard is actually on every send path.

`tests/test_unit_telegram_outgoing.py` proves the guard refuses what it should.
That proves nothing about whether the plugin CALLS it: a send method that forgot
the guard would leave every one of those tests green while shipping any file on
disk. So these drive the real `send_photo` / `send_video` / `send_document` with
a fake HTTP session and assert two things per refusal — an error came back, and
**no request was made at all**.

`send_photo` predates the guard and was unguarded; it is covered here because
adding a guarded sibling while leaving an unguarded door open would be security
theatre.

Three properties a hostile review found unpinned in the first version:

- **the roots are output directories, not the whole vault** — a note under the
  vault root must be refused, or the guard is a filter over everything the user
  owns;
- **`file_roots` config is actually read** — the first version stubbed `config`
  to always return the default, so deleting the operator-extension lines kept
  every test green;
- **the token check runs before the file is opened** — asserting only "no request
  was made" passes for an implementation that opens (and leaks) the file first.

No daemon, no network — the session is a stub. Run:
    python -m pytest tests/test_unit_telegram_file_send.py -v
"""
from __future__ import annotations

import asyncio
import importlib.util
import sys
import types
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def plugin_mod():
    """Import plugins/telegram/plugin.py with its package-relative imports intact."""
    pkg = types.ModuleType("tg_pkg_under_test")
    pkg.__path__ = [str(REPO / "plugins" / "telegram")]
    sys.modules["tg_pkg_under_test"] = pkg
    for sub in ("bridge", "outgoing"):
        spec = importlib.util.spec_from_file_location(
            f"tg_pkg_under_test.{sub}", REPO / "plugins" / "telegram" / f"{sub}.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
    spec = importlib.util.spec_from_file_location(
        "tg_pkg_under_test.plugin", REPO / "plugins" / "telegram" / "plugin.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def json(self):
        return self._payload


class FakeSession:
    """Records posts instead of making them. `calls` empty == nothing left the box."""

    def __init__(self):
        self.calls: list[dict] = []

    def post(self, url, data=None, json=None, timeout=None):
        fields = []
        for f in getattr(data, "_fields", []):
            try:
                fields.append(f[0].get("name"))
            except Exception:
                pass
        # snapshot every uploaded file's bytes now: the plugin closes the
        # handles and deletes its temp dir as soon as the post returns
        files = {}
        for f in getattr(data, "_fields", []):
            if hasattr(f[2], "read"):
                files[f[0].get("name")] = f[2].read()
        self.calls.append({"url": url, "fields": fields, "data": data, "files": files})
        return FakeResponse({"ok": True, "result": {"message_id": 1}})


@pytest.fixture
def tg(plugin_mod, tmp_path):
    """A plugin whose vault has both an output subtree and ordinary notes."""
    vault = tmp_path / "vault"
    data = tmp_path / "data"
    media = vault / "70_Media" / "clips"
    media.mkdir(parents=True)
    (vault / "50_Journal").mkdir(parents=True)
    data.mkdir()
    (media / "take.mp4").write_bytes(b"\x00\x00fake mp4")
    (media / "shot.png").write_bytes(b"\x89PNG\x00fake")
    (media / "notes.md").write_text("nothing secret here", encoding="utf-8")
    (media / "leaky.md").write_text(
        "key sk-ant-" + "a" * 40, encoding="utf-8")  # check-secrets: ignore
    (vault / "50_Journal" / "private.md").write_text("a private note", encoding="utf-8")
    (data / "secrets").mkdir()
    (data / "secrets" / "token.json").write_text("{}", encoding="utf-8")

    kernel = types.SimpleNamespace(
        config=types.SimpleNamespace(notes_path=vault, data_dir=data))
    p = plugin_mod.TelegramPlugin.__new__(plugin_mod.TelegramPlugin)
    p.kernel = kernel
    p.manifest = {}
    p._config = {}
    p._token = "test-token"
    p._chat_id = "12345"
    p._session = FakeSession()
    # The plugin is built with __new__ (a real __init__ needs a kernel), so any
    # attribute __init__ would have set has to be set here. Missing
    # `_proactive_lock` raised AttributeError inside _proactive_record's
    # `except Exception`, which silently skipped every delivery record.
    p._proactive_lock = None
    p.config = lambda key, default=None: p._config.get(key, default)
    return p, vault, data


def run(coro):
    return asyncio.run(coro)


# --- the good paths still work --------------------------------------------

def test_send_video_posts_to_sendVideo(tg):
    p, vault, _ = tg
    out = run(p.send_video(str(vault / "70_Media" / "clips" / "take.mp4"), caption="a clip"))
    assert out.get("ok") is True
    assert len(p._session.calls) == 1
    call = p._session.calls[0]
    assert call["url"].endswith("/sendVideo")
    assert "video" in call["fields"] and "supports_streaming" in call["fields"]


def test_send_document_posts_to_sendDocument(tg):
    p, vault, _ = tg
    out = run(p.send_document(str(vault / "70_Media" / "clips" / "notes.md")))
    assert out.get("ok") is True
    assert p._session.calls[0]["url"].endswith("/sendDocument")


def test_send_photo_still_works(tg):
    p, vault, _ = tg
    out = run(p.send_photo(str(vault / "70_Media" / "clips" / "shot.png")))
    assert out.get("ok") is True
    assert p._session.calls[0]["url"].endswith("/sendPhoto")


def test_data_dir_is_a_root(tg):
    p, _, data = tg
    (data / "report.pdf").write_bytes(b"%PDF-1.4 \x00x")
    out = run(p.send_document(str(data / "report.pdf")))
    assert out.get("ok") is True


# --- the roots are output directories, not the whole vault -----------------

def test_an_ordinary_vault_note_is_not_sendable(tg):
    """The narrowing the user asked for: generated output, not every note."""
    p, vault, _ = tg
    out = run(p.send_document(str(vault / "50_Journal" / "private.md")))
    assert "outside the allowed roots" in out.get("error", "")
    assert p._session.calls == []


def test_file_roots_config_extends_the_roots(tg, tmp_path):
    """Pins that `[plugins.telegram] file_roots` is actually read — deleting
    that loop left every other test green."""
    p, _, _ = tg
    extra = tmp_path / "extra-out"
    extra.mkdir()
    (extra / "clip.mp4").write_bytes(b"\x00\x00x")
    assert "outside the allowed roots" in run(p.send_video(str(extra / "clip.mp4"))).get("error", "")
    p._config["file_roots"] = [str(extra)]
    assert run(p.send_video(str(extra / "clip.mp4"))).get("ok") is True


def test_max_file_mb_config_is_read(tg):
    p, vault, _ = tg
    p._config["max_file_mb"] = 0.000001  # 1 byte, once multiplied out
    out = run(p.send_video(str(vault / "70_Media" / "clips" / "take.mp4")))
    assert "over the" in out.get("error", "")
    assert p._session.calls == []


def test_a_vaultless_daemon_still_has_data_as_a_root(tg, plugin_mod, tmp_path):
    """`Config.notes_path` can be None; the roots must degrade, not crash."""
    p, _, data = tg
    p.kernel.config.notes_path = None
    (data / "clip.mp4").write_bytes(b"\x00\x00x")
    assert run(p.send_video(str(data / "clip.mp4"))).get("ok") is True


# --- refusals: an error AND no request -------------------------------------

@pytest.mark.parametrize("method,arg", [
    ("send_video", "outside.mp4"),
    ("send_document", "outside.md"),
    ("send_photo", "outside.png"),
])
def test_file_outside_roots_is_refused_on_every_method(tg, tmp_path, method, arg):
    p, _, _ = tg
    outside = tmp_path / arg
    outside.write_bytes(b"\x00x")
    out = run(getattr(p, method)(str(outside)))
    assert "refused" in out.get("error", "")
    assert p._session.calls == [], "a refused send must make no request"


def test_secrets_file_is_refused(tg):
    p, _, data = tg
    out = run(p.send_document(str(data / "secrets" / "token.json")))
    assert "refused" in out.get("error", "")
    assert p._session.calls == []


def test_secret_bearing_note_is_refused(tg):
    p, vault, _ = tg
    out = run(p.send_document(str(vault / "70_Media" / "clips" / "leaky.md")))
    assert "Anthropic API key" in out.get("error", "")
    assert p._session.calls == []


def test_caption_with_a_secret_is_refused(tg):
    p, vault, _ = tg
    out = run(p.send_video(
        str(vault / "70_Media" / "clips" / "take.mp4"),
        caption="token sk-ant-" + "a" * 40))  # check-secrets: ignore
    assert "caption flagged" in out.get("error", "")
    assert p._session.calls == []


def test_photo_method_refuses_a_video(tg):
    p, vault, _ = tg
    out = run(p.send_photo(str(vault / "70_Media" / "clips" / "take.mp4")))
    assert "not allowed for photo" in out.get("error", "")
    assert p._session.calls == []


def test_no_token_refuses_before_the_guard_runs(tg, tmp_path):
    """Ordering, measured: with no token, a path the guard would refuse must
    still come back as the TOKEN error — otherwise the check moved."""
    p, _, _ = tg
    p._token = ""
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"\x00x")
    out = run(p.send_video(str(outside)))
    assert out.get("error") == "no chat_id or token"
    assert p._session.calls == []


# --- the proactive gate ----------------------------------------------------

def _enable_proactive(data_root, **over):
    from emptyos.sdk import proactive

    policy = proactive.load_policy(data_root)
    policy.update({"enabled": True})
    policy.update(over)
    proactive.save_policy(data_root, policy)
    return policy


def test_quiet_hours_hold_a_file_push(tg):
    """A file is a phone notification like any other — one app looping over 40
    clips must not push 40 files at 03:00."""
    p, vault, data = tg
    _enable_proactive(data, quiet_start="00:00", quiet_end="23:59")
    out = run(p.send_video(str(vault / "70_Media" / "clips" / "take.mp4")))
    assert "proactive gate" in out.get("error", "")
    assert p._session.calls == [], "a held push must make no request"


def test_the_same_file_twice_is_deduped(tg):
    p, vault, data = tg
    _enable_proactive(data, quiet_start="", quiet_end="", min_gap_sec=0)
    clip = str(vault / "70_Media" / "clips" / "take.mp4")
    assert run(p.send_video(clip)).get("ok") is True
    second = run(p.send_video(clip))
    assert "proactive gate" in second.get("error", "")
    assert len(p._session.calls) == 1


def test_gate_disabled_sends_as_before(tg):
    """The gate ships off by default; that path must stay byte-for-byte."""
    p, vault, _ = tg
    out = run(p.send_video(str(vault / "70_Media" / "clips" / "take.mp4")))
    assert out.get("ok") is True and len(p._session.calls) == 1


def test_two_concurrent_sends_are_both_recorded(tg):
    """Each send carries its own record token. With one shared slot on the
    plugin, the second send overwrote the first and the first delivery was
    never counted — both files arrived, the counter moved once."""
    p, vault, data = tg
    _enable_proactive(data, quiet_start="", quiet_end="", min_gap_sec=0, daily_cap=100)
    clips = vault / "70_Media" / "clips"
    (clips / "a.mp4").write_bytes(b"\x00\x00a")
    (clips / "b.mp4").write_bytes(b"\x00\x00bb")

    async def both():
        return await asyncio.gather(
            p.send_video(str(clips / "a.mp4")), p.send_video(str(clips / "b.mp4")))

    results = run(both())
    assert all(r.get("ok") for r in results), results
    from emptyos.sdk import proactive

    day = proactive.load_state(data).get("day", {})
    assert day.get("kinds", {}).get("file") == 2, (
        f"both deliveries must be counted, got {day}")


# --- a video arrives at its real shape --------------------------------------
#
# sendVideo without width/height/duration shows as a SQUARE tile on the phone
# (2026-10-14: every 16:9 MV preview arrived square). These pin that the probe
# is wired into the send, not just that the helper works.

_HAS_FFMPEG = __import__("shutil").which("ffmpeg") and __import__("shutil").which("ffprobe")
needs_ffmpeg = pytest.mark.skipif(not _HAS_FFMPEG, reason="ffmpeg/ffprobe not on PATH")


def _posted(call) -> dict:
    """Field name -> value for one recorded multipart post."""
    out = {}
    for f in getattr(call["data"], "_fields", []):
        out[f[0].get("name")] = f[2]
    # every post carries chat_id: an empty read (aiohttp renamed `_fields`)
    # would make each "not in" assertion below pass on nothing
    assert "chat_id" in out, "could not read the posted form"
    return out


def _make_clip(path, w=320, h=180, seconds=2):
    import subprocess

    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    f"testsrc=size={w}x{h}:rate=24:duration={seconds}",
                    "-pix_fmt", "yuv420p", str(path)], check=True)


@needs_ffmpeg
def test_send_video_carries_width_height_duration_and_a_thumbnail(tg):
    p, vault, _ = tg
    clip = vault / "70_Media" / "clips" / "wide.mp4"
    _make_clip(clip, 320, 180, 2)
    out = run(p.send_video(str(clip)))
    assert out.get("ok") is True and "warning" not in out, out
    sent = _posted(p._session.calls[0])
    assert (sent.get("width"), sent.get("height"), sent.get("duration")) == ("320", "180", "2"), sent
    assert sent.get("thumbnail") == "attach://thumbfile"
    assert "thumbfile" in sent and "thumb" not in sent      # never the deprecated name


@needs_ffmpeg
def test_a_portrait_clip_is_sent_portrait(tg):
    p, vault, _ = tg
    clip = vault / "70_Media" / "clips" / "tall.mp4"
    _make_clip(clip, 180, 320, 1)
    run(p.send_video(str(clip)))
    sent = _posted(p._session.calls[0])
    assert (sent.get("width"), sent.get("height")) == ("180", "320"), sent


def test_rotation_metadata_swaps_the_shape(plugin_mod, monkeypatch, tmp_path):
    """A phone clip stored 1920x1080 with rotation -90 is shown 1080x1920."""
    import json as _json
    import subprocess

    vm = sys.modules["tg_pkg_under_test.video_meta"] if "tg_pkg_under_test.video_meta" in sys.modules else None
    if vm is None:
        spec = importlib.util.spec_from_file_location(
            "tg_pkg_under_test.video_meta", REPO / "plugins" / "telegram" / "video_meta.py")
        vm = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = vm
        spec.loader.exec_module(vm)
    payload = {"streams": [{"width": 1920, "height": 1080, "side_data_list": [{"rotation": -90}]}],
               "format": {"duration": "4.6"}}
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: types.SimpleNamespace(stdout=_json.dumps(payload)))
    assert vm.probe(tmp_path / "x.mp4") == ({"width": 1080, "height": 1920, "duration": 5}, 4.6)


def test_an_unprobeable_video_still_sends_and_says_so(tg):
    """No ffprobe / not a real video: send as before, but never silently square."""
    p, vault, _ = tg
    out = run(p.send_video(str(vault / "70_Media" / "clips" / "take.mp4")))
    assert out.get("ok") is True
    assert "square" in out.get("warning", ""), out
    assert "width" not in _posted(p._session.calls[0])


@needs_ffmpeg
def test_a_video_sent_as_a_document_is_not_probed(tg):
    """sendDocument has no width/height: a real clip sent as a file must go as-is.
    The clip is a real mp4 so a probe would SUCCEED if one ran — a fake file
    would fail the probe and pass this test for the wrong reason."""
    p, vault, _ = tg
    clip = vault / "70_Media" / "clips" / "as-file.mp4"
    _make_clip(clip, 320, 180, 1)
    out = run(p.send_document(str(clip)))
    sent = _posted(p._session.calls[0])
    assert out.get("ok") is True and "warning" not in out
    assert "width" not in sent and "thumbnail" not in sent and "thumbfile" not in sent


@needs_ffmpeg
def test_the_thumbnail_fits_the_bot_api_box(tg):
    """640x360 in: the posted JPEG is 320x180 (inside 320x320, aspect kept), under 200 kB."""
    import json as _json
    import subprocess

    p, vault, _ = tg
    clip = vault / "70_Media" / "clips" / "big.mp4"
    _make_clip(clip, 640, 360, 2)
    run(p.send_video(str(clip)))
    jpg = p._session.calls[0]["files"]["thumbfile"]
    got = vault / "posted-thumb.bin"
    got.write_bytes(jpg)
    # read with ffprobe (already required here), not Pillow — not a base dependency
    s = _json.loads(subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,width,height", "-of", "json", str(got)],
        capture_output=True, text=True, check=True).stdout)["streams"][0]
    assert (s["codec_name"], s["width"], s["height"]) == ("mjpeg", 320, 180), s
    assert len(jpg) < 200_000


@needs_ffmpeg
def test_a_concat_script_named_mp4_cannot_reach_a_refused_file(tg):
    """A text file called .mp4 is an ffconcat script to ffmpeg if the demuxer is
    picked by content; it would read secrets/clip.mp4, which the guard refuses."""
    p, _, data = tg
    _make_clip(data / "secrets" / "clip.mp4", 640, 360, 1)
    (data / "a.mp4").write_text("ffconcat version 1.0\nfile secrets/clip.mp4\n", encoding="utf-8")
    out = run(p.send_video(str(data / "a.mp4")))
    sent = _posted(p._session.calls[0])
    assert "width" not in sent and "thumbfile" not in p._session.calls[0]["files"], sent
    assert "square" in out.get("warning", "")


@needs_ffmpeg
def test_the_probe_reads_a_private_copy_not_the_path(tg, plugin_mod, monkeypatch):
    """ffprobe/ffmpeg must see the bytes the guard approved, from its handle:
    a path re-opened later can be a symlink swapped in since."""
    vm = sys.modules["tg_pkg_under_test.video_meta"]
    seen = []
    real = vm.describe
    monkeypatch.setattr(vm, "describe", lambda path, workdir: (seen.append(Path(path)), real(path, workdir))[1])
    p, vault, _ = tg
    clip = vault / "70_Media" / "clips" / "wide.mp4"
    _make_clip(clip, 320, 180, 1)
    run(p.send_video(str(clip)))
    assert len(seen) == 1 and seen[0].resolve() != clip.resolve()
    assert seen[0].parent.name.startswith("tg-video-")
    assert p._session.calls[0]["files"]["video"] == clip.read_bytes()   # the upload is untouched


def test_a_refused_file_is_never_probed(tg, plugin_mod, monkeypatch, tmp_path):
    import importlib

    vm = importlib.import_module("tg_pkg_under_test.video_meta")
    called = []
    monkeypatch.setattr(vm, "describe_handle", lambda *a, **k: called.append(a) or ({}, None, ""))
    p, _, _ = tg
    outside = tmp_path / "elsewhere.mp4"
    outside.write_bytes(b"\x00\x00fake")
    assert "error" in run(p.send_video(str(outside)))
    assert called == []


def test_a_missing_duration_is_left_out_not_invented(plugin_mod, monkeypatch, tmp_path):
    """A piped WebM records no duration; sending 1 s shows 0:01 on a 30 s clip."""
    import json as _json
    import subprocess

    vm = sys.modules["tg_pkg_under_test.video_meta"]
    payload = {"streams": [{"width": 1280, "height": 720}], "format": {}}
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: types.SimpleNamespace(stdout=_json.dumps(payload)))
    assert vm.probe(tmp_path / "x.webm") == ({"width": 1280, "height": 720}, None)


@needs_ffmpeg
def test_a_failed_thumbnail_is_reported_and_the_temp_dir_removed(tg, plugin_mod, monkeypatch, tmp_path):
    vm = sys.modules["tg_pkg_under_test.video_meta"]
    monkeypatch.setattr(vm, "thumbnail", lambda *a, **k: (_ for _ in ()).throw(ValueError("no frame")))
    made = []
    real_mkdtemp = plugin_mod.tempfile.mkdtemp
    monkeypatch.setattr(plugin_mod.tempfile, "mkdtemp",
                        lambda **k: made.append(real_mkdtemp(dir=tmp_path, **k)) or made[-1])
    p, vault, _ = tg
    clip = vault / "70_Media" / "clips" / "wide.mp4"
    _make_clip(clip, 320, 180, 1)
    out = run(p.send_video(str(clip)))
    assert "thumbnail" in out.get("warning", ""), out
    assert _posted(p._session.calls[0]).get("width") == "320"    # the shape still went
    assert made and not Path(made[0]).exists()


@needs_ffmpeg
def test_a_percent_in_the_name_and_a_very_short_clip_still_get_a_thumbnail(tg):
    p, vault, _ = tg
    clips = vault / "70_Media" / "clips"
    _make_clip(clips / "clip%d.mp4", 320, 180, 1)
    _make_clip(clips / "blink.mp4", 320, 180, 0.3)
    for name in ("clip%d.mp4", "blink.mp4"):
        p._session.calls.clear()
        out = run(p.send_video(str(clips / name)))
        assert "warning" not in out, (name, out)
        assert p._session.calls[0]["files"].get("thumbfile"), name


@needs_ffmpeg
def test_a_thumbnail_over_the_byte_limit_is_not_sent(tg, monkeypatch):
    vm = sys.modules["tg_pkg_under_test.video_meta"]
    monkeypatch.setattr(vm, "THUMB_MAX_BYTES", 50)
    p, vault, _ = tg
    clip = vault / "70_Media" / "clips" / "wide.mp4"
    _make_clip(clip, 320, 180, 1)
    out = run(p.send_video(str(clip)))
    assert "thumbnail" in out.get("warning", ""), out
    assert "thumbfile" not in p._session.calls[0]["files"]


@needs_ffmpeg
def test_the_demuxer_follows_the_extension_not_the_content(tmp_path):
    """Pinned by extension: content in another container under an .mp4 name is
    refused, so no content-picked demuxer (ffconcat, HLS) ever gets a say.
    The private copy alone already blocks the relative-path concat case."""
    import subprocess

    vm = sys.modules["tg_pkg_under_test.video_meta"]
    mkv = tmp_path / "real.mkv"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=24:duration=1",
                    "-pix_fmt", "yuv420p", str(mkv)], check=True)
    disguised = tmp_path / "disguised.mp4"
    disguised.write_bytes(mkv.read_bytes())
    assert vm.probe(mkv)[0]["width"] == 320          # the file itself is a fine video
    with pytest.raises(subprocess.CalledProcessError):
        vm.probe(disguised)


@needs_ffmpeg
def test_a_copy_failing_partway_still_uploads_the_whole_file(tg, monkeypatch):
    """The upload streams from the guarded handle's position. A copy that dies
    after one chunk must not leave it mid-file: that sends a truncated clip
    which Telegram may well accept."""
    vm = sys.modules["tg_pkg_under_test.video_meta"]
    monkeypatch.setattr(vm, "COPY_CHUNK", 4096)

    def dies_after_one_chunk(src, dst, length):
        dst.write(src.read(length))
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(vm.shutil, "copyfileobj", dies_after_one_chunk)
    p, vault, _ = tg
    clip = vault / "70_Media" / "clips" / "wide.mp4"
    _make_clip(clip, 320, 180, 2)
    assert clip.stat().st_size > 4096
    out = run(p.send_video(str(clip)))
    assert "copy failed" in out.get("warning", ""), out
    assert p._session.calls[0]["files"]["video"] == clip.read_bytes()


def test_no_ffmpeg_means_no_copy(tg, monkeypatch):
    vm = sys.modules["tg_pkg_under_test.video_meta"]
    monkeypatch.setattr(vm.shutil, "which", lambda name: None)
    copied = []
    monkeypatch.setattr(vm, "private_copy", lambda *a, **k: copied.append(a))
    p, vault, _ = tg
    out = run(p.send_video(str(vault / "70_Media" / "clips" / "take.mp4")))
    assert out.get("ok") is True and "not found" in out.get("warning", ""), out
    assert copied == []


def test_a_cancelled_send_waits_for_the_worker_before_cleaning_up(tg, plugin_mod, monkeypatch, tmp_path):
    """A thread cannot be cancelled. If the send's finally ran at once, it would
    close the handle under the worker and fail to delete the copy it is writing."""
    import time

    vm = sys.modules["tg_pkg_under_test.video_meta"]
    seen = []

    def slow_describe(fh, suffix, workdir):
        time.sleep(0.4)
        seen.append((fh.closed, workdir.exists()))
        (workdir / "clip.mp4").write_bytes(b"copy")
        return {}, None, ""

    monkeypatch.setattr(vm, "describe_handle", slow_describe)
    made = []
    real_mkdtemp = plugin_mod.tempfile.mkdtemp
    monkeypatch.setattr(plugin_mod.tempfile, "mkdtemp",
                        lambda **k: made.append(real_mkdtemp(dir=tmp_path, **k)) or made[-1])
    p, vault, _ = tg

    async def cancel_midway():
        task = asyncio.ensure_future(p.send_video(str(vault / "70_Media" / "clips" / "take.mp4")))
        await asyncio.sleep(0.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    run(cancel_midway())
    assert seen == [(False, True)], seen          # the worker finished with an open handle
    assert made and not Path(made[0]).exists()     # and its copy was then removed
    assert p._session.calls == []                  # nothing was sent
