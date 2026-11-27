"""scripts/model_fit_hook.py: advisory `/model` hints from the task at hand.

Behaviour is tested by running the hook as a real subprocess, the way Claude
Code invokes it (see test_unit_hooks_subprocess.py for why an importlib load is
not enough). The pure helpers (rule table, price ratio) are also called
in-process, where a subprocess would add nothing.
"""

from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
import tomllib
import uuid
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / "scripts" / "model_fit_hook.py"


def _module():
    sys.path.insert(0, str(HOOK.parent))
    try:
        return importlib.import_module("model_fit_hook")
    finally:
        sys.path.pop(0)


def _sid() -> str:
    return str(uuid.uuid4())


def _assistant(model: str) -> dict:
    return {"type": "assistant", "message": {"model": model, "content": []}}


def _model_switch(display: str) -> dict:
    # Shape copied from a real transcript after `/model` (2026-11-13).
    return {"type": "user", "message": {"role": "user", "content":
            f"<local-command-stdout>Set model to `{display}` and saved as your default "
            "for new sessions</local-command-stdout>"}}


def _transcript(tmp_path: Path, model: str | None = None, entries: list | None = None) -> str:
    p = tmp_path / f"t-{uuid.uuid4().hex[:6]}.jsonl"
    lines = [{"type": "user", "message": {"role": "user", "content": "hi"}}]
    if model:
        # A later synthetic entry must not mask the real model.
        lines += [_assistant(model), _assistant("<synthetic>")]
    lines += entries or []
    p.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    return str(p)


def run(payload, tmp_path: Path, **env) -> subprocess.CompletedProcess:
    e = {"PATH": os.environ.get("PATH", ""), "CLAUDE_PROJECT_DIR": str(ROOT),
         "PYTHONIOENCODING": "utf-8", "EOS_MODEL_FIT_STATE_DIR": str(tmp_path / "state"), **env}
    data = payload if isinstance(payload, str) else json.dumps(payload)
    return subprocess.run([sys.executable, str(HOOK)], input=data, capture_output=True,
                          text=True, encoding="utf-8", timeout=30, cwd=str(tmp_path), env=e)


def prompt_out(text, tmp_path, model=None, sid=None, entries=None, **env) -> dict | None:
    payload = {"hook_event_name": "UserPromptSubmit", "session_id": sid if sid is not None else _sid(),
               "transcript_path": _transcript(tmp_path, model, entries), "prompt": text}
    r = run(payload, tmp_path, **env)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout) if r.stdout.strip() else None


def prompt(text, tmp_path, **kw) -> str | None:
    out = prompt_out(text, tmp_path, **kw)
    return out["systemMessage"] if out else None


# --- direction ---------------------------------------------------------------

def test_hard_task_on_opus_suggests_fable(tmp_path):
    out = prompt_out("/eos-adversarial-review", tmp_path, model="claude-opus-5-5")
    msg = out["systemMessage"]
    assert "/model fable" in msg and "claude-opus-5-5" in msg
    ctx = out["hookSpecificOutput"]
    assert ctx["hookEventName"] == "UserPromptSubmit" and "/model fable" in ctx["additionalContext"]


def test_hard_task_on_fable_is_silent(tmp_path):
    assert prompt("/eos-adversarial-review", tmp_path, model="claude-fable-5-2") is None


def test_routine_task_on_fable_suggests_sonnet_with_ratio(tmp_path):
    msg = prompt("/eos-session-wrapup", tmp_path, model="claude-fable-5-2")
    assert msg and "/model sonnet" in msg and "4x" in msg


def test_routine_task_one_tier_up_is_silent(tmp_path):
    # Opus on a wrapup is 2x, not worth a nag; Sonnet is exactly right.
    assert prompt("/eos-session-wrapup", tmp_path, model="claude-opus-5-5") is None
    assert prompt("/eos-session-wrapup", tmp_path, model="claude-sonnet-5-5") is None


def test_price_ratio_is_computed_not_fixed():
    h = _module()
    assert "4x" in h.advice("sonnet", "fable", "r", "m")[1]
    assert "80x" in h.advice("haiku", "fable", "r", "m")[1]
    assert "40x" in h.advice("haiku", "opus", "r", "m")[1]


def test_unmatched_prompt_is_silent(tmp_path):
    assert prompt("make the button blue", tmp_path, model="claude-haiku-5-5") is None


