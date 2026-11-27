"""Rooms — pending-action lifecycle (sandbox / gate / apply / reject / undo).

Extracted from app.py to keep the core spine atomic (P4 Atomic, CLAUDE.md
rule 4). Owns: the [DO:] review-gate flow: parse tokens, persist to ``data/apps/rooms/pending/``, render cards, apply/reject on user confirmation; also the action log and undo machinery.

Cross-module callers reach methods here via ``self.X`` after re-binding.
Reaches into other modules: ``self._save_history`` (agents.py) when applying actions; calls back into chat for sub-app dispatch via ``self.call_app``.
Do not import from ``.app`` (it imports us, which would cycle).
"""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from emptyos.sdk import JsonRecordStore, web_route
from emptyos.sdk.autopilot import safe_append_decision_audit
from emptyos.sdk.do_token import DO_RE, extract_do_tokens
from emptyos.sdk.pending_claim import CLAIMED, claim_pending, is_unknown_effect
from emptyos.sdk.sandbox import SandboxedWrite, StaleSandbox, load_sandbox
from emptyos.sdk.utils import action_result_error, action_result_value, config_flag, parse_llm_json

if TYPE_CHECKING:
    from .app import RoomsApp  # noqa: F401 — for type hints only


# Verbs that ALWAYS route through the review-gate, regardless of agent
# gate_mode or allowlist. Destructive code-writes belong here — the diff
# preview IS the value of the gate; auto-executing them defeats the
# "with you, not for you" stance. Per .claude/rules/autopilot-grants.md
# these verbs are also never autopilot-grant-eligible.
ALWAYS_GATE_VERBS: set[tuple[str, str]] = {
    ("repo", "edit"),
    ("repo", "write"),
    ("repo", "exec"),
    ("rooms", "write_note"),  # already gated by sandbox-prep, listed for clarity
    ("promote", "apply_proposal"),  # applying a draft can fire an outbound webhook
}

_QUICK_DO_RE = re.compile(r'\[DO:([\w-]+)\.(\w+)\(')


def _has_always_gate_token(response: str) -> bool:
    """Cheap scan — does the response contain any token whose verb is in
    ALWAYS_GATE_VERBS? Used to force-route the whole turn through the
    review gate when even one destructive verb is present."""
    return any(
        (m.group(1), m.group(2)) in ALWAYS_GATE_VERBS
        for m in _QUICK_DO_RE.finditer(response)
    )


# ─── Bind to RoomsApp class as ───────────────────────────────
#   _actions_log_path          = _pending._actions_log_path
#   _arg_gate_error            = _pending._arg_gate_error
#   _pending_dir               = _pending._pending_dir
#   _pending_store             = _pending._pending_store
#   _pending_path              = _pending._pending_path
#   _sandbox_root              = _pending._sandbox_root
#   _prepare_write_note        = _pending._prepare_write_note
#   _prepare_repo_edit         = _pending._prepare_repo_edit
#   _prepare_repo_write        = _pending._prepare_repo_write
#   _prepare_repo_exec         = _pending._prepare_repo_exec
#   _save_pending              = _pending._save_pending
#   _load_pending              = _pending._load_pending
#   _get_replay_pending        = _pending._get_replay_pending
#   _lookup_inverse            = _pending._lookup_inverse
#   _decision_verb             = _pending._decision_verb
#   undo_action                = _pending.undo_action
#   api_undo_pending           = _pending.api_undo_pending
#   _method_signature          = _pending._method_signature
#   _execute_server_actions    = _pending._execute_server_actions
#   _summarize_server_actions  = _pending._summarize_server_actions  # @staticmethod
#   _gate_server_actions       = _pending._gate_server_actions
#   save_pending_action        = _pending.save_pending_action
#   list_pending               = _pending.list_pending
#   apply_pending              = _pending.apply_pending
#   resolve_unknown            = _pending.resolve_unknown
#   api_resolve_unknown        = _pending.api_resolve_unknown
#   reject_pending             = _pending.reject_pending
#   edit_pending               = _pending.edit_pending
#   api_undo                   = _pending.api_undo
#   api_room_pending           = _pending.api_room_pending
#   api_global_pending         = _pending.api_global_pending
#   api_apply_pending          = _pending.api_apply_pending
#   api_reject_pending         = _pending.api_reject_pending
#   api_edit_pending           = _pending.api_edit_pending
#   _notify_new_pending        = _pending._notify_new_pending
#   _pending_push_enabled      = _pending._pending_push_enabled
#   _registry_signature        = _pending._registry_signature
#   get_pending                = _pending.get_pending
#   _take_choice               = _pending._take_choice
#   _link_choice_actions       = _pending._link_choice_actions
#   run_choice                 = _pending.run_choice
# Adding a new method here? Add a matching binding line in app.py.
# ─────────────────────────────────────────────────────────────────────


def _actions_log_path(self) -> Path:
    return self.data_dir / "actions.jsonl"


def _pending_dir(self) -> Path:
    return self.data_subdir("pending")


def _pending_store(self) -> JsonRecordStore:
    return JsonRecordStore(self._pending_dir(), label="action id", pattern="act-*.json")


def _pending_path(self, action_id: str) -> Path:
    """Resolve an action id to its file. Raises on an id carrying a path
    separator — ``{action_id}`` in the route excludes ``/`` but not ``\\``,
    which is a separator on Windows, so an encoded ``..\\`` used to reach
    outside this directory (verified on a sandbox 2026-08-08)."""
    return self._pending_store().path(action_id)


def _sandbox_root(self) -> Path:
    """Root for per-action sandbox dirs used by `[DO:rooms.write_note]`."""
    return self.data_subdir("sandboxes")


def _prepare_write_note(self, action: dict) -> None:
    """For `[DO:rooms.write_note({path, content})]` tokens, capture the
    proposed write into a sandbox dir + attach `proposed_changes` to the
    action so the pending card can render a diff before any vault file
    changes. Mutates `action` in place.

    On any failure (bad args, path traversal, missing vault), attaches an
    `error` field so the UI can surface it without crashing the gate.
    """
    args = action.get("args") or {}
    rel_path = (args.get("path") or "").strip()
    content = args.get("content")
    if not rel_path or content is None:
        action["error"] = "write_note requires 'path' and 'content' args"
        return
    vault_root = self.kernel.config.notes_path
    if not vault_root:
        action["error"] = "no vault configured (set notes.path in emptyos.toml)"
        return
    try:
        sw = SandboxedWrite(
            action_id=action["id"],
            vault_root=vault_root,
            rel_path=rel_path,
            content=str(content),
            sandbox_root=self._sandbox_root(),
        )
        sw.capture()
    except ValueError as e:
        action["error"] = str(e)[:200]
        return
    except Exception as e:
        action["error"] = f"sandbox capture failed: {e!s:.200}"
        return
    action["proposed_changes"] = [{
        "path": rel_path,
        "sandbox_id": action["id"],
        "diff_lines": sw.diff_lines(),
    }]


