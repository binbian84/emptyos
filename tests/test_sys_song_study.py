"""System tests: Song Study — analyse a song, write a lesson, keep it.

Acceptance criteria -> tests (spec 30_Resources/EmptyOS/grill/new-app-song-study-20261126-1759.md):
  AC1 analyse a valid file              -> test_analyse_known_progression (ground truth: a synthesized
                                           C-G-Am-F loop must come back as C major, I-V-vi-IV)
  AC2 environment missing               -> test_env_shape, test_page_shows_form_or_install_steps
  AC3 bad input refused / failed run is
      never listed as complete          -> test_analyse_refuses_non_audio, test_analyse_refuses_missing_file,
                                           test_analyse_needs_an_input, test_analyse_refuses_an_empty_upload,
                                           test_unreadable_audio_ends_failed
  AC4 lesson from analysis only         -> test_lesson_needs_a_finished_analysis,
                                           test_lesson_save_and_course_flow (llm, sandbox only)
  AC5 save to KB, re-save no duplicate  -> test_lesson_save_and_course_flow
  AC6 add to course keeps old lessons   -> test_lesson_save_and_course_flow
  AC7 list newest first + reopen        -> test_list_is_newest_first, test_detail_by_hash_route
  AC8 delete keeps the KB note          -> test_lesson_save_and_course_flow (delete reports the kept note)
Edge/regression: test_bad_ids_answer_in_band (a refused id must not 500); the Chinese-title id
assertion inside the analysis fixture (a CJK id was created but could never be opened).
"""

from __future__ import annotations

import re
import time
from pathlib import Path

import pytest

from helpers import TEST_PREFIX, assert_dict_response, assert_ok, is_sandbox_member_vault, requires_dep
from page_helpers import assert_no_js_errors

P = "/song-study"
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def env(http_client):
    return assert_dict_response(http_client.get(P + "/api/env", timeout=120),
                                required_keys=["ok", "python", "install", "note"])


@pytest.fixture(scope="module")
def require_env(env):
    if not env.get("ok"):
        pytest.skip(f"song analysis environment not installed: {env.get('error')}")
    return env


@pytest.fixture(scope="module")
def require_sandbox(http_client):
    """Writes to the KB and Learn: only on a sandbox member's throwaway vault, asked of the daemon."""
    vault = (assert_ok(http_client.get("/api/health")) or {}).get("vault_path") or ""
    if not vault or not is_sandbox_member_vault(Path(vault), ROOT):
        pytest.skip("writes a KB note and a Learn course; run against a sandbox member")


def _synth_progression(path):
    """20 s of C-G-Am-F (2 s per chord, bass on the root): the analysis's known answer."""
    import wave

    import numpy as np

    sr = 22050

    def tone(f, n):
        t = np.arange(n) / sr
        env = np.minimum(1, t * 40) * np.exp(-t * 1.2)
        return sum(a * np.sin(2 * np.pi * f * k * t) for k, a in ((1, 1.0), (2, 0.4), (3, 0.2))) * env

    def hz(m):
        return 440 * 2 ** ((m - 69) / 12)

    prog = [(48, [60, 64, 67]), (43, [59, 62, 67]), (45, [57, 60, 64]), (41, [57, 60, 65])]
    n = sr * 2
    y = np.concatenate([sum(tone(hz(m), n) for m in notes) * 0.25 + tone(hz(b), n) * 0.4
                        for _ in range(5) for b, notes in prog])
    y = y / np.abs(y).max() * 0.8
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes((y * 32767).astype("<i2").tobytes())


def _wait_done(http_client, sid, timeout=600):
    deadline = time.time() + timeout
    while time.time() < deadline:
        s = assert_ok(http_client.get(f"{P}/api/studies/{sid}"))
        if s.get("status") in ("done", "failed"):
            return s
        time.sleep(2)
    pytest.fail(f"analysis {sid} did not finish in {timeout}s")


def _start(http_client, path, title):
    started = assert_ok(http_client.post(P + "/api/analyze", json={"path": str(path), "title": title}))
    assert "error" not in started, started
    # A Chinese title once produced an id the routes refuse: created, never openable.
    assert started["id"].isascii(), started
    return started["id"]


@pytest.fixture(scope="module")
def progression_wav(tmp_path_factory):
    pytest.importorskip("numpy")
    wav = tmp_path_factory.mktemp("song-study") / "progression.wav"
    _synth_progression(wav)
    return wav


@pytest.fixture(scope="module")
def analysed(http_client, require_env, progression_wav):
    """One real analysis of the synthesized loop, shared read-only by the tests that read it."""
    sid = _start(http_client, progression_wav, TEST_PREFIX + "和弦进行")
    try:
        study = _wait_done(http_client, sid)
        yield study
    finally:
        http_client.delete(f"{P}/api/studies/{sid}")


