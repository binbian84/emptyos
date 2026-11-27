"""Model-fit hook: suggest a `/model` switch when the task and the model disagree.

Advisory only. It never switches the model, never blocks a prompt, never
rewrites it, and always exits 0.

Two events, one script:

- ``SessionStart`` caches the payload's ``model`` so the first prompt of a
  session (no assistant turn in the transcript yet) still knows what is running.
- ``UserPromptSubmit`` classifies the prompt against ``model_fit_rules.toml``,
  reads the current model from the transcript's last assistant entry (falling
  back to that cache), and on a clear mismatch prints one line:

  * the task wants a stronger tier than the one running -> suggest it;
  * the task is routine and the model is two or more tiers above it -> suggest
    the cheaper one, with the price ratio.

Codex runs the same script (``.codex/hooks.json``). Its payload carries the
model (``gpt-...``); the hint there is about reasoning effort only, read from
the session log's newest ``turn_context`` or ``thread_settings_applied`` entry,
with targets in the rules file's ``[codex]`` table. A model id that is neither
Claude nor Codex gets no hint.

Each direction fires at most once per session. ``EOS_MODEL_FIT=off`` disables
the hook. No rule match, an unknown model, or any error means silence.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from pathlib import Path

try:  # fail open on an old Python or a missing helper, like every hook here
    import tomllib

    from hook_common import tag_for_id
except Exception:  # pragma: no cover - exercised only on a broken install
    sys.exit(0)

RULES_PATH = Path(__file__).with_name("model_fit_rules.toml")

TIERS = ("haiku", "sonnet", "opus", "fable")
RANK = {t: i for i, t in enumerate(TIERS)}

# Input US$ per MTok for the current generation of each tier (Fable 5.2,
# Opus 5.5, Sonnet 5.5, Haiku 5.5), from the claude-api skill's model table
# (cached 2026-11-03). Output prices keep the same ratios. Used only to state
# a ratio in the downgrade hint; an older Fable (5.1 at $10) is understated.
PRICE = {"fable": 8.0, "opus": 4.0, "sonnet": 2.0, "haiku": 0.10}

# Python's \w matches CJK, so the boundary is an explicit ASCII class: an
# English phrase typed straight against Chinese text must still match. Each
# side applies only when the phrase's own edge is a word character, so a
# phrase ending in a space or "§" still matches "rename a to b" / "§5.3".
_W = "A-Za-z0-9_"
_B_BEFORE = rf"(?:(?![{_W}])|(?<![{_W}-]))"
_B_AFTER = rf"(?:(?<![{_W}])|(?![{_W}-]))"

# Relayed text (another session, a subagent, a background task) is not the
# user's task; matching words inside it misfires (it fired on a review report).
_RELAYED = ("<cross-session-message", "<agent-message", "<task-notification",
            "Another Claude session sent a message")

_COMMAND_TAG = re.compile(r"<command-name>/?([^<\s]+)</command-name>")
_MODEL_SET = re.compile(r"<local-command-stdout>Set model to [`\\]*([^`\\<]+)")

_TAIL_BYTES = 4 * 1024 * 1024


def model_tier(model: str) -> str | None:
    m = (model or "").lower()
    if "fable" in m or "mythos" in m:
        return "fable"
    for t in ("opus", "sonnet", "haiku"):
        if t in m:
            return t
    return None


def load_rules(path: Path = RULES_PATH) -> list[dict]:
    rules = tomllib.loads(path.read_text(encoding="utf-8")).get("rule", [])
    out = []
    for r in rules:
        if r.get("tier") not in RANK:
            continue
        out.append({
            "tier": r["tier"],
            "reason": r.get("reason", ""),
            "skills": {s.lower().lstrip("/") for s in r.get("skills", [])},
            "phrases": [re.compile(_B_BEFORE + p + _B_AFTER, re.I) for p in r.get("phrases", [])],
        })
    return out


def invoked_skill(text: str) -> str:
    """The slash command a prompt starts with, typed or tag-wrapped."""
    m = _COMMAND_TAG.search(text)
    if m:
        return m.group(1).lower()
    first = text.split(None, 1)[0].lower() if text else ""
    # `/skill` in Claude Code, `$skill` in Codex.
    return first[1:] if first[:1] in ("/", "$") else ""


def classify(prompt: str, rules: list[dict]) -> dict | None:
    """The strongest-tier rule whose skill or phrase matches; ties go to file order.

    A prompt that is both routine and deep ("/eos-session-wrapup, then an
    adversarial review") takes the stronger reading, as the rules file says.
    """
    text = (prompt or "").strip()
    if not text or any(marker in text for marker in _RELAYED):
        return None
    skill = invoked_skill(text)
    best = None
    for r in rules:
        if (skill and skill in r["skills"]) or any(p.search(text) for p in r["phrases"]):
            if best is None or RANK[r["tier"]] > RANK[best["tier"]]:
                best = r
    return best


def _entry_model(entry: dict) -> str | None:
    """The model an entry shows is running: an assistant reply, or a /model switch."""
    msg = entry.get("message") or {}
    if entry.get("type") == "assistant":
        model = msg.get("model")
        return model if model and model_tier(model) else None
    if entry.get("type") == "user":
        content = msg.get("content")
        if isinstance(content, str):
            m = _MODEL_SET.search(content)
            if m and model_tier(m.group(1)):
                return m.group(1).strip()
    return None


def model_from_transcript(path: str | None) -> str | None:
    """The model running now: the newest assistant reply or /model switch."""
    if not path:
        return None
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - _TAIL_BYTES))
            lines = fh.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        model = _entry_model(entry) if isinstance(entry, dict) else None
        if model:
            return model
    return None


def state_path(session_id: str) -> Path | None:
    tag = tag_for_id(session_id).lstrip("#")
    if not tag:
        return None
    base = os.environ.get("EOS_MODEL_FIT_STATE_DIR") or os.path.join(tempfile.gettempdir(), "eos-model-fit")
    return Path(base) / f"{tag}.json"


def read_state(p: Path | None) -> dict:
    if not p:
        return {}
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def write_state(p: Path | None, state: dict) -> None:
    if not p:
        return
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(state), encoding="utf-8")
    except OSError:
        pass


def advice(wanted: str, current: str, reason: str, model: str) -> tuple[str, str] | None:
    """(direction, message) on a mismatch worth a hint, else None."""
    if RANK[wanted] > RANK[current]:
        return "up", (f"Model fit: this looks like {reason}, running on {model}. "
                      f"A stronger model fits better: /model {wanted}")
    if RANK[current] - RANK[wanted] >= 2:
        ratio = PRICE[current] / PRICE[wanted]
        return "down", (f"Model fit: this looks like {reason}, running on {model} "
                        f"at {ratio:g}x the price of {wanted}. /model {wanted} is enough")
    return None


# Codex reasoning efforts, weakest to strongest: the supported_reasoning_levels
# of every listed model in ~/.codex/models_cache.json (2026-11-13), in its order.
EFFORTS = ("low", "medium", "high", "xhigh", "max", "ultra")
EFFORT_RANK = {e: i for i, e in enumerate(EFFORTS)}

# Model ids the Codex branch handles. Anything else that is not a Claude id
# (a local model, a gateway alias) gets no hint: the advice would not apply.
_CODEX_MODEL = re.compile(r"^(gpt-|codex)", re.I)


def is_codex_model(model: object) -> bool:
    return isinstance(model, str) and bool(_CODEX_MODEL.match(model)) and not model_tier(model)


def codex_settings(path: Path = RULES_PATH) -> dict:
    cfg = tomllib.loads(path.read_text(encoding="utf-8")).get("codex", {})
    out = {"up_effort": cfg.get("up_effort", "xhigh"), "down_effort": cfg.get("down_effort", "medium")}
    if out["up_effort"] not in EFFORT_RANK or out["down_effort"] not in EFFORT_RANK:
        raise ValueError("model_fit_rules.toml [codex]: unknown effort")
    return out


def _effort_of(entry: dict) -> str | None:
    """The effort a Codex log entry records, or None for any other entry."""
    p = entry.get("payload")
    if not isinstance(p, dict):
        return None
    if entry.get("type") == "turn_context":
        return p.get("effort") or ((p.get("collaboration_mode") or {}).get("settings") or {}).get("reasoning_effort")
    if entry.get("type") == "event_msg" and p.get("type") == "thread_settings_applied":
        # Written before a turn starts, so a /model change just made shows here
        # before that turn's turn_context exists.
        return (p.get("thread_settings") or {}).get("reasoning_effort")
    return None


def codex_effort(transcript: str | None) -> str | None:
    """The newest effort recorded in a Codex session log, or None.

    No fallback to config.toml: a profile, a `-c` override or a per-thread pick
    in the app all differ from it, and a wrong effort is worse than no hint.
    """
    if not transcript:
        return None
    try:
        with open(transcript, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - _TAIL_BYTES))
            lines = fh.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        if '"turn_context"' not in line and '"thread_settings_applied"' not in line:
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        effort = _effort_of(entry) if isinstance(entry, dict) else None
        if effort in EFFORT_RANK:
            return effort
    return None


def codex_advice(wanted: str, model: str, effort: str, reason: str, cfg: dict) -> tuple[str, str] | None:
    """Effort is the lever in Codex; the model is left alone.

    Which Codex model is stronger is not something this machine records (the
    model cache has role words, not an order, and the app has run models the
    cache does not list), so the hint never names a model. A hard task wants
    `up_effort` or more; a routine task two or more levels above `down_effort`
    is told it can drop, mirroring the Claude rule.
    """
    now = f"running on {model} at {effort} effort"
    if wanted == "fable":
        if EFFORT_RANK[effort] < EFFORT_RANK[cfg["up_effort"]]:
            return "up", (f"Model fit: this looks like {reason}, {now}. "
                          f"Use {cfg['up_effort']} effort or higher: /model")
    elif wanted == "sonnet" and EFFORT_RANK[effort] - EFFORT_RANK[cfg["down_effort"]] >= 2:
        return "down", (f"Model fit: this looks like {reason}, {now}. "
                        f"{cfg['down_effort'].capitalize()} effort is enough: /model")
    return None


def on_session_start(payload: dict) -> None:
    model = payload.get("model")
    if isinstance(model, dict):  # tolerate {"id": ..., "display_name": ...}
        model = model.get("id")
    if not isinstance(model, str) or not model_tier(model):
        return
    p = state_path(payload.get("session_id", ""))
    state = read_state(p)
    state["model"] = model
    write_state(p, state)


def on_prompt(payload: dict) -> dict | None:
    rule = classify(payload.get("prompt", ""), load_rules())
    if not rule:
        return None
    p = state_path(payload.get("session_id", ""))
    if p is None:  # no session id: once-per-session cannot hold, so stay quiet
        return None
    state = read_state(p)
    given = payload.get("model")
    if is_codex_model(given):
        # Codex puts the model in the payload; the lever there is effort.
        effort = codex_effort(payload.get("transcript_path"))
        if not effort:
            return None
        hit = codex_advice(rule["tier"], given, effort, rule["reason"], codex_settings())
    else:
        model = model_from_transcript(payload.get("transcript_path")) or state.get("model")
        current = model_tier(model or "")
        if not current:
            return None
        hit = advice(rule["tier"], current, rule["reason"], model)
    if not hit:
        return None
    direction, message = hit
    fired = set(state.get("fired", []))
    if direction in fired:
        return None
    state["fired"] = sorted(fired | {direction})
    write_state(p, state)
    return {
        "systemMessage": message,
        "hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit",
            "additionalContext": message + " (advisory, from scripts/model_fit_hook.py; the user decides)",
        },
    }


def main() -> int:
    if os.environ.get("EOS_MODEL_FIT", "").lower() in ("off", "0", "false"):
        return 0
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict):
            return 0
        event = payload.get("hook_event_name")
        if event == "SessionStart":
            on_session_start(payload)
        elif event == "UserPromptSubmit":
            out = on_prompt(payload)
            if out:
                print(json.dumps(out, ensure_ascii=False))
    except Exception:
        pass  # advisory: never fail the user's prompt
    return 0


if __name__ == "__main__":
    sys.exit(main())