def _prepare_repo_edit(self, action: dict) -> None:
    """For `[DO:repo.edit({path, old, new})]` tokens: read the current
    file, compute the post-replace content, sandbox it for diff preview."""
    args = action.get("args") or {}
    rel_path = (args.get("path") or "").strip()
    old = args.get("old")
    new = args.get("new")
    if not rel_path:
        action["error"] = "repo.edit requires 'path' arg"
        return
    if not isinstance(old, str) or not old:
        action["error"] = "repo.edit requires non-empty 'old' arg"
        return
    if not isinstance(new, str):
        action["error"] = "repo.edit requires string 'new' arg"
        return
    repo_root = self.repo_root
    target = (repo_root / rel_path).resolve()
    try:
        target.relative_to(repo_root)
    except ValueError:
        action["error"] = f"path escapes repo root: {rel_path!r}"
        return
    if not target.exists():
        action["error"] = f"not found: {rel_path!r}"
        return
    if target.is_dir():
        action["error"] = f"is a directory: {rel_path!r}"
        return
    try:
        current = target.read_text(encoding="utf-8")
    except OSError as e:
        action["error"] = f"read failed: {e!s:.200}"
        return
    count = current.count(old)
    if count == 0:
        action["error"] = "`old` not found in file"
        return
    if count > 1:
        action["error"] = (
            f"`old` matches {count} times — agent must regenerate with "
            "surrounding context for uniqueness"
        )
        return
    proposed = current.replace(old, new, 1)
    try:
        sw = SandboxedWrite(
            action_id=action["id"],
            vault_root=repo_root,
            rel_path=rel_path,
            content=proposed,
            sandbox_root=self._sandbox_root(),
        )
        sw.capture()
    except ValueError as e:
        action["error"] = str(e)[:200]
        return
    except Exception as e:
        action["error"] = f"sandbox capture failed: {e!s:.200}"
        return
    action["proposed_changes"] = [{
        "path": rel_path,
        "sandbox_id": action["id"],
        "diff_lines": sw.diff_lines(),
    }]


def _prepare_repo_write(self, action: dict) -> None:
    """For `[DO:repo.write({path, content})]` tokens: sandbox the proposed
    full-file write. New files render as all-adds in the diff."""
    args = action.get("args") or {}
    rel_path = (args.get("path") or "").strip()
    content = args.get("content")
    if not rel_path:
        action["error"] = "repo.write requires 'path' arg"
        return
    if not isinstance(content, str):
        action["error"] = "repo.write requires string 'content' arg"
        return
    repo_root = self.repo_root
    target = (repo_root / rel_path).resolve()
    try:
        target.relative_to(repo_root)
    except ValueError:
        action["error"] = f"path escapes repo root: {rel_path!r}"
        return
    if target.exists() and target.is_dir():
        action["error"] = f"is a directory: {rel_path!r}"
        return
    try:
        sw = SandboxedWrite(
            action_id=action["id"],
            vault_root=repo_root,
            rel_path=rel_path,
            content=content,
            sandbox_root=self._sandbox_root(),
        )
        sw.capture()
    except ValueError as e:
        action["error"] = str(e)[:200]
        return
    except Exception as e:
        action["error"] = f"sandbox capture failed: {e!s:.200}"
        return
    action["proposed_changes"] = [{
        "path": rel_path,
        "sandbox_id": action["id"],
        "diff_lines": sw.diff_lines(),
    }]


def _prepare_repo_exec(self, action: dict) -> None:
    """For `[DO:repo.exec({cmd, timeout?, cwd?, shell?})]` tokens: validate
    args + attach a `proposed_command` preview block. No sandbox dir —
    exec has no before/after state; the preview IS the command itself.

    Apply re-dispatches via call_app("repo", "exec", **args) — the work
    happens at apply time, not capture."""
    args = action.get("args") or {}
    cmd = args.get("cmd")
    if not isinstance(cmd, str) or not cmd.strip():
        action["error"] = "repo.exec requires non-empty 'cmd' arg"
        return
    timeout = args.get("timeout")
    if timeout is not None:
        try:
            timeout = int(timeout)
            if timeout <= 0 or timeout > 600:
                action["error"] = "'timeout' must be 1..600 seconds"
                return
        except (TypeError, ValueError):
            action["error"] = "'timeout' must be an integer (seconds)"
            return
    cwd = args.get("cwd")
    shell = args.get("shell") or ""
    action["proposed_command"] = {
        "cmd": cmd,
        "cwd": cwd or "(repo root)",
        "timeout": timeout or 30,
        "shell": shell or "(default)",
    }


def _save_pending(self, action: dict) -> None:
    # Atomic: `pending_claim` persists the claim inside its lock so it
    # survives a crash, which a torn write would defeat — the record would
    # fail to parse, read back as None, and vanish from the queue instead of
    # surfacing as `approving` for `resolve_unknown` to adjudicate.
    #
    # Deliberately does NOT push a notification here even though every
    # newly-created pending action passes through this function — it is
    # also the save path for `edit_pending` (status stays "pending" across
    # an args edit, by design) and other in-place status writes, so a save
    # is not the same event as a creation. Notify only at the two actual
    # creation points (`_gate_server_actions`, `save_pending_action`).
    self._pending_store().save(action)


def _load_pending(self, action_id: str) -> dict | None:
    return self._pending_store().load(action_id)


def _replay_results(self) -> JsonRecordStore:
    # Keep machine-readable results out of the pending-card API and bridge.
    return JsonRecordStore(self._pending_dir() / "replay-results", label="action id", pattern="act-*.json")


def _save_replay_result(self, action: dict, value) -> None:
    if (action.get("source_actor") or {}).get("type") == "replay":
        _replay_results(self).save({"id": action["id"], "value": action_result_value(value)})


def get_pending(self, action_id: str) -> dict | None:
    """Read one pending action by id."""
    return self._load_pending(action_id)


def _get_replay_pending(self, action_id: str) -> dict | None:
    """Read the machine-readable result of an applied Replay action."""
    action = self._load_pending(action_id)
    if action and action.get("status") == "applied":
        result = _replay_results(self).load(action_id)
        if result is not None and "value" in result:
            return {**action, "value": result["value"]}
    return action


def _lookup_inverse(self, app_id: str, method: str, *result) -> str:
    """Return the declared inverse method for app_id.method, or '' if none.

    Delegates to the shared, registry-aware resolver so a verb-registry-migrated
    app (whose legacy [provides.assistant] block was deleted) keeps its undo.
    Pass the call's result once it has run, so an add that added nothing is
    not recorded as undoable (see ``lookup_inverse``).
    """
    from emptyos.sdk.actions_log import lookup_inverse
    return lookup_inverse(self.kernel, app_id, method, *result)