@pytest.fixture(scope="module")
def failed_study(http_client, require_env, tmp_path_factory):
    """A file named like audio that holds no audio: the run must end failed, not complete."""
    bad = tmp_path_factory.mktemp("song-study-bad") / "not-really.wav"
    bad.write_bytes(b"RIFF" + b"\0" * 2000)
    sid = _start(http_client, bad, TEST_PREFIX + "broken")
    try:
        yield _wait_done(http_client, sid)
    finally:
        http_client.delete(f"{P}/api/studies/{sid}")


@pytest.mark.api
class TestSongStudyAPI:
    def test_env_shape(self, env):
        assert isinstance(env["ok"], bool)
        assert len(env["install"]) >= 2  # the banner always has a command to show

    def test_list_is_newest_first(self, http_client, analysed, failed_study):
        rows = assert_ok(http_client.get(P + "/api/studies"))["studies"]
        ours = [r["id"] for r in rows if r["id"] in (analysed["id"], failed_study["id"])]
        assert len(ours) == 2
        assert ours == sorted(ours, reverse=True)  # ids start with the creation timestamp
        created = [r["created"] for r in rows if r.get("created")]
        assert created == sorted(created, reverse=True)

    def test_analyse_needs_an_input(self, http_client, require_env):
        res = assert_ok(http_client.post(P + "/api/analyze", json={}))
        assert res.get("error") == "Choose a file or enter a path."

    def test_analyse_refuses_non_audio(self, http_client, require_env, tmp_path):
        bad = tmp_path / (TEST_PREFIX + "notes.txt")
        bad.write_text("not music", encoding="utf-8")
        res = assert_ok(http_client.post(P + "/api/analyze", json={"path": str(bad)}))
        assert "Not an audio file" in res.get("error", "")
        listed = assert_ok(http_client.get(P + "/api/studies"))["studies"]
        assert not any(TEST_PREFIX + "notes" in (s.get("title") or "") for s in listed)

    def test_analyse_refuses_missing_file(self, http_client, require_env, tmp_path):
        res = assert_ok(http_client.post(P + "/api/analyze", json={"path": str(tmp_path / "nope.flac")}))
        assert res.get("error", "").startswith("No file at")

    def test_analyse_refuses_an_empty_upload(self, http_client, require_env):
        res = assert_ok(http_client.post(P + "/api/analyze",
                                         files={"file": (TEST_PREFIX + "empty.mp3", b"", "audio/mpeg")}))
        assert res.get("error") == "The uploaded file is empty."

    def test_unreadable_audio_ends_failed(self, failed_study):
        assert failed_study["status"] == "failed"
        assert failed_study["error"]
        assert failed_study.get("analysis") is None and not failed_study.get("key")

    def test_lesson_needs_a_finished_analysis(self, http_client, failed_study):
        res = assert_ok(http_client.post(f"{P}/api/studies/{failed_study['id']}/lesson"))
        assert res.get("error") == "Analyse the song before writing a lesson."

    @pytest.mark.parametrize("sid", ["nul", "zzz-no-such-study", "a.", "con"])
    def test_bad_ids_answer_in_band(self, http_client, sid):
        for method, path in (("GET", ""), ("DELETE", ""), ("POST", "/lesson"), ("POST", "/save-note")):
            r = http_client.request(method, f"{P}/api/studies/{sid}{path}")
            assert r.status_code == 200, (method, path, r.status_code)
            assert "error" in r.json()

    def test_courses_shape(self, http_client):
        data = assert_ok(http_client.get(P + "/api/courses"))
        assert isinstance(data["courses"], list)
        assert data["default_id"] == "learning-from-songs"

    @requires_dep("numpy")
    def test_analyse_known_progression(self, analysed):
        assert analysed["status"] == "done", analysed.get("error")
        a = analysed["analysis"]
        assert a["key"]["name"] == "C major"
        # Every chord is held equally long, so the chords alone fit C major, A minor and F major:
        # the chord method must abstain, not vote (the whole-mix profile names the key).
        assert a["confidence"]["key"]["detail"]["chords"].startswith("tie: ")
        assert "C major" in a["confidence"]["key"]["detail"]["chords"]
        loops = [(l["chords"], l["roman"]) for l in a["loops"]]
        assert (["C", "G", "Am", "F"], ["I", "V", "vi", "IV"]) in loops
        assert a["confidence"]["chords"]["bass_agreement"] >= 0.9
        assert a["confidence"]["sections"]["coverage"] >= 0.9
        assert analysed["key"] == "C major"      # copied onto the list row
        assert not analysed.get("uploaded")        # a path is read in place, never copied


