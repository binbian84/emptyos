"""Pure markdown checkbox line transforms — no IO, no app state.

Each function takes a single task line (the raw text, no trailing newline)
and returns either the rewritten line, or ``(new_line, action)`` for the
toggle case which collapses two state transitions. Callers do the read /
write / emit dance.

Promoted from ``apps/public/core/task/mutations.py`` (2026-07-03) per that
module's own SDK-extraction note, once ``apps/public/standard/projects``
became the second consumer needing the same checkbox-flip + staleness-guard
primitives instead of hand-rolling a divergent regex copy. The task app
re-exports these names from ``apps/public/core/task/mutations.py`` so its
existing ``from . import mutations`` call sites need no changes.
"""

from __future__ import annotations

import re
from datetime import date, timedelta

from emptyos.sdk.utils import (
    DUE_INLINE_PATTERN,
    DUE_PATTERN,
    TASK_ID_RE,
    match_task,
    split_task_ids,
)

_DONE_DATE_RE = re.compile(r"\s*✅\s*\d{4}-\d{2}-\d{2}")
_DUE_DATE_RE = re.compile(r"\s*📅\s*\d{4}-\d{2}-\d{2}")
# The inline `due:` form the parser also reads (see DUE_INLINE_PATTERN). Kept
# separate so a strip/replace can reach it without touching the canonical 📅.
_DUE_INLINE_DATE_RE = re.compile(r"\s*\bdue:\s*\d{4}-\d{2}-\d{2}")
_BODY_RE = re.compile(r"^(\s*-\s*\[[ xX]\]\s*)(.*?)(\s*(?:📅|✅).*)?$")
_ACTION_TAG_RE = re.compile(r"\s*#(?:next|someday|waiting)\b")
_COMPLETION_NOTE_LABEL = "Completion note"

# ── Obsidian-Tasks priority markers (highest → lowest) ───────────────────────
# Insertion order is strongest-first so ``priority_level`` reports the highest
# marker when several are present.
PRIORITY_EMOJI = {
    "highest": "🔺",
    "high": "⏫",
    "medium": "🔼",
    "low": "🔽",
    "lowest": "⏬",
}
_PRIORITY_STRIP_RE = re.compile(r"\s*[" + "".join(PRIORITY_EMOJI.values()) + r"]")

# ── Recurrence (🔁 frequency) ────────────────────────────────────────────────
_RECUR_RE = re.compile(
    r"🔁\s*(daily|weekly|biweekly|fortnightly|monthly|yearly|annually)", re.IGNORECASE
)
_RECUR_DELTA = {
    "daily": timedelta(days=1),
    "weekly": timedelta(weeks=1),
    "biweekly": timedelta(weeks=2),
    "fortnightly": timedelta(weeks=2),
}


def is_open(line: str) -> bool:
    return "[ ]" in line


def is_done(line: str) -> bool:
    return "[x]" in line or "[X]" in line


def complete(line: str, today_str: str) -> str:
    """Mark an open task done. Caller must have checked ``is_open(line)``."""
    out = line.replace("[ ]", "[x]", 1)
    if "✅" not in out:
        out = out.rstrip() + f" ✅ {today_str}"
    return out


def task_text(line: str) -> str:
    """Return the indexed task text for a checkbox line, or empty when not a task.
    The 🆔 id is not part of it."""
    m, _ = match_task(line)
    return m.group(2).strip() if m else ""


def _split_body(line: str) -> tuple[str, str, str, str] | None:
    """``(checkbox prefix, body, trailing 📅/✅ markers, id fields)`` with the
    🆔 fields lifted out of wherever they sat, or None when not a checkbox.

    The rewrites below rejoin as prefix + body + ids + tail, so a task's id
    survives a body edit and lands right after the body, ahead of the date
    fields. With no id, ``ids`` is "" and the rejoin is exactly the old
    prefix + body + tail.
    """
    stripped, ids = split_task_ids(line)
    m = _BODY_RE.match(stripped)
    if not m:
        return None
    return m.group(1), m.group(2), m.group(3) or "", "".join(f" 🆔 {i}" for i in ids)