def _decision_verb(self, app_id: str, method: str, eligible_set) -> str:
    """The verb name the autopilot gate should judge ``app_id.method`` by.

    The eligibility floor lists registry verb names (``task.add``), but a
    phone agent emits the surface wrapper it was offered
    (``task.voice_add_task``), so the literal name never matched and every
    such call gated. Map the wrapper to its registry verb — but only when it
    has a declared inverse, so anything that now runs by itself can be undone.
    A wrapper with no inverse keeps its literal name and stays behind a card.
    """
    verb = f"{app_id}.{method}"
    if eligible_set is not None and verb in eligible_set:
        return verb
    if not self._lookup_inverse(app_id, method):
        return verb
    from emptyos.sdk.actions_log import verb_for_method
    return verb_for_method(self.kernel, app_id, method) or verb


def _method_signature(self, app_id: str, method: str) -> str:
    """Introspect the real method signature so the LLM doesn't invent params.

    Falls back to the verb registry's declared ``args`` schema when the app
    isn't loaded yet — a bare "()" teaches the model nothing and it emits
    empty args (seen in the wild: telegram-bridge journal card with {}).
    """
    import inspect
    try:
        inst = self.kernel.apps.instances.get(app_id)
        fn = getattr(inst, method, None) if inst else None
        if not callable(fn):
            return self._registry_signature(app_id, method)
        params: list[str] = []
        for name, p in inspect.signature(fn).parameters.items():
            if name in ("self", "request", "cls"):
                continue
            if p.default is inspect.Parameter.empty:
                params.append(name)
            else:
                params.append(f"{name}={p.default!r}")
        return "(" + ", ".join(params) + ")"
    except Exception:
        return "()"


def _registry_signature(self, app_id: str, method: str) -> str:
    """Signature from the verb registry's args schema, for unloaded apps.

    Matches a VerbEntry by app id + any of its surface dispatch methods
    (canonical, voice, assistant). ``{text = "string", due = "string?"}``
    renders as ``(text, due?)`` — enough for the LLM not to invent params.
    """
    try:
        registry = self.kernel.apps.get_verbs()
        for e in registry:
            if e.app_id != app_id:
                continue
            methods = {e.method, e.method_for("voice"), e.method_for("assistant")}
            if method not in methods:
                continue
            parts = []
            for name, typ in (e.args or {}).items():
                optional = isinstance(typ, str) and typ.endswith("?")
                parts.append(f"{name}?" if optional else name)
            return "(" + ", ".join(parts) + ")"
    except Exception:
        pass
    return "()"


def _arg_gate_error(self, app_id: str, method: str, args, *, verb: str = "") -> str | None:
    """Gate 1 for the rooms dispatch paths. ``None`` = proceed.

    Thin wrapper over ``kernel.validate_verb_args`` so the three call sites in
    this module (agent auto-exec, grant auto-apply, user Apply) share one shape.
    No-op unless ``[verbs] arg_gate`` is on and the verb declared an ``args``
    schema — see the kernel method for the full contract.

    Applied to the user-clicked Apply path too, deliberately: the args were
    written by a model, not the user, so a readable "unexpected arg 'txt' —
    accepted: text" beats the deep ``TypeError`` they get today, and
    ``edit_pending`` already exists for them to correct it and retry.
    """
    if verb:
        try:
            entry = self.kernel.apps.get_verbs().get(verb)
        except Exception:
            return f"Could not resolve {verb} in the registry. Try again."
        if entry is None or (entry.app_id, entry.method) != (app_id, method):
            return f"{verb} no longer maps to {app_id}.{method}. Reject and rerun the recipe."
    gate = getattr(getattr(self, "kernel", None), "validate_verb_args", None)
    if not callable(gate):
        return None
    ok, why = gate(verb or f"{app_id}.{method}", args if isinstance(args, dict) else {})
    return None if ok else why


async def _execute_server_actions(self, response: str, agent: dict, *,
                                  room_id: str = "") -> tuple[str, list[dict]]:
    """Parse [DO:app.method(json_args)] from response, execute, return cleaned text + results.

    `[BUTTON:label|DO:app.method({...})]` wrappers are click-to-execute and
    are NOT auto-executed here — they pass through to the client, which
    renders them as buttons and POSTs /api/do when the user clicks.
    Without masking, this auto-exec parser would fire the inner [DO:]
    immediately and the user would see a "done" before clicking anything.

    When `agent.gate_mode == "gate"`, tokens land in the rooms pending
    queue instead of auto-executing — same review-gate machinery the
    CLI participant path uses. `room_id` must be provided for storage.
    """
    if agent.get("gate_mode") == "gate" and room_id:
        source_actor = {"type": "agent", "id": agent.get("id", "")}
        return await self._gate_server_actions(
            response, room_id=room_id, source_actor=source_actor,
        )

    # Force-gate any response containing an ALWAYS_GATE verb (repo.edit,
    # repo.write, repo.exec). Destructive code-writes never auto-execute —
    # the whole turn goes to the review gate so reads in the same turn
    # wait alongside the edits the user is reviewing.
    if room_id and _has_always_gate_token(response):
        source_actor = {"type": "agent", "id": agent.get("id", "")}
        return await self._gate_server_actions(
            response, room_id=room_id, source_actor=source_actor,
        )

    server_actions = agent.get("server_actions", {})
    if not server_actions:
        return response, []

    button_wrapped = re.compile(
        r'\[BUTTON:[^|\]]+\|DO:[\w-]+\.\w+\(\{.*?\}\)\]', re.DOTALL
    )
    button_spans: list[str] = []

    def _stash(m: re.Match) -> str:
        button_spans.append(m.group(0))
        return f"\x00BUTTON_DO_{len(button_spans) - 1}\x00"

    masked = button_wrapped.sub(_stash, response)

    results = []
    cleaned = masked

    for match in DO_RE.finditer(masked):
        app_id, method, args_str = match.group(1), match.group(2), match.group(3)
        # Validate against allowlist
        allowed_methods = server_actions.get(app_id, [])
        if method not in allowed_methods:
            results.append({"app": app_id, "method": method, "error": "not allowed", "ok": False})
            continue
        try:
            args = parse_llm_json(args_str, fallback={})
            gate_err = self._arg_gate_error(app_id, method, args)
            if gate_err:
                results.append({"app": app_id, "method": method, "error": gate_err, "ok": False})
                continue
            res = await self.call_app(app_id, method, **args)
            inverse = self._lookup_inverse(app_id, method, res)
            from emptyos.sdk.actions_log import record_action
            record_action(self._actions_log_path(), app=app_id, method=method,
                          args=args, result=res, inverse=inverse)
            # Parallel HMAC-chained audit. The undo log above carries raw
            # args + inverse for the Undo button; the audit chain is the
            # tamper-evident "what fired without a per-instance Apply"
            # record. Never let audit failure break the action path.
            try:
                from emptyos.sdk.autopilot import append_audit
                append_audit(
                    self.kernel.config.data_dir,
                    actor={"type": "agent", "id": agent.get("id", "")},
                    app=app_id, method=method, args=args,
                    grant_id=None,  # agent allowlist auto-applies aren't grant-driven
                    ok=True,
                )
            except Exception:
                pass
            results.append({
                "app": app_id, "method": method, "result": str(res)[:300],
                "ok": True, "reversible": bool(inverse),
                "links": self._action_result_links(app_id, res),
            })
        except Exception as e:
            results.append({"app": app_id, "method": method, "error": str(e)[:200], "ok": False})

    # Strip bare [DO:] tags from response text, then restore the
    # [BUTTON:|DO:] wrappers so the client renders them as buttons.
    cleaned = DO_RE.sub("", cleaned)
    for idx, original in enumerate(button_spans):
        cleaned = cleaned.replace(f"\x00BUTTON_DO_{idx}\x00", original)
    cleaned = cleaned.strip()
    return cleaned, results