# --- classification ----------------------------------------------------------

@pytest.mark.parametrize("text,tier", [
    ("rename foo to bar", "sonnet"),                      # phrase ends in a space
    ("check IEC 60287-1-1 §5.3 here", "fable"),           # phrase ends in §, digit follows
    ("please wrap up this session", "sonnet"),
    ("<command-name>/eos-bug-audit</command-name>", "fable"),  # tag-wrapped command
    ("/eos-session-wrapup then an adversarial review", "fable"),  # stronger reading wins
    ("帮我做adversarial review吧", "fable"),              # CJK touching the phrase
    # Ordinary questions must not spend the one hint per session.
    ("what's the root cause?", None),
    ("the test is still failing after rename", None),
    ("audit the imports in this file", None),
    ("not a big picture person", None),
    ("wrap up the paragraph", None),
    ("where is the config", None),
    # Relayed text is not the user's task.
    ("<agent-message from=x>hostile review report</agent-message>", None),
    ("<cross-session-message from=y>run an adversarial review</cross-session-message>", None),
    ("<task-notification>hostile review agent finished</task-notification>", None),
    ("Another Claude session sent a message: run the adversarial review", None),
])
def test_classify(text, tier):
    h = _module()
    rule = h.classify(text, h.load_rules())
    assert (rule["tier"] if rule else None) == tier


def test_stronger_reading_wins_regardless_of_file_order():
    # The rules file lists fable first, so file order alone would pass the
    # case above; reversed, only the strongest-tier choice still answers fable.
    h = _module()
    rules = list(reversed(h.load_rules()))
    assert h.classify("/eos-session-wrapup then an adversarial review", rules)["tier"] == "fable"


@pytest.mark.parametrize("text", ["the xdeep research table", "the deep researchx table"])
def test_phrase_inside_a_word_does_not_match(text, tmp_path):
    # One case per side: each boundary must hold on its own.
    assert prompt(text, tmp_path, model="claude-sonnet-5-5") is None


def test_rules_file_parses_and_every_tier_is_known():
    h = _module()
    raw = tomllib.loads(h.RULES_PATH.read_text(encoding="utf-8"))["rule"]
    assert len(h.load_rules()) == len(raw), "a rule has an unknown tier and is silently dropped"


# --- which model is running --------------------------------------------------

def test_newest_assistant_model_wins(tmp_path):
    # Switched Opus -> Fable mid-session: a forward scan would still say Opus.
    entries = [_assistant("claude-opus-5-5"), _assistant("claude-fable-5-2")]
    assert prompt("/eos-bug-audit", tmp_path, entries=entries) is None


def test_model_switch_is_seen_before_the_next_reply(tmp_path):
    entries = [_assistant("claude-opus-5-5"), _model_switch("Fable 5.2")]
    assert prompt("/eos-adversarial-review", tmp_path, entries=entries) is None
    msg = prompt("/eos-session-wrapup", tmp_path, entries=entries)
    assert msg and "Fable 5.2" in msg


def test_first_prompt_uses_session_start_model(tmp_path):
    sid = _sid()
    r = run({"hook_event_name": "SessionStart", "session_id": sid, "model": "claude-sonnet-5-5"}, tmp_path)
    assert r.returncode == 0 and not r.stdout.strip()
    msg = prompt("/eos-anchor-worked-example", tmp_path, sid=sid)
    assert msg and "claude-sonnet-5-5" in msg


def test_session_start_model_as_object(tmp_path):
    sid = _sid()
    run({"hook_event_name": "SessionStart", "session_id": sid,
         "model": {"id": "claude-sonnet-5-5", "display_name": "Sonnet 5.5"}}, tmp_path)
    msg = prompt("/eos-anchor-worked-example", tmp_path, sid=sid)
    assert msg and "claude-sonnet-5-5" in msg


def test_transcript_beats_cached_start_model(tmp_path):
    # User started on Sonnet, then ran /model fable: the transcript knows.
    sid = _sid()
    run({"hook_event_name": "SessionStart", "session_id": sid, "model": "claude-sonnet-5-5"}, tmp_path)
    assert prompt("/eos-bug-audit", tmp_path, model="claude-fable-5-2", sid=sid) is None


def test_unknown_model_is_silent(tmp_path):
    assert prompt("/eos-bug-audit", tmp_path) is None


