"""restart.bat starts the daemon detached from its terminal tab.

WHY THIS EXISTS
---------------
On 2026-11-28 the :9000 daemon died twice without a log line. It ran in the
foreground of WezTerm's "restart daemons" tab, and WezTerm itself crashed
(a panic in its window code), taking every child process with it.
scripts/start_daemon_detached.py now starts the daemon with no console and
outside the terminal's job object, and follows its output from a file.

No daemon: the launcher is loaded as a plain module; the one real spawn runs a
tiny python child, never `emptyos start`.
"""

from __future__ import annotations

import importlib.util
import io
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
_PATH = REPO / "scripts" / "start_daemon_detached.py"


@pytest.fixture(scope="module")
def sdd():
    spec = importlib.util.spec_from_file_location("start_daemon_detached", _PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert callable(mod.spawn) and callable(mod.follow)
    return mod


class _FakePopen:
    """Records each call; raises the queued errors first."""

    def __init__(self, errors=()):
        self.calls: list[dict] = []
        self.errors = list(errors)

    def __call__(self, cmd, **kw):
        self.calls.append({"cmd": cmd, **kw})
        if self.errors:
            raise self.errors.pop(0)
        return object()


def _denied():
    e = OSError("Access is denied")
    e.winerror = 5
    return e


def test_windows_start_breaks_away_from_the_job(sdd, tmp_path):
    fake = _FakePopen()
    _, broke = sdd.spawn(["x"], tmp_path / "d.log", popen=fake, platform="win32")
    flags = fake.calls[0]["creationflags"]
    assert broke is True and len(fake.calls) == 1
    assert flags & sdd.DETACHED_PROCESS
    assert flags & sdd.CREATE_NEW_PROCESS_GROUP
    assert flags & sdd.CREATE_BREAKAWAY_FROM_JOB
    assert fake.calls[0]["stdin"] is subprocess.DEVNULL


def test_a_job_that_refuses_breakaway_still_gets_a_detached_daemon(sdd, tmp_path):
    fake = _FakePopen(errors=[_denied()])
    _, broke = sdd.spawn(["x"], tmp_path / "d.log", popen=fake, platform="win32")
    assert broke is False and len(fake.calls) == 2
    second = fake.calls[1]["creationflags"]
    assert second & sdd.DETACHED_PROCESS and not second & sdd.CREATE_BREAKAWAY_FROM_JOB


def test_any_other_start_failure_is_not_retried(sdd, tmp_path):
    fake = _FakePopen(errors=[FileNotFoundError("no python")])
    with pytest.raises(FileNotFoundError):
        sdd.spawn(["x"], tmp_path / "d.log", popen=fake, platform="win32")
    assert len(fake.calls) == 1


def test_posix_start_uses_a_new_session(sdd, tmp_path):
    fake = _FakePopen()
    _, broke = sdd.spawn(["x"], tmp_path / "d.log", popen=fake, platform="linux")
    assert broke is False and fake.calls[0]["start_new_session"] is True
    assert "creationflags" not in fake.calls[0]


def test_output_goes_to_the_log_with_a_start_header(sdd, tmp_path):
    log = tmp_path / "d.log"
    fake = _FakePopen()
    sdd.spawn(["python", "-m", "emptyos", "start"], log, popen=fake, platform="win32")
    assert fake.calls[0]["stderr"] is subprocess.STDOUT
    assert fake.calls[0]["stdout"].name == str(log)
    assert log.read_text(encoding="utf-8").startswith("===== start ")


def test_child_env_unbuffers_and_encodes_utf8(sdd):
    env = sdd.child_env({"PATH": "p"})
    assert env["PYTHONUNBUFFERED"] == "1" and env["PYTHONIOENCODING"] == "utf-8"
    assert env["PATH"] == "p"
    assert sdd.child_env({"PYTHONIOENCODING": "cp437"})["PYTHONIOENCODING"] == "cp437"


def test_rotate_keeps_exactly_one_previous_run(sdd, tmp_path):
    (tmp_path / sdd.LOG_NAME).write_text("run 2", encoding="utf-8")
    (tmp_path / sdd.PREV_LOG_NAME).write_text("run 1", encoding="utf-8")
    log, start = sdd.rotate_log(tmp_path)
    assert not log.exists() and start == 0
    assert (tmp_path / sdd.PREV_LOG_NAME).read_text(encoding="utf-8") == "run 2"


def test_a_log_that_cannot_be_moved_is_appended_to(sdd, tmp_path, monkeypatch):
    """A process that survived the kill still holds the file open: the daemon
    must start anyway, and the tab must show only this run's output."""
    (tmp_path / sdd.LOG_NAME).write_bytes(b"old run\n")

    def held(*a):
        raise PermissionError(13, "in use")

    monkeypatch.setattr(sdd.os, "replace", held)
    log, start = sdd.rotate_log(tmp_path)
    assert log.read_bytes() == b"old run\n" and start == len(b"old run\n")


class _Proc:
    def __init__(self, log: Path, lines: list[str], code: int = 3):
        self.log, self.lines, self.code = log, list(lines), code

    def poll(self):
        if self.lines:
            with self.log.open("a", encoding="utf-8", newline="") as f:
                f.write(self.lines.pop(0))
            return None
        # The last line lands as the process exits: follow must still print it.
        with self.log.open("a", encoding="utf-8", newline="") as f:
            f.write("last words\n")
        return self.code


def test_follow_prints_everything_including_output_written_at_exit(sdd, tmp_path):
    log = tmp_path / "d.log"
    log.write_text("", encoding="utf-8")
    out = io.StringIO()
    code = sdd.follow(log, _Proc(log, ["boot 1\n", "boot 2 中\n"]), out=out,
                      sleep=lambda s: None)
    assert code == 3
    assert out.getvalue() == "boot 1\nboot 2 中\nlast words\n"


def test_follow_starts_at_the_given_offset(sdd, tmp_path):
    log = tmp_path / "d.log"
    log.write_bytes(b"old run\n")
    out = io.StringIO()
    sdd.follow(log, _Proc(log, ["new\n"]), start=len(b"old run\n"), out=out,
               sleep=lambda s: None)
    assert out.getvalue() == "new\nlast words\n"


def test_follow_keeps_a_character_split_across_reads(sdd, tmp_path):
    log = tmp_path / "d.log"
    log.write_bytes(b"")
    zhong = "中".encode("utf-8")

    class _Split:
        parts = [zhong[:1], zhong[1:] + b"\n"]

        def poll(self):
            if self.parts:
                with log.open("ab") as f:
                    f.write(self.parts.pop(0))
                return None
            return 0

    out = io.StringIO()
    sdd.follow(log, _Split(), out=out, sleep=lambda s: None)
    assert out.getvalue() == "中\n"


def test_main_follows_from_where_this_run_starts(sdd, tmp_path, monkeypatch):
    """When the old log could not be moved, the tab must skip the old run."""
    seen = {}

    class _P:
        pid = 7

    monkeypatch.setattr(sdd, "rotate_log", lambda d: (tmp_path / "d.log", 123))
    monkeypatch.setattr(sdd, "spawn", lambda cmd, log: (_P(), True))
    monkeypatch.setattr(sdd, "in_job", lambda pid: False)
    monkeypatch.setattr(sdd, "follow", lambda log, proc, start: seen.setdefault("start", start) and 0)
    sdd.main()
    assert seen["start"] == 123


@pytest.mark.skipif(sys.platform != "win32", reason="Windows creation flags")
def test_a_real_detached_child_starts_and_writes_utf8(sdd, tmp_path):
    """The flags are ones Windows accepts from this process, whichever branch
    the job here takes, and a non-ASCII print reaches the file intact."""
    log = tmp_path / "d.log"
    proc, _ = sdd.spawn([sys.executable, "-c", "print('caf\\u00e9 \\u4e2d')"], log)
    assert proc.wait(timeout=30) == 0
    assert "café 中" in log.read_text(encoding="utf-8")


def test_describe_names_the_refused_breakaway(sdd):
    assert "outside the terminal's job" in sdd.describe(1, True, False)
    assert "STILL in the terminal's job" in sdd.describe(1, False, True)
    assert "survives" not in sdd.describe(1, False, True)


def test_restart_bat_starts_the_daemon_through_the_launcher():
    lines = [ln.strip() for ln in (REPO / "restart.bat").read_text(encoding="utf-8").splitlines()
             if ln.strip() and not ln.strip().upper().startswith("REM")]
    assert "python scripts\\start_daemon_detached.py" in lines
    # The bare foreground start survives only as the fallback branch.
    i = lines.index("python -m emptyos start")
    assert lines[i - 1] == ") else ("