@staticmethod
def _summarize_server_actions(results: list[dict]) -> str:
    """Fallback text when the LLM emits only [DO:] tags and nothing else.

    For reads (no inverse), include the result payload so the user sees data.
    For writes, a checkmark is enough — the server_results block below shows it
    and the Undo button covers reversibility.
    """
    if not results:
        return ""
    lines = []
    for r in results:
        label = f"{r.get('app', '?')}.{r.get('method', '?')}"
        if r.get("ok"):
            result = (r.get("result") or "").strip()
            if result and result not in ("None", "null", "[]", "{}"):
                lines.append(f"**{label}**\n{result}")
            else:
                lines.append(f"✓ {label}")
        else:
            lines.append(f"✗ {label} — {r.get('error', 'failed')}")
    return "\n\n".join(lines)


async def _gate_server_actions(
    self, response: str, *, room_id: str, source_actor: dict,
) -> tuple[str, list[dict]]:
    """Parse [DO:] tokens from `response`, save each as a pending action,
    return cleaned text + the saved entries.

    Autopilot grants (`.claude/rules/autopilot-grants.md`) can cause
    eligible verbs from this actor to skip the pending queue and apply
    immediately. The eligibility floor in `data/autopilot/policy.json`
    keeps free-form-content verbs (rooms.write_note, repo.*) and
    irreversible ones out of the grant path regardless of policy edits.
    """
    from emptyos.sdk.autopilot import append_audit, decide, eligible_floor_for_kernel

    cleaned, pending = extract_do_tokens(
        response, source_actor=source_actor, context={"room_id": room_id},
    )
    data_root = self.kernel.config.data_dir
    scope_candidates = [f"session:{room_id}", f"room:{room_id}", "global"]
    # Registry-derived eligibility floor for this turn (None = legacy floor).
    # Computed once — it's stable across the turn.
    eligible_set = eligible_floor_for_kernel(self.kernel)
    # Pivot 2026-06-07 (dark flag): when on, stable verbs auto-run by default
    # (no grant needed) unless held. Off = pre-pivot grant-or-gate behaviour.
    # config_flag degrades to the dark default on minimal kernels / test fakes.
    auto_stable = config_flag(self.kernel.config, "autopilot.auto_stable_default")
    # Per-actor budget ceiling (dark flag, default off). When on, decide()
    # overrides any `auto` outcome to `gate` (reason "over-budget") once the
    # actor's metered spend reaches its monthly cap — friction only, it can
    # never widen access. Spend is fed by the billing bridge
    # (`apps/public/standard/billing/app.py::_meter_spend`, flag
    # `autopilot.meter_spend`).
    enforce_budget = config_flag(self.kernel.config, "autopilot.enforce_budget_caps")
    for action in pending:
        # Sandbox-diff capture for vault writes: agent proposes content,
        # we stash it + a diff in data/apps/rooms/sandboxes/<id>/, the
        # pending card renders the diff, Apply replays the write only on
        # explicit user click. No vault file changes until then.
        if action["app"] == "rooms" and action["method"] == "write_note":
            self._prepare_write_note(action)
            self._save_pending(action)
            continue
        elif action["app"] == "repo" and action["method"] == "edit":
            self._prepare_repo_edit(action)
            self._save_pending(action)
            continue
        elif action["app"] == "repo" and action["method"] == "write":
            self._prepare_repo_write(action)
            self._save_pending(action)
            continue
        elif action["app"] == "repo" and action["method"] == "exec":
            self._prepare_repo_exec(action)
            self._save_pending(action)
            continue

        # Auto-vs-gate decision (`.claude/rules/autopilot-grants.md`). `decide()`
        # enforces the eligibility floor internally: a `gated`/`never` verb only
        # auto-runs via a matching grant; a `stable` verb auto-runs by default
        # (when the dark flag is on) unless held. Non-eligible verbs fall to
        # pending. `grant_id` is None for the stable-default path.
        verb = self._decision_verb(action["app"], action["method"], eligible_set)
        if verb != f"{action['app']}.{action['method']}":
            # Surfaces show this name, so a hold or grant written from what the
            # user reads names the verb the gate actually judged.
            action["decided_as"] = verb
        decision = decide(
            data_root,
            actor_type=(source_actor or {}).get("type") or "",
            actor_id=(source_actor or {}).get("id") or "",
            verb=verb,
            scope_candidates=scope_candidates,
            eligible=eligible_set,
            auto_stable=auto_stable,
            enforce_budget=enforce_budget,
        )
        if decision["action"] != "auto":
            # Preserve informative gate reasons ("held", "over-budget") on the
            # record for the audit trail — including the grant that *would*
            # have fired had the actor been under its budget cap. The
            # uninformative default ("no-grant") stays off the record.
            if decision.get("reason") and decision["reason"] != "no-grant":
                action["gate_reason"] = decision["reason"]
                if decision.get("grant_id"):
                    action["gate_grant_id"] = decision["grant_id"]
            self._save_pending(action)
            continue
        grant_id = decision.get("grant_id")

        # Auto-apply path. Capture into the same pending file so the global
        # dashboard / activity drawer can show the entry with its
        # resolved status; client-side UI is unchanged.
        gate_err = self._arg_gate_error(
            action["app"], action["method"], action.get("args") or {},
        )
        if gate_err:
            # A grant says this verb may auto-run; it does not say a malformed
            # call may. Drop back to the review queue rather than dispatching —
            # the user sees the reason on the card and can fix it via Edit.
            action["status"] = "pending"
            action["error"] = gate_err
            action["gate_reason"] = "bad-args"
            self._save_pending(action)
            continue

        try:
            result = await self.call_app(
                action["app"], action["method"], **(action.get("args") or {}),
            )
            action["status"] = "applied"
            action["result"] = str(result)[:500]
            _keep_choices(action, result)
            action["grant_id"] = grant_id
            action["auto_reason"] = decision.get("reason")
            action["resolved_ts"] = datetime.now(timezone.utc).isoformat()
            ok = True
            err: str | None = None
            # Record to the undo actions-log (with declared inverse) so
            # api_undo can reverse this auto-applied action — same shape the
            # agent path writes. Without this, a stable-default auto-apply
            # would be un-undoable, which breaks the audit+undo trust-net.
            inverse = self._lookup_inverse(action["app"], action["method"], result)
            action["reversible"] = bool(inverse)
            from emptyos.sdk.actions_log import record_action
            logged = record_action(self._actions_log_path(), app=action["app"],
                                   method=action["method"], args=action.get("args") or {},
                                   result=result, inverse=inverse)
            if inverse:
                # Addresses THIS action's log entry, so an Undo attached to
                # it (undo_action) reverses it and not whatever ran last.
                action["undo_id"] = logged["id"]
        except Exception as e:
            action["status"] = "failed"
            action["error"] = str(e)[:200]
            action["grant_id"] = grant_id
            action["auto_reason"] = decision.get("reason")
            action["resolved_ts"] = datetime.now(timezone.utc).isoformat()
            ok = False
            err = str(e)[:200]
        self._save_pending(action)
        try:
            append_audit(
                data_root,
                actor=source_actor or {},
                app=action["app"], method=action["method"],
                args=action.get("args") or {},
                grant_id=grant_id, ok=ok, error=err,
            )
        except Exception:
            pass
        self.spawn_background(self.emit("rooms:action_auto_applied", {
            "action_id": action["id"], "room_id": room_id,
            "app": action["app"], "method": action["method"],
            "grant_id": grant_id, "reason": decision.get("reason"), "ok": ok,
        }))

    still_pending = [a for a in pending if a.get("status") == "pending"]
    if still_pending:
        self.spawn_background(self._notify_new_pending(still_pending, room_id))
    return cleaned, pending