def text_matches(line: str, expected_text: str) -> bool:
    """Whether ``line``'s indexed task text equals ``expected_text``.

    An empty ``expected_text`` means "caller opted out of verification" and
    matches anything — generic helper behaviour. Callers that need the
    stale-line guard (e.g. complete-with-note) must require a non-empty text
    *before* calling this; an empty string here is NOT a safe identity check.
    """
    # A caller may hold the raw body with the 🆔 field still in it (the
    # projects page sends `_parse_tasks` text); task_text never has it.
    expected = split_task_ids((expected_text or "").strip())[0].strip()
    return not expected or task_text(line) == expected


def completion_note_lines(note: str) -> list[str]:
    """Return markdown child lines for a completion note.

    Continuation lines use blockquote markers so a note that starts with
    ``- [ ]`` cannot be re-indexed as a new task after whitespace stripping.
    """
    parts = [
        line.strip()
        for line in (note or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
        if line.strip()
    ]
    if not parts:
        return []
    return [f"  - {_COMPLETION_NOTE_LABEL}: {parts[0]}"] + [
        f"    > {line}" for line in parts[1:]
    ]


def reopen(line: str) -> str:
    """Re-open a completed task. Caller must have checked ``is_done(line)``."""
    out = line.replace("[x]", "[ ]", 1).replace("[X]", "[ ]", 1)
    return _DONE_DATE_RE.sub("", out)


def toggle(line: str, today_str: str) -> tuple[str, str] | tuple[None, None]:
    """Toggle a task line. Returns (new_line, action) or (None, None) if no checkbox."""
    if is_open(line):
        return complete(line, today_str), "completed"
    if is_done(line):
        return reopen(line), "reopened"
    return None, None


def set_due(line: str, new_due: str) -> str:
    """Replace or insert the due marker. Empty ``new_due`` strips it.

    Handles both syntaxes the parser reads — canonical ``📅 YYYY-MM-DD`` and
    the inline ``due:YYYY-MM-DD`` real users type. Updating a ``due:`` line in
    place is load-bearing: appending a 📅 instead leaves two contradictory
    dates on one line, and the human reads the stale one while the app uses
    the new one.
    """
    if not new_due:
        return _DUE_INLINE_DATE_RE.sub("", _DUE_DATE_RE.sub("", line))
    m = DUE_PATTERN.search(line)
    if m:
        return line[: m.start(1)] + new_due + line[m.end(1) :]
    m2 = DUE_INLINE_PATTERN.search(line)
    if m2:
        return line[: m2.start(1)] + new_due + line[m2.end(1) :]
    return line.rstrip() + f" 📅 {new_due}"


def snooze(line: str, days: int, from_date: date | None = None) -> str:
    """Push the due date forward by ``days``. Adds 📅 if the line had none."""
    new_due = ((from_date or date.today()) + timedelta(days=days)).isoformat()
    return set_due(line, new_due)


def set_actionability(line: str, state: str) -> str | None:
    """Set the ``#next``/``#someday``/``#waiting`` tag on a task line.

    Strips any existing actionability tag first, then appends the requested
    one (before trailing 📅/✅ markers). An empty/``"someday"``-without-need
    caller can pass ``state=""`` to strip all action tags and fall back to
    pure inference. Returns None if the line is not a checkbox.
    """
    parts = _split_body(line)
    if parts is None:
        return None
    prefix, body, tail, ids = parts
    body = _ACTION_TAG_RE.sub("", body).rstrip()
    if state in ("next", "someday", "waiting"):
        body = f"{body} #{state}" if body else f"#{state}"
    return prefix + body + ids + tail


def rewrite_text(line: str, new_text: str) -> str | None:
    """Rewrite the body between checkbox and trailing markers. None if line is not a checkbox.

    The line's 🆔 id is kept. A 🆔 field inside ``new_text`` is dropped rather
    than added: a task's identity is not changed by editing its words.
    """
    parts = _split_body(line)
    if parts is None:
        return None
    prefix, _, tail, ids = parts
    return prefix + split_task_ids(new_text)[0] + ids + tail


def matches(line: str, query_text: str, want_done: bool | None = None) -> bool:
    """True if ``line`` is a task whose body contains ``query_text``.

    ``want_done=False`` matches only open lines; ``True`` only done lines;
    ``None`` matches either.
    """
    if want_done is True and not is_done(line):
        return False
    if want_done is False and not is_open(line):
        return False
    # Also against the line without its 🆔 field: the index's display text
    # has none, and an id ahead of other fields (`Pay 🆔 x ⏫ 🔁 …`) would
    # otherwise split that text in two inside the raw line.
    return query_text in line or query_text in split_task_ids(line)[0]


# ── priority ─────────────────────────────────────────────────────────────────


def priority_level(text: str) -> str:
    """Level name of the strongest Obsidian-Tasks priority marker, or ''."""
    for level, emoji in PRIORITY_EMOJI.items():  # highest-first
        if emoji in (text or ""):
            return level
    return ""


def set_priority(line: str, level: str) -> str | None:
    """Set / replace / clear the priority marker on a task line.

    ``level`` ∈ highest/high/medium/low/lowest (empty clears). Strips every
    existing priority marker from the body first, so this is idempotent. The
    chosen marker lands at the end of the body, before any trailing 📅/✅.
    Returns None if the line is not a checkbox.
    """
    parts = _split_body(line)
    if parts is None:
        return None
    prefix, body, tail, ids = parts
    body = _PRIORITY_STRIP_RE.sub("", body).rstrip()
    lvl = (level or "").strip().lower()
    if lvl in PRIORITY_EMOJI:
        body = f"{body} {PRIORITY_EMOJI[lvl]}" if body else PRIORITY_EMOJI[lvl]
    return prefix + body + ids + tail


# ── recurrence ───────────────────────────────────────────────────────────────


def recurrence_freq(line: str) -> str:
    """The 🔁 recurrence frequency on a line (lowercased), or '' if none."""
    m = _RECUR_RE.search(line or "")
    return m.group(1).lower() if m else ""


def _add_months(base: date, months: int) -> date:
    """base + ``months`` calendar months, clamping the day (Jan 31 → Feb 28)."""
    month_index = base.month - 1 + months
    year = base.year + month_index // 12
    month = month_index % 12 + 1
    # Last valid day of the target month.
    if month == 12:
        last = 31
    else:
        last = (date(year, month + 1, 1) - timedelta(days=1)).day
    return date(year, month, min(base.day, last))


def next_occurrence(freq: str, base: date) -> date | None:
    """Next due date for a recurrence frequency after ``base``, or None."""
    f = (freq or "").lower()
    if f in _RECUR_DELTA:
        return base + _RECUR_DELTA[f]
    if f == "monthly":
        return _add_months(base, 1)
    if f in ("yearly", "annually"):
        return _add_months(base, 12)
    return None


def regenerate_recurring(line: str, completed_date: date) -> str | None:
    """Given a recurring task line, return a fresh OPEN line for the next
    occurrence, or None if the line has no 🔁 marker.

    Rolls from the line's existing 📅 due if present, else from
    ``completed_date``. The returned line is open (``[ ]``), keeps the body +
    🔁 marker, carries no ✅, and has the new 📅 due. It carries no 🆔 either:
    the next occurrence is a new task, and copying the id would give two tasks
    one identity. The Tasks plugin drops it the same way; giving the new task
    an id of its own is the versioned write path's job (plan row S2c).
    """
    freq = recurrence_freq(line)
    if not freq:
        return None
    base: date | None = None
    m = DUE_PATTERN.search(line)
    if m:
        try:
            base = date.fromisoformat(m.group(1)[:10])
        except (ValueError, TypeError):
            base = None
    if base is None:
        base = completed_date
    nxt = next_occurrence(freq, base)
    if nxt is None:
        return None
    fresh = reopen(line) if is_done(line) else line
    return set_due(TASK_ID_RE.sub("", fresh), nxt.isoformat())
