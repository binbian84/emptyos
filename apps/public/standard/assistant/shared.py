"""assistant — module-level constants shared across helper modules.

Extracted so helper modules (api_chat, slash) can import these directly
without cycling through the spine `.app` module.

Pure data only — no `self`, no kernel access, no I/O.
"""

from __future__ import annotations

# Verbs the assistant never runs itself, from any surface: the extension's
# /api/dispatch (even when the user clicked Apply on a card) and the slash
# commands (typed, or sent over the chat socket). These are the same shapes the
# rooms gate routes through ALWAYS_GATE_VERBS: diff-preview and
# irreversible-publish verbs whose value IS the review step. Forcing them
# through /rooms/ keeps the diff-render path the only way to land them.
REVIEW_GATED_VERBS: frozenset[tuple[str, str]] = frozenset({
    ("rooms", "write_note"),
    ("repo", "edit"),
    ("repo", "write"),
    ("repo", "exec"),
    ("publish", "deploy"),
})


def review_gate_message(app_id: str, method: str) -> str:
    return (
        f"{app_id}.{method} requires the rooms review gate — open "
        "/rooms/ to apply this action with its diff/impact preview."
    )