def _pending_push_enabled(self) -> bool:
    """Push-on-new-pending-action toggle (dark default). Flagged in gap
    analysis (pocket-no-push-notification): the review queue was pull-only
    — nothing told you a `[DO:]` landed until you opened the page."""
    return bool(self.setting_or_config(
        "rooms.feature.pending-push.enabled", False,
        config_key="feature.pending-push.enabled",
    ))


async def _notify_new_pending(self, actions: list[dict], room_id: str) -> None:
    if not self._pending_push_enabled():
        return
    verbs = "; ".join(f"{a['app']}.{a['method']}" for a in actions[:3])
    label = f"{len(actions)} action{'s' if len(actions) != 1 else ''} awaiting review"
    await self.proactive_notify(
        kind="rooms-pending",
        text=f"{label}: {verbs}",
        dedup_key="rooms-pending:" + "-".join(a["id"] for a in actions),
        priority="info",
        link={"text": "Review", "href": "/rooms/"},
    )


# A verb's result may offer follow-ups — the same verb with other arguments
# (the pantry's "did you mean 烤箱蔬菜鸡腿 1份?"). Product bounds: how many, and
# how long a label may be, so a card's buttons stay readable.
CHOICES_MAX = 3
CHOICE_LABEL_MAX = 40


def _keep_choices(action: dict, result) -> None:
    """Copy a result's well-formed ``choices`` onto the action record. Only a
    label, a JSON args object and an optional ``group`` survive (choices in
    one group are alternatives: taking one retires the rest). ``run_choice``
    refuses anything but the action's own verb."""
    raw = result.get("choices") if isinstance(result, dict) else None
    if not isinstance(raw, list):
        return
    kept = []
    for c in raw:
        if not (isinstance(c, dict) and isinstance(c.get("label"), str) and c["label"].strip()
                and isinstance(c.get("args"), dict)):
            continue
        try:
            args = json.loads(json.dumps(c["args"]))  # the record is JSON; drop what is not
        except (TypeError, ValueError):
            continue
        choice = {"label": c["label"][:CHOICE_LABEL_MAX], "args": args}
        if isinstance(c.get("group"), int) and not isinstance(c["group"], bool):
            choice["group"] = c["group"]
        kept.append(choice)
    if kept[:CHOICES_MAX]:
        action["choices"] = kept[:CHOICES_MAX]


def _take_choice(self, action_id: str, index: int) -> tuple[dict | None, dict | None, str]:
    """Claim one offered choice, once. Synchronous on purpose: the load, the
    check and the save run with no await between them, so two taps cannot both
    win. Returns (action, choice, error)."""
    action = self.get_pending(action_id)
    if not action:
        return None, None, "No such action."
    choices = action.get("choices") or []
    if not isinstance(index, int) or not 0 <= index < len(choices):
        return action, None, "That choice is not on offer."
    if action.get("undone_ts"):
        return action, None, "That was undone."
    taken = action.get("choices_taken") or []
    if index in taken:
        return action, None, "Already chosen."
    group = choices[index].get("group")
    siblings = [i for i, c in enumerate(choices) if group is not None and c.get("group") == group]
    action["choices_taken"] = sorted({*taken, index, *siblings})
    self._save_pending(action)
    return action, choices[index], ""


def _link_choice_actions(self, action_id: str, child_ids: list[str]) -> None:
    """Record on the original action which actions its choice buttons ran, so
    a reader of the original (the phone's next-turn summary) can follow it to
    what the tap actually did. Synchronous on purpose, like ``_take_choice``:
    the reload and the save run with no await between them."""
    action = self.get_pending(action_id)
    if not action or not child_ids:
        return
    action["choice_actions"] = [*(action.get("choice_actions") or []), *child_ids]
    self._save_pending(action)


async def run_choice(self, action_id: str, index: int, *, max_age_s: float = 86400) -> dict:
    """Run one follow-up a verb offered, as a fresh action through the gate.

    The new action is the original's app and method with the choice's args,
    proposed by the original actor in the original room, so it is judged,
    auto-run, recorded and undoable exactly as if the actor had emitted it.
    Refuses a second tap on the same choice (or on an alternative to it),
    a choice on an undone action, and one older than ``max_age_s`` (0 = no
    limit). The token is parsed before anything runs and refused unless it is
    exactly this verb with exactly these args, so args cannot smuggle in a
    second action. Returns ``{ok, actions?, message?}``.
    """
    from emptyos.sdk.utils import is_past_ttl
    action = self.get_pending(action_id)
    if action and max_age_s and is_past_ttl(str(action.get("ts", "")), max_age_s,
                                            datetime.now(timezone.utc).isoformat()):
        return {"ok": False, "message": "This card has expired."}
    action, choice, err = self._take_choice(action_id, index)
    if err:
        return {"ok": False, "message": err}
    token = (f"[DO:{action['app']}.{action['method']}("
             f"{json.dumps(choice['args'], ensure_ascii=False)})]")
    _, parsed = extract_do_tokens(token, source_actor={})
    if not (len(parsed) == 1 and parsed[0]["app"] == action["app"]
            and parsed[0]["method"] == action["method"] and parsed[0]["args"] == choice["args"]):
        return {"ok": False, "message": "That choice could not be run safely."}
    _, actions = await self._gate_server_actions(
        token, room_id=action.get("room_id") or "",
        source_actor=action.get("source_actor") or {},
    )
    if actions:
        self._link_choice_actions(action_id, [a["id"] for a in actions if a.get("id")])
    return {"ok": bool(actions), "actions": actions,
            "message": "" if actions else "The choice could not be run."}


