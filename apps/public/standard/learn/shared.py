"""Learn — module-level pure helpers shared across helper modules.

Extracted from app.py so helper modules (diagnostic.py) can use `_parse_lessons`
directly without cycling through the spine `.app` module (which imports them).

Pure functions only — no `self`, no kernel access, no I/O.
"""

from __future__ import annotations

import json


def _parse_lessons(fm: dict) -> list[dict]:
    """Read lessons from `lessons_json` (preferred, JSON-encoded string to dodge
    the vault YAML parser's nested-dict-list flattening) with fallback to the
    legacy `lessons` list. Returns a list of {slug, title, kind, duration_min}
    dicts; bad entries are skipped."""
    raw = fm.get("lessons_json")
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return [l for l in parsed if isinstance(l, dict)]
        except Exception:
            pass
    legacy = fm.get("lessons")
    if isinstance(legacy, list):
        return [l for l in legacy if isinstance(l, dict)]
    return []


def latest_quiz_scores(attempts) -> dict[int, int]:
    """Latest quiz score (0-100) per lesson index, from a progress file's
    `quiz_attempts`. A lesson with no attempt is absent, not 0. Malformed
    entries are skipped."""
    scores: dict[int, int] = {}
    for attempt in attempts if isinstance(attempts, list) else []:
        if not isinstance(attempt, dict):
            continue
        idx, score = attempt.get("lesson"), attempt.get("score")
        if type(idx) is int and type(score) in (int, float):
            scores[idx] = int(score)
    return scores


def mark_lesson_complete(progress: dict, idx: int, total: int, now_iso: str) -> bool:
    """Record lesson `idx` as complete in `progress` (mutates it). Returns True
    when this is the completion that finishes the course, so the caller emits
    the course event once."""
    completed = set(progress.get("completed_lessons") or [])
    completed.add(idx)
    progress["completed_lessons"] = sorted(completed)
    if total and len(completed) >= total and not progress.get("completed_at"):
        progress["completed_at"] = now_iso
        return True
    return False
