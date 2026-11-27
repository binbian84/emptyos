"""`scripts/skill_usage.py` — per-skill session counts from Claude and Codex
transcripts. Fixtures are shaped like the real records (Claude Code
`~/.claude/projects/**/*.jsonl` incl. `<session>/subagents/`, Codex
`~/.codex/sessions/**/*.jsonl` incl. forked threads; both read 2026-11-28);
every expected count is stated here, not read from the module.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import skill_usage as su  # noqa: E402

NOW = time.time()
TS = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(NOW - 3600))
OLD_TS = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(NOW - 90 * 86400))
KNOWN = {"alpha", "beta", "gamma", "delta", "epsilon", "unused"}
_ids = iter(range(10_000))


def _tool(name, inp, sid, ts=TS):
    return {"type": "assistant", "sessionId": sid, "timestamp": ts, "message": {"content": [
        {"type": "tool_use", "id": f"toolu_{next(_ids)}", "name": name, "input": inp}]}}


def _skill_call(name, sid, ts=TS):
    return _tool("Skill", {"skill": name}, sid, ts)


def _typed(name, sid, ts=TS):
    return {"type": "user", "sessionId": sid, "timestamp": ts,
            "message": {"content": f"<command-name>/{name}</command-name>\n"}}


def _meta(thread, parent=None):
    p = {"id": thread}
    if parent:
        p["parent_thread_id"] = parent
    return {"type": "session_meta", "timestamp": TS, "payload": p}


def _codex_call(cmd, call_id, kind="custom_tool_call", ts=TS):
    key = "input" if kind == "custom_tool_call" else "arguments"
    rec = {"type": "response_item", "payload": {"type": kind, "name": "exec",
                                                key: cmd, "call_id": call_id}}
    if ts is not None:
        rec["timestamp"] = ts
    return rec


def _codex_skill_list():
    return {"type": "response_item", "timestamp": TS, "payload": {
        "type": "message", "role": "developer", "content": [{"type": "input_text",
        "text": "- gamma: does g (file: C:/Users/x/.codex/skills/gamma/SKILL.md)"}]}}


def _write(path: Path, records: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")


@pytest.fixture
def dirs(tmp_path):
    claude, codex = tmp_path / "claude", tmp_path / "codex"
    _write(claude / "p1" / "s1.jsonl", [
        _skill_call("alpha", "S1"), _skill_call("alpha", "S1"),   # one session, counted once
        _typed("beta", "S1"), _typed("clear", "S1"),              # /clear is not a skill
        _tool("Read", {"file_path": "D:/repo/.claude/skills/gamma/SKILL.md"}, "S1"),
        _skill_call("plugin:delta", "S1"),                        # plugin-qualified name
        _skill_call("not-a-skill", "S1"),
        _tool("Read", {"file_path": "D:/repo/.agents/skills/alpha/SKILL.md"}, "S1"),
    ])
    # a subagent of S1: its own file, the same session
    _write(claude / "p1" / "s1" / "subagents" / "agent-1.jsonl", [_skill_call("alpha", "S1")])
    _write(claude / "p2" / "s2.jsonl", [
        _skill_call("alpha", "S2"), _skill_call("beta", "S2", ts=OLD_TS), _typed("gamma", "S2"),
        _tool("Bash", {"command": "cat ~/.claude/skills/epsilon/SKILL.md"}, "S2"),
        _tool("PowerShell", {"command": "Get-Content C:/x/.claude/skills/delta/SKILL.md"}, "S2"),
        # a scan over the trees names many skills and is no use of any
        _tool("Bash", {"command": "for s in alpha beta gamma; do head skills/$s/SKILL.md "
                                  "skills/alpha/SKILL.md skills/beta/SKILL.md "
                                  "skills/unused/SKILL.md; done"}, "S2"),
    ])
    _write(codex / "2026" / "r1.jsonl", [
        _meta("T1"),
        _codex_skill_list(),                                      # the start-up list is not use
        _codex_call("Get-Content -Encoding UTF8 'C:/Users/x/.codex/skills/alpha/SKILL.md'", "c1"),
        _codex_call('{"cmd": "cat .agents\\\\skills\\\\beta\\\\SKILL.md"}', "c2", kind="function_call"),
        _codex_call("cat .agents/skills/epsilon/SKILL.md", "c3", ts=None),  # no timestamp: counts
    ])
    # a thread forked from T1 replays T1's calls, then makes one of its own
    _write(codex / "2026" / "r2.jsonl", [
        _meta("T2", parent="T1"), _meta("T1"),
        _codex_call("Get-Content -Encoding UTF8 'C:/Users/x/.codex/skills/alpha/SKILL.md'", "c1"),
        _codex_call("cat .agents/skills/gamma/SKILL.md", "c9"),
    ])
    old = codex / "2026" / "r0.jsonl"
    _write(old, [_meta("T0"), _codex_call("cat .agents/skills/delta/SKILL.md", "c0")])
    os.utime(old, (NOW - 90 * 86400, NOW - 90 * 86400))           # outside the window by mtime
    return claude, codex


def _scan(dirs):
    return su.scan(*dirs, days=60, known=KNOWN, now=NOW)


def _rows(result):
    return {r["skill"]: r for r in result["used"]}


def test_counts_sessions_per_channel(dirs):
    rows = _rows(_scan(dirs))
    assert rows["alpha"]["claude_skill"] == 2, "S1 (and its subagent) + S2"
    assert rows["alpha"]["claude_read"] == 1 and rows["alpha"]["codex_read"] == 1
    assert rows["alpha"]["sessions"] == 3, "S1 used alpha on two channels: one session"
    assert rows["beta"]["claude_typed"] == 1 and rows["beta"]["codex_read"] == 1
    assert rows["gamma"]["claude_read"] == 1 and rows["gamma"]["claude_typed"] == 1
    assert rows["gamma"]["codex_read"] == 1, "the fork's own call joins its root thread"
    assert rows["delta"]["claude_skill"] == 1 and rows["delta"]["claude_read"] == 1


def test_a_subagent_transcript_is_its_parents_session(dirs):
    assert _rows(_scan(dirs))["alpha"]["claude_skill"] == 2


def test_a_forked_codex_thread_does_not_double_a_session(dirs):
    rows = _rows(_scan(dirs))
    assert rows["alpha"]["codex_read"] == 1
    assert rows["alpha"]["sessions"] == 3


def test_a_codex_fork_is_keyed_to_its_parent_thread(tmp_path):
    """T2's call is its own (c9), so only the session key can merge it with T1."""
    codex = tmp_path / "codex"
    _write(codex / "a.jsonl", [_meta("T1"), _codex_call("cat skills/gamma/SKILL.md", "x1")])
    _write(codex / "b.jsonl", [_meta("T2", parent="T1"), _codex_call("cat skills/gamma/SKILL.md", "x2")])
    rows = _rows(su.scan(tmp_path / "none", codex, days=60, known=KNOWN, now=NOW))
    assert rows["gamma"]["codex_read"] == 1