async def save_pending_action(
    self,
    *,
    app: str,
    method: str,
    args: dict | None = None,
    source_actor: dict | None = None,
    room_id: str = "",
) -> dict:
    """File a pending action directly, without parsing a ``[DO:]`` token.

    Used by apps that want to propose state changes through the review-gate
    paradigm (`.claude/rules/proposed-action.md`) without going via a chat
    surface — e.g. video-digest extracting KB-note candidates, or any future
    app proposing a write the user should approve.

    Returns the saved action dict (includes the generated ``id``). The action
    lands in ``data/apps/rooms/pending/<id>.json`` exactly as token-driven
    pending actions do, surfaces on the global pending dashboard, and is
    applied / rejected via the same endpoints.

    The same per-verb prep paths used by ``_gate_server_actions`` run here
    too, so vault-write proposals get the same diff-capture treatment.
    """
    action = {
        "id": "act-" + uuid.uuid4().hex[:10],
        "room_id": room_id,
        "ts": datetime.now(timezone.utc).isoformat(),
        "source_actor": source_actor or {"type": "app", "id": ""},
        "app": app,
        "method": method,
        "args": args or {},
        "status": "pending",
    }
    if action["app"] == "rooms" and action["method"] == "write_note":
        self._prepare_write_note(action)
    elif action["app"] == "repo" and action["method"] == "edit":
        self._prepare_repo_edit(action)
    elif action["app"] == "repo" and action["method"] == "write":
        self._prepare_repo_write(action)
    elif action["app"] == "repo" and action["method"] == "exec":
        self._prepare_repo_exec(action)
    self._save_pending(action)
    self.spawn_background(
        self.emit(
            "rooms:action_proposed",
            {
                "action_id": action["id"],
                "app": app,
                "method": method,
                "source_actor": action["source_actor"],
                "room_id": room_id,
            },
        )
    )
    if action.get("status") == "pending":
        self.spawn_background(self._notify_new_pending([action], room_id))
    return action


def _scan_pending(pending_dir: Path, room_id: str, want: set[str]) -> list[dict]:
    """The blocking half of ``list_pending`` — one read per action file.

    Module-level and free of ``self`` so it can be handed to a worker thread
    whole. Every action ever proposed stays in this directory (resolved ones
    keep their status for the audit trail), so the scan is O(all history) even
    when the answer is "18 are open" — which is what makes running it on the
    event loop untenable rather than merely wasteful.
    """
    out: list[dict] = []
    for f in pending_dir.glob("act-*.json"):
        try:
            a = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        if room_id and a.get("room_id") != room_id:
            continue
        if want and a.get("status") not in want:
            continue
        out.append(a)
    out.sort(key=lambda x: x.get("ts", ""))
    return out


async def list_pending(self, room_id: str = "", status: str = "pending") -> list[dict]:
    """List pending actions, optionally filtered by room and status.

    ``status="open"`` selects everything still waiting on the user: `pending`
    (awaiting Apply/Reject) plus `approving` (claimed, then the process died
    mid-execution — outcome unknown). Any other value is an exact match, and
    "" means no filter, so existing callers are unaffected.

    The `approving` case is why "open" exists: every surface used to filter
    `status == "pending"` exactly, so an interrupted action vanished from every
    count and list — while the card renderer's else-branch displayed it as
    "failed", asserting failure about something that may have succeeded.

    Sorted by timestamp ascending.

    **Async because the scan blocks.** This was a plain ``def``, and
    ``call_app`` invokes a sync target inline, so every caller — two hub
    panels, two routes, the page-companion context builder — read the whole
    directory on the event loop. On 2026-08-15 that wedged the daemon for 50s
    and the watchdog killed it; py-spy caught the main thread inside ``open()``
    under ``panel_pending_count``. The hub fans its panels out 114 ways, so the
    home screen paid the scan twice per load. It is a pure read with no
    check-then-act, so offloading introduces no TOCTOU (the ``def`` → ``async
    def`` hazard in ``.claude/rules/dev-gotchas.md`` is about read-modify-write,
    which this is not).
    """
    if status == "open":
        want = {"pending", CLAIMED}
    elif status:
        want = {status}
    else:
        want = set()
    return await asyncio.to_thread(_scan_pending, self._pending_dir(), room_id, want)


def _append_pending_decision(
    self,
    action: dict,
    *,
    channel: str,
    approver_binding: dict | None,
    decision: str,
    ok: bool,
) -> None:
    binding = dict(approver_binding or {})
    binding.setdefault("type", "surface-context")
    if action.get("room_id"):
        binding.setdefault("room_id", action["room_id"])
    config = getattr(getattr(self, "kernel", None), "config", None)
    safe_append_decision_audit(
        getattr(config, "data_dir", None),
        action=action,
        channel=channel,
        approver_binding=binding,
        decision=decision,
        ok=ok,
    )


