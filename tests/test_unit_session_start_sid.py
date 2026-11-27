"""The SessionStart hooks print `session: #<sid8>` — the only way a session
learns its own id, which a plan-row claim records (`.claude/rules/session-plans.md`).

Runs the real hook scripts as subprocesses with a hook payload on stdin, against
an empty project dir, so no vault or daemon is involved.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
from hook_common import session_tag  # noqa: E402

SID = "70b339b6-4caa-4074-99ca-43760fe62115"


@pytest.mark.parametrize("raw,want", [
    (SID, "#70b339b6"),
    ("70B339B6-4CAA", "#70b339b6"),
    ("", ""),
    (None, ""),
    ("not-a-uuid-at-all", ""),   # refused, never truncated into a wrong tag
    ("70b339", ""),              # too short
    ("70b339b6zzzz", ""),        # 8 hex then garbage: not an id, so not truncated into one
    # Codex thread ids are UUIDv7: the first 8 are a timestamp shared by every
    # thread opened that minute, so the tag is the random last 8.
    ("01a1394f-b858-75a3-82ab-70ee83e09c50", "#83e09c50"),
    ("rollout-2026-10-14T18-28-08-01a1394f-b858-75a3-82ab-70ee83e09c50", "#83e09c50"),
    # A long thread continues in `<thread>_<segment>`: the thread is the session.
    ("rollout-2026-09-06T23-16-20-01a074d0-0cc1-7ec1-9be5-f99c70190a57_"
     "01a076dc-d8c4-79d2-b924-ecb5a29440be", "#70190a57"),
    # A v4 id inside a longer name keeps the v4 rule (first 8), as the hook does.
    ("rollout-2026-10-14T18-28-08-70b339b6-4caa-4074-99ca-43760fe62115", "#70b339b6"),
])
def test_session_tag(raw, want):
    assert session_tag({"session_id": raw}) == want


def test_session_tag_without_payload():
    assert session_tag(None) == ""


def _run(script: str, payload: dict, root: Path) -> str:
    env = {**os.environ, "CLAUDE_PROJECT_DIR": str(root), "PYTHONIOENCODING": "utf-8"}
    out = subprocess.run([sys.executable, str(SCRIPTS / script)], input=json.dumps(payload),
                         capture_output=True, text=True, env=env, timeout=60, encoding="utf-8")
    assert out.returncode == 0, out.stderr
    return out.stdout


def test_startup_brief_prints_the_session_line_even_with_nothing_else(tmp_path):
    ctx = json.loads(_run("session_start_brief.py", {"session_id": SID}, tmp_path))
    assert "session: #70b339b6" in ctx["hookSpecificOutput"]["additionalContext"]


def test_startup_brief_stays_silent_with_no_session_and_nothing_to_say(tmp_path):
    assert _run("session_start_brief.py", {}, tmp_path).strip() == ""


def test_compaction_refresh_keeps_the_session_line(tmp_path):
    ctx = json.loads(_run("session_start_refresh.py", {"session_id": SID}, tmp_path))
    assert "session: #70b339b6" in ctx["hookSpecificOutput"]["additionalContext"]


def test_compaction_refresh_omits_the_line_rather_than_a_placeholder(tmp_path):
    # The resume skill copies this line into a claim; a placeholder would read as a stamp.
    ctx = json.loads(_run("session_start_refresh.py", {}, tmp_path))
    assert "session:" not in ctx["hookSpecificOutput"]["additionalContext"]


def test_codex_session_start_hook_prints_the_codex_tag(tmp_path):
    # Runs the command `.codex/hooks.json` wires (with this interpreter for
    # `python`), resolving the root the way Codex does, from the payload's cwd:
    # an empty project root holding copies of the two hook files, so no vault
    # is read.
    hooks = json.loads((SCRIPTS.parent / ".codex" / "hooks.json").read_text(encoding="utf-8"))
    cmds = [h["command"] for g in hooks["hooks"]["SessionStart"] for h in g["hooks"]]
    assert cmds == ["python scripts/run_codex_hook.py session_start_brief.py"]
    (tmp_path / "scripts").mkdir()
    for name in ("session_start_brief.py", "hook_common.py"):
        (tmp_path / "scripts" / name).write_bytes((SCRIPTS / name).read_bytes())
    env = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_PROJECT_DIR", "CODEX_PROJECT_DIR")}
    env["PYTHONIOENCODING"] = "utf-8"
    argv = [sys.executable] + cmds[0].split()[1:]
    payload = {"session_id": "01a1394f-b858-75a3-82ab-70ee83e09c50", "cwd": str(tmp_path)}
    out = subprocess.run(argv, input=json.dumps(payload),
                         capture_output=True, text=True, env=env, timeout=60, encoding="utf-8",
                         cwd=SCRIPTS.parent)
    assert out.returncode == 0, out.stderr
    ctx = json.loads(out.stdout)["hookSpecificOutput"]["additionalContext"]
    assert "session: #83e09c50" in ctx