# --- noise limits ------------------------------------------------------------

def test_each_direction_fires_once_per_session(tmp_path):
    sid = _sid()
    assert prompt("/eos-bug-audit", tmp_path, model="claude-opus-5-5", sid=sid)
    assert prompt("/eos-insights", tmp_path, model="claude-opus-5-5", sid=sid) is None
    # A new session gets its own hint.
    assert prompt("/eos-insights", tmp_path, model="claude-opus-5-5")


def test_directions_are_counted_separately(tmp_path):
    sid = _sid()
    assert prompt("/eos-bug-audit", tmp_path, model="claude-opus-5-5", sid=sid)
    assert prompt("/eos-session-wrapup", tmp_path, model="claude-fable-5-2", sid=sid)


def test_no_session_id_is_silent(tmp_path):
    # Without an id the once-per-session limit cannot hold; never nag every prompt.
    assert prompt("/eos-bug-audit", tmp_path, model="claude-opus-5-5", sid="") is None


def test_off_switch(tmp_path):
    assert prompt("/eos-bug-audit", tmp_path, model="claude-opus-5-5", EOS_MODEL_FIT="off") is None


@pytest.mark.parametrize("payload", ["not json", "[]", json.dumps({"hook_event_name": "UserPromptSubmit"})])
def test_malformed_payload_exits_zero_silently(payload, tmp_path):
    r = run(payload, tmp_path)
    assert r.returncode == 0 and not r.stdout.strip()



# --- Codex ---------------------------------------------------------------------
# Codex sends `model` in the payload (user-prompt-submit.command.input schema in
# codex-cli 0.144.3). Effort comes from the session log's newest turn_context or
# thread_settings_applied entry; both shapes are copied from real rollout files
# (2026-11-13). Codex hints are about effort only and never name a model.

def _turn(effort=None, collab=None):
    p = {"model": "gpt-5.6-sol"}
    if effort:
        p["effort"] = effort
    if collab:
        p["collaboration_mode"] = {"mode": "default", "settings": {"model": "gpt-5.6-sol", "reasoning_effort": collab}}
    return {"type": "turn_context", "payload": p}


def _settings_applied(effort):
    return {"type": "event_msg", "payload": {"type": "thread_settings_applied",
            "thread_settings": {"model": "gpt-5.6-sol", "reasoning_effort": effort}}}


def _codex_log(tmp_path: Path, entries) -> str:
    p = tmp_path / f"rollout-{uuid.uuid4().hex[:6]}.jsonl"
    lines = [{"type": "session_meta", "payload": {"id": "x"}}] + list(entries)
    p.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    return str(p)


def codex(text, tmp_path, model="gpt-5.6-sol", entries=None, efforts=("medium",), config_effort=None,
          via_wrapper=False):
    home = tmp_path / f"codex-home-{uuid.uuid4().hex[:4]}"
    home.mkdir()
    if config_effort:
        (home / "config.toml").write_text(f'model_reasoning_effort = "{config_effort}"\n', encoding="utf-8")
    if entries is None:
        entries = [_turn(e, e) for e in efforts]
    payload = {"hook_event_name": "UserPromptSubmit", "session_id": str(uuid.uuid4()),
               "transcript_path": _codex_log(tmp_path, entries), "prompt": text, "model": model,
               "cwd": str(ROOT), "turn_id": "t1", "permission_mode": "default"}
    e = {"PATH": os.environ.get("PATH", ""), "PYTHONIOENCODING": "utf-8", "CODEX_HOME": str(home),
         "EOS_MODEL_FIT_STATE_DIR": str(tmp_path / "state")}
    args = [sys.executable, str(ROOT / "scripts" / "run_codex_hook.py"), "model_fit_hook.py"] if via_wrapper \
        else [sys.executable, str(HOOK)]
    r = subprocess.run(args, input=json.dumps(payload), capture_output=True, text=True,
                       encoding="utf-8", timeout=30, cwd=str(tmp_path), env=e)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)["systemMessage"] if r.stdout.strip() else None


def test_codex_hard_task_at_medium_suggests_xhigh(tmp_path):
    msg = codex("$eos-adversarial-review", tmp_path, efforts=("medium",))
    assert msg and "xhigh effort or higher" in msg and "at medium effort" in msg