ROMAN_LOOP = re.compile(r"\bI\s*[–—-]\s*V\s*[–—-]\s*vi\s*[–—-]\s*IV\b")


@pytest.mark.llm
@requires_dep("numpy")
def test_lesson_save_and_course_flow(http_client, require_llm, require_env, require_sandbox, progression_wav):
    """AC4-AC6, AC8 end to end on a study of its own (the shared one stays for the UI tests)."""
    sid = _start(http_client, progression_wav, TEST_PREFIX + "flow")
    try:
        assert _wait_done(http_client, sid)["status"] == "done"
        first = assert_ok(http_client.post(f"{P}/api/studies/{sid}/lesson"))
        assert first.get("lesson_status") == "writing", first
        again = assert_ok(http_client.post(f"{P}/api/studies/{sid}/lesson"))
        assert again.get("error") == "A lesson is already being written."
        deadline = time.time() + 300
        while time.time() < deadline:
            s = assert_ok(http_client.get(f"{P}/api/studies/{sid}"))
            if s.get("lesson_status") in ("done", "failed"):
                break
            time.sleep(3)
        assert s["lesson_status"] == "done", s.get("lesson_error")
        lesson = s["lesson"]
        for heading in ("## The loops", "## Check by ear", "## Terms"):
            assert heading in lesson
        assert ROMAN_LOOP.search(lesson), "the lesson must teach the I-V-vi-IV loop it was given"

        saved = assert_ok(http_client.post(f"{P}/api/studies/{sid}/save-note"))
        assert saved.get("created") is True, saved
        again = assert_ok(http_client.post(f"{P}/api/studies/{sid}/save-note"))
        assert again.get("created") is False and again["slug"] == saved["slug"]

        cid = (TEST_PREFIX + "songs-" + sid).lower()
        added = assert_ok(http_client.post(f"{P}/api/studies/{sid}/add-to-course", json={"course_id": cid}))
        assert added.get("added") == ["read", "quiz"] and added.get("created") is True, added
        repeat = assert_ok(http_client.post(f"{P}/api/studies/{sid}/add-to-course", json={"course_id": cid}))
        assert repeat.get("added") == []
        course = assert_ok(http_client.get(f"/learn/api/courses/{cid}"))
        assert [(l["slug"], l["kind"]) for l in course["lessons"]] == [(saved["slug"], "read"), (saved["slug"], "quiz")]

        gone = assert_ok(http_client.delete(f"{P}/api/studies/{sid}"))
        assert gone.get("kb_slug_kept") == saved["slug"]
        assert "error" not in assert_ok(http_client.get(f"/kb/api/notes/{saved['slug']}"))
    finally:
        http_client.delete(f"{P}/api/studies/{sid}")


@pytest.mark.interactive
class TestSongStudyUI:
    def test_page_loads(self, page, base_url, page_errors):
        page.goto(base_url + P + "/")
        page.wait_for_selector("body[data-env]")
        assert_no_js_errors(page_errors)

    def test_page_shows_form_or_install_steps(self, page, base_url, env):
        page.goto(base_url + P + "/")
        page.wait_for_selector("body[data-env]")
        assert page.get_attribute("body", "data-env") == ("ok" if env["ok"] else "missing")
        assert page.is_disabled("#ss-go") is (not env["ok"])
        if not env["ok"]:
            assert "not installed" in page.inner_text("#env-banner")

    def test_settings_panel_opens(self, page, base_url):
        page.goto(base_url + P + "/")
        page.click(".btn-settings")
        page.wait_for_selector("#song-study-settings-panel", state="visible")
        assert "chord vocabulary" in page.inner_text("#song-study-settings-panel").lower()

    def test_submit_with_nothing_chosen_says_so(self, page, base_url, require_env):
        page.goto(base_url + P + "/")
        page.wait_for_selector("body[data-env='ok']")
        page.click("#ss-go")
        page.wait_for_selector(".eos-toast", timeout=3000)
        assert "Choose a file" in page.inner_text(".eos-toast")

    @requires_dep("numpy")
    def test_detail_by_hash_route(self, page, base_url, analysed, page_errors):
        page.goto(base_url + P + "/#" + analysed["id"])
        page.wait_for_selector("#ss-stats .eos-stat-card, #ss-stats [class*='stat']", timeout=8000)
        text = page.inner_text("#detail-view")
        assert "C major" in text and "I – V – vi – IV" in text
        page.click("text=← All songs")
        page.wait_for_selector("#list-view", state="visible")
        assert_no_js_errors(page_errors)