def test_a_shell_read_counts_and_a_bulk_scan_does_not(dirs):
    result = _scan(dirs)
    rows = _rows(result)
    assert rows["epsilon"]["claude_read"] == 1
    assert "unused" in result["never_used"], "named only by the bulk scan"
    assert rows["beta"]["claude_read"] == 0


def test_built_ins_and_unknown_names_are_not_skills(dirs):
    result = _scan(dirs)
    assert set(_rows(result)) == {"alpha", "beta", "gamma", "delta", "epsilon"}
    assert result["never_used"] == ["unused"]


def test_the_codex_start_up_skill_list_is_not_use(tmp_path):
    codex = tmp_path / "codex"
    _write(codex / "a.jsonl", [_meta("T1"), _codex_skill_list()])
    assert su.scan(tmp_path / "none", codex, days=60, known=KNOWN, now=NOW)["used"] == []


def test_records_and_files_outside_the_window_are_skipped(dirs):
    result = _scan(dirs)
    assert _rows(result)["beta"]["claude_skill"] == 0, "the old Skill call in S2 is 90 days back"
    assert _rows(result)["delta"]["codex_read"] == 0, "r0 is outside the window by mtime"
    assert result["files_read"] == {"claude": 3, "codex": 2}


def test_a_record_without_a_timestamp_counts(dirs):
    assert _rows(_scan(dirs))["epsilon"]["codex_read"] == 1


def test_ordering_is_by_sessions_then_name(dirs):
    used = _scan(dirs)["used"]
    assert [r["skill"] for r in used] == ["alpha", "gamma", "beta", "delta", "epsilon"]


def test_invalid_utf8_and_bad_json_lines_are_survived(tmp_path):
    claude = tmp_path / "claude"
    claude.mkdir()
    good = json.dumps(_skill_call("alpha", "S9")).encode()
    (claude / "x.jsonl").write_bytes(b'{"Skill": \xff\xfe broken\n' + good + b"\n")
    rows = _rows(su.scan(claude, tmp_path / "none", days=60, known=KNOWN, now=NOW))
    assert rows["alpha"]["claude_skill"] == 1


def test_known_skills_come_from_every_tree_and_skip_hidden(tmp_path):
    for root, name in (("a", "one"), ("b", "two"), ("b", ".system"), ("a", "_retired")):
        (tmp_path / root / name).mkdir(parents=True)
        (tmp_path / root / name / "SKILL.md").write_text("x")
    (tmp_path / "a" / "no-skill-md").mkdir()
    assert su.known_skills([tmp_path / "a", tmp_path / "b", tmp_path / "missing"]) == {"one", "two"}


def test_json_envelope(dirs, capsys, monkeypatch):
    monkeypatch.setattr(su, "known_skills", lambda roots: KNOWN)
    claude, codex = dirs
    assert su.main(["--json", "--claude-dir", str(claude), "--codex-dir", str(codex)]) == 0
    env = json.loads(capsys.readouterr().out)
    assert env["ok"] is True and env["code"] == "ok"
    assert env["message"].startswith("5 of 6 skills used")
    assert env["data"]["never_used"] == ["unused"]