async def apply_pending(
    self,
    action_id: str,
    *,
    channel: str = "rooms",
    approver_binding: dict | None = None,
) -> dict:
    """Execute a pending action via call_app, mark it applied.

    Sandboxed actions (those carrying `proposed_changes` from
    `[DO:rooms.write_note]`) bypass call_app — the resolved write is
    replayed via `SandboxedWrite.apply()` instead. Stale captures (the
    vault file changed since the diff was shown) fail rather than
    clobber whatever moved underneath.
    """
    # Claim atomically BEFORE the side effect. Two concurrent Applies (HTTP
    # route + Telegram callback) otherwise both pass a bare status check and
    # both execute — measured, see TestApplyPendingConcurrency.
    action, claim_err = await claim_pending(
        self.write_lock(f"pending:{action_id}"),
        self._load_pending,
        self._save_pending,
        action_id,
    )
    if claim_err:
        return claim_err
    validation_failed = action.get("gate_reason") in ("bad-args", "apply-validation")
    if action.get("error") and not validation_failed:
        # Gate-time prep already failed (bad args, no vault, etc.).
        action["status"] = "failed"
        action["resolved_ts"] = datetime.now(timezone.utc).isoformat()
        self._save_pending(action)
        _append_pending_decision(
            self, action, channel=channel, approver_binding=approver_binding,
            decision="approve", ok=False,
        )
        return {"error": action["error"], "action": action}
    proposed = action.get("proposed_changes") or []
    actor = action.get("source_actor") or {}
    registered = actor.get("verb") if actor.get("type") == "replay" else None
    if registered or not proposed:
        gate_err = self._arg_gate_error(
            action["app"], action["method"], action.get("args") or {}, verb=registered or "",
        )
        if gate_err:
            # Validation happens before any effect, so the card remains open.
            action["status"] = "pending"
            action["error"] = gate_err
            action["gate_reason"] = "apply-validation"
            self._save_pending(action)
            _append_pending_decision(
                self, action, channel=channel, approver_binding=approver_binding,
                decision="approve", ok=False,
            )
            return {"error": gate_err, "action": action}
    if validation_failed:
        action.pop("error", None)
        action.pop("gate_reason", None)

    if proposed:
        try:
            applied_paths: list[str] = []
            for change in proposed:
                sw = load_sandbox(
                    change.get("sandbox_id") or action_id,
                    self._sandbox_root(),
                )
                if sw is None:
                    raise RuntimeError(
                        f"sandbox missing for {change.get('path')!r}; "
                        "agent must regenerate"
                    )
                sw.apply()
                applied_paths.append(change.get("path") or "")
                sw.discard()
        except StaleSandbox as e:
            action["status"] = "failed"
            action["error"] = str(e)[:200]
            action["resolved_ts"] = datetime.now(timezone.utc).isoformat()
            self._save_pending(action)
            _append_pending_decision(
                self, action, channel=channel, approver_binding=approver_binding,
                decision="approve", ok=False,
            )
            return {"error": action["error"], "action": action}
        except Exception as e:
            action["status"] = "failed"
            action["error"] = str(e)[:200]
            action["resolved_ts"] = datetime.now(timezone.utc).isoformat()
            self._save_pending(action)
            _append_pending_decision(
                self, action, channel=channel, approver_binding=approver_binding,
                decision="approve", ok=False,
            )
            return {"error": action["error"], "action": action}
        action["status"] = "applied"
        action["result"] = f"wrote {len(applied_paths)} file(s): " + \
            ", ".join(applied_paths)
        action["resolved_ts"] = datetime.now(timezone.utc).isoformat()
        _save_replay_result(self, action, {"paths": applied_paths})
        self._save_pending(action)
        _append_pending_decision(
            self, action, channel=channel, approver_binding=approver_binding,
            decision="approve", ok=True,
        )
        await self.emit("rooms:note_written", {
            "action_id": action_id, "room_id": action.get("room_id"),
            "paths": applied_paths,
        })
        await self.emit("rooms:action_applied", {
            "action_id": action_id, "room_id": action.get("room_id"),
            "app": action["app"], "method": action["method"],
        })
        return action
    try:
        result = await self.call_app(
            action["app"], action["method"], **(action.get("args") or {}),
        )
    except Exception as e:
        error = str(e)
    else:
        error = action_result_error(result)
    if error is not None:
        action["status"] = "failed"
        action["error"] = error[:200]
        action["resolved_ts"] = datetime.now(timezone.utc).isoformat()
        self._save_pending(action)
        _append_pending_decision(
            self, action, channel=channel, approver_binding=approver_binding,
            decision="approve", ok=False,
        )
        return {"error": action["error"], "action": action}
    action["status"] = "applied"
    action["result"] = str(result)[:500]
    action["links"] = self._action_result_links(action["app"], result)
    action["resolved_ts"] = datetime.now(timezone.utc).isoformat()
    _save_replay_result(self, action, result)
    self._save_pending(action)
    _append_pending_decision(
        self, action, channel=channel, approver_binding=approver_binding,
        decision="approve", ok=True,
    )
    await self.emit("rooms:action_applied", {
        "action_id": action_id, "room_id": action.get("room_id"),
        "app": action["app"], "method": action["method"],
    })
    return action


async def reject_pending(
    self,
    action_id: str,
    *,
    channel: str = "rooms",
    approver_binding: dict | None = None,
) -> dict:
    """Mark a pending action rejected without executing. Sandboxed
    actions also have their captured sandbox dir discarded so we don't
    accumulate orphans."""
    # Same lock as apply: a reject is a claim that needs no execution. Without
    # it, Reject persists "rejected" while Apply is mid-await and Apply's later
    # write silently discards the user's decision — and still executes.
    action, claim_err = await claim_pending(
        self.write_lock(f"pending:{action_id}"),
        self._load_pending,
        self._save_pending,
        action_id,
        claim_status="rejected",
    )
    if claim_err:
        return claim_err
    for change in action.get("proposed_changes") or []:
        sw = load_sandbox(
            change.get("sandbox_id") or action_id, self._sandbox_root(),
        )
        if sw is not None:
            sw.discard()
    action["resolved_ts"] = datetime.now(timezone.utc).isoformat()
    self._save_pending(action)
    _append_pending_decision(
        self, action, channel=channel, approver_binding=approver_binding,
        decision="reject", ok=True,
    )
    await self.emit("rooms:action_rejected", {
        "action_id": action_id, "room_id": action.get("room_id"),
    })
    return action


def edit_pending(self, action_id: str, args: dict) -> dict:
    """Replace a pending action's args before Apply (modify-params-then-apply).

    Only ``args`` is editable — never ``app``/``method``; changing the verb
    would be a different action sneaking past the gate. Diff-shaped actions
    (sandbox captures / ALWAYS_GATE_VERBS) are refused: their sandbox was
    captured from the original args, so the rendered diff — the whole value
    of that gate — would no longer match. The original args are kept on the
    record (``args_original``) so the audit trail shows the human edit.
    """
    # ── Why this needs no lock, unlike apply/reject ──────────────────────
    # This function is SYNCHRONOUS: load -> check -> mutate -> save with no
    # `await`. On the single-threaded event loop that makes the whole
    # read-modify-write atomic with respect to other tasks — nothing can
    # interleave between the status check and the save, so an edit can never
    # resurrect an action that apply has already claimed.
    #
    # KEEP IT SYNCHRONOUS. Adding any `await` here silently reintroduces the
    # TOCTOU that apply/reject were fixed for, in its worst form: an edit
    # landing after apply's claim would write new args AND reset status to
    # "pending", re-arming a mid-flight action for a second approval. If this
    # ever needs to await, make it `async` and wrap the body in
    # `async with self.write_lock(f"pending:{action_id}")` — the same key
    # apply/reject use.
    action = self._load_pending(action_id)
    if not action:
        return {"error": "action not found"}
    if action.get("status") != "pending":
        return {"error": f"already {action.get('status')}"}
    if (
        action.get("proposed_changes")
        or (action.get("app"), action.get("method")) in ALWAYS_GATE_VERBS
    ):
        return {"error": "diff-shaped actions are not editable; reject and regenerate"}
    if not isinstance(args, dict):
        return {"error": "args must be an object"}
    if "args_original" not in action:
        action["args_original"] = action.get("args") or {}
    action["args"] = args
    if action.get("gate_reason") in ("bad-args", "apply-validation"):
        action.pop("error", None)
        action.pop("gate_reason", None)
    action["edited"] = True
    action["edited_ts"] = datetime.now(timezone.utc).isoformat()
    self._save_pending(action)
    return action