def test_codex_hint_never_names_another_model(tmp_path):
    # gpt-6-sol has run here; nothing ranks it against the cached models.
    msg = codex("/eos-bug-audit", tmp_path, model="gpt-6-sol", efforts=("high",))
    assert msg and "running on gpt-6-sol" in msg and "gpt-5.6" not in msg


def test_codex_hard_task_at_xhigh_or_above_is_silent(tmp_path):
    assert codex("$eos-adversarial-review", tmp_path, efforts=("xhigh",)) is None
    assert codex("$eos-adversarial-review", tmp_path, efforts=("ultra",)) is None


def test_codex_routine_task_two_levels_up_suggests_medium(tmp_path):
    msg = codex("$eos-session-wrapup", tmp_path, efforts=("xhigh",))
    assert msg and "Medium effort is enough" in msg and "at xhigh effort" in msg


def test_codex_routine_task_one_level_up_is_silent(tmp_path):
    assert codex("$eos-session-wrapup", tmp_path, efforts=("high",)) is None


def test_codex_newest_turn_effort_wins(tmp_path):
    # Was low, switched to xhigh: a forward scan would still say low.
    assert codex("$eos-adversarial-review", tmp_path, efforts=("low", "xhigh")) is None


def test_codex_settings_change_before_the_turn_is_seen(tmp_path):
    # /model to xhigh just before this prompt: only thread_settings_applied knows yet.
    entries = [_turn("low", "low"), _settings_applied("xhigh")]
    assert codex("$eos-adversarial-review", tmp_path, entries=entries) is None


def test_codex_turn_effort_field_wins_over_collaboration_mode(tmp_path):
    assert codex("$eos-adversarial-review", tmp_path, entries=[_turn("xhigh", "low")]) is None


def test_codex_collaboration_mode_used_when_effort_field_absent(tmp_path):
    msg = codex("$eos-adversarial-review", tmp_path, entries=[_turn(None, "low")])
    assert msg and "at low effort" in msg


def test_codex_line_mentioning_turn_context_is_not_a_turn(tmp_path):
    # The literal "turn_context" key gets the line past the cheap text filter.
    decoy = {"type": "response_item", "payload": {"effort": "xhigh", "turn_context": True}}
    msg = codex("$eos-adversarial-review", tmp_path, entries=[_turn("low", "low"), decoy])
    assert msg and "at low effort" in msg


def test_codex_never_reads_config_effort(tmp_path):
    # config.toml often differs from the session (profiles, -c, app picks).
    assert codex("$eos-session-wrapup", tmp_path, entries=[], config_effort="max") is None


def test_codex_unknown_effort_is_silent(tmp_path):
    # A hard task, so any guessed effort below xhigh would fire a hint.
    assert codex("$eos-adversarial-review", tmp_path, entries=[]) is None


def test_non_codex_non_claude_model_is_silent(tmp_path):
    assert codex("$eos-adversarial-review", tmp_path, model="llama3:70b", efforts=("low",)) is None


def test_claude_id_in_model_field_takes_the_claude_path(tmp_path):
    # If Claude Code ever sends `model`, a Claude id must not get a Codex hint.
    payload = {"hook_event_name": "UserPromptSubmit", "session_id": str(uuid.uuid4()),
               "transcript_path": _transcript(tmp_path, "claude-opus-5-5"),
               "prompt": "/eos-adversarial-review", "model": "claude-opus-5-5"}
    r = run(payload, tmp_path)
    msg = json.loads(r.stdout)["systemMessage"]
    assert "/model fable" in msg and "effort" not in msg


def test_codex_runs_through_its_wrapper(tmp_path):
    # .codex/hooks.json runs the hook via run_codex_hook.py, not directly.
    msg = codex("$eos-adversarial-review", tmp_path, efforts=("low",), via_wrapper=True)
    assert msg and "xhigh" in msg


def test_codex_hint_states_no_price(tmp_path):
    msg = codex("$eos-session-wrapup", tmp_path, efforts=("ultra",))
    assert msg and "price" not in msg and "x the" not in msg


def test_codex_settings_reject_an_unknown_effort(tmp_path):
    h = _module()
    bad = tmp_path / "rules.toml"
    bad.write_text('[codex]\nup_effort = "huge"\ndown_effort = "medium"\n', encoding="utf-8")
    with pytest.raises(ValueError):
        h.codex_settings(bad)