@web_route("POST", "/api/undo")
async def api_undo(self, request):
    """Undo the last reversible [DO:] action by calling its declared inverse.

    Reversal logic lives in the shared undo log (emptyos.sdk.actions_log); this
    route wraps it with the rooms:undo emit + the rooms response shape.
    """
    from emptyos.sdk.actions_log import undo_last
    out = await undo_last(self._actions_log_path(), self.call_app)
    if out.get("ok"):
        undid = out.get("undid", {})
        await self.emit("rooms:undo", {
            "app": undid.get("app"), "method": undid.get("method"),
            "inverse": undid.get("inverse"),
        })
    return out


async def undo_action(self, action_id: str, *, max_age_s: float = 0) -> dict:
    """Undo one auto-applied action by its pending id (a phone Undo button).

    Reverses exactly that action's log entry — not "the last thing" — and
    refuses a second tap, an action that was never auto-applied, or one older
    than ``max_age_s`` (0 = no limit). Returns ``{ok, message?, already?,
    expired?, action?}``.
    """
    action = self.get_pending(action_id)
    if not action:
        return {"ok": False, "message": "No such action."}
    if action.get("undone_ts"):
        return {"ok": False, "already": True, "message": "Already undone.", "action": action}
    if action.get("status") != "applied" or not action.get("undo_id"):
        return {"ok": False, "message": "This action can't be undone.", "action": action}
    from emptyos.sdk.actions_log import undo_entry
    out = await undo_entry(self._actions_log_path(), self.call_app, action["undo_id"],
                           max_age_s=max_age_s)
    if out.get("ok") or out.get("already"):
        # `already`: reversed another way (undo-last, voice) — the card should
        # say so rather than keep offering an Undo that only refuses.
        # Re-read after the await so a concurrent change to the record is kept.
        action = self.get_pending(action_id) or action
        action["undone_ts"] = datetime.now(timezone.utc).isoformat()
        self._save_pending(action)
    if out.get("ok"):
        undid = out.get("undid", {})
        await self.emit("rooms:undo", {
            "app": undid.get("app"), "method": undid.get("method"),
            "inverse": undid.get("inverse"),
        })
    return {**out, "action": action}


@web_route("GET", "/api/rooms/{room_id}/pending")
async def api_room_pending(self, request):
    """[DO:] actions for a room needing the user. Defaults to status=open
    (pending + interrupted `approving`); ?status=all includes resolved
    entries, or pass an exact status."""
    room_id = request.path_params["room_id"]
    status = request.query_params.get("status", "open")
    if status == "all":
        status = ""
    return await self.list_pending(room_id, status=status)


@web_route("GET", "/api/pending")
async def api_global_pending(self, request):
    """All actions needing the user across every room. Used by the sidebar's
    global pending dashboard. Defaults to status=open (pending + interrupted
    `approving`); ?status=all includes resolved entries."""
    status = request.query_params.get("status", "open")
    if status == "all":
        status = ""
    return await self.list_pending(room_id="", status=status)


async def resolve_unknown(
    self,
    action_id: str,
    outcome: str,
    *,
    channel: str = "rooms",
    approver_binding: dict | None = None,
) -> dict:
    """Adjudicate an interrupted action — record what the human found.

    Only valid on an entry stuck at the claim marker (`approving`): we started
    the side effect and never recorded an outcome. The user checks whether it
    actually landed and records that here.

    This NEVER re-executes. A stuck claim may already have taken effect, so
    replaying it could double-apply — the exact bug the claim exists to prevent.
    Re-running requires a fresh proposal and a fresh approval.
    """
    if outcome not in ("applied", "failed"):
        return {"error": "outcome must be 'applied' or 'failed'"}
    async with self.write_lock(f"pending:{action_id}"):
        action = self._load_pending(action_id)
        if not action:
            return {"error": "action not found"}
        if not is_unknown_effect(action):
            return {"error": (
                f"not an interrupted action (status "
                f"{action.get('status')!r}) — nothing to adjudicate"
            )}
        action["status"] = outcome
        action["adjudicated"] = True
        action["resolved_ts"] = datetime.now(timezone.utc).isoformat()
        if outcome == "failed" and not action.get("error"):
            action["error"] = "interrupted mid-execution; marked failed by the user"
        self._save_pending(action)
    _append_pending_decision(
        self, action, channel=channel, approver_binding=approver_binding,
        decision="adjudicate", ok=True,
    )
    # Emit outside the lock — handlers may re-enter via call_app.
    await self.emit("rooms:action_adjudicated", {
        "action_id": action_id, "room_id": action.get("room_id"),
        "app": action["app"], "method": action["method"], "outcome": outcome,
    })
    return action


@web_route("POST", "/api/pending/{action_id}/resolve")
async def api_resolve_unknown(self, request):
    """Adjudicate an interrupted action. Body: ``{"outcome": "applied"|"failed"}``."""
    body = await self.safe_json(request)
    return await self.resolve_unknown(
        request.path_params["action_id"],
        str((body or {}).get("outcome", "")),
        channel="rooms-web",
    )


@web_route("POST", "/api/pending/{action_id}/apply")
async def api_apply_pending(self, request):
    return await self.apply_pending(
        request.path_params["action_id"], channel="rooms-web",
    )


@web_route("POST", "/api/pending/{action_id}/undo")
async def api_undo_pending(self, request):
    """Undo this auto-applied action (not "the last one") — the web twin of
    the phone Undo button."""
    from emptyos.sdk.utils import path_segment_error
    action_id = request.path_params["action_id"]
    err = path_segment_error(action_id, "action id")
    if err:
        return {"ok": False, "message": err}
    return await self.undo_action(action_id)


@web_route("POST", "/api/pending/{action_id}/reject")
async def api_reject_pending(self, request):
    return await self.reject_pending(
        request.path_params["action_id"], channel="rooms-web",
    )


@web_route("POST", "/api/pending/{action_id}/edit")
async def api_edit_pending(self, request):
    """Edit a pending action's args before Apply. Body: ``{"args": {...}}``."""
    try:
        body = await request.json()
    except Exception:
        return {"error": "invalid JSON body"}
    return self.edit_pending(
        request.path_params["action_id"], (body or {}).get("args"),
    )
