"""task — task write routes and field edits.

Extracted from app.py to keep the core spine atomic (P4 Atomic, CLAUDE.md
rule 4). Owns: the routes that change a task line in a note (add, complete,
toggle, snooze, reschedule, set a field, attach a room), ``set_field`` (the
writer other apps call through ``call_app``) and ``list_all``, the flat read
that pairs with it for boards. Every write in this module that reads a note and rewrites
it takes the spine's per-file lock.

Cross-module callers reach methods here via ``self.X`` after re-binding.
Reaches into other modules: self._file_lock, self._read_lines,
self._write_lines, self._idx and self.add on the spine.
Do not import from ``.app`` (it imports us, which would cycle).
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

from emptyos.sdk import web_route
from emptyos.sdk.utils import contained_path, match_task, split_task_ids

from . import mutations, queries

if TYPE_CHECKING:
    from .app import TaskApp  # noqa: F401 — for type hints only


# ─── Bind to TaskApp class as ────────────────────────────────
#   api_add                 = _editing.api_add
#   api_snooze_batch        = _editing.api_snooze_batch
#   api_attach_room         = _editing.api_attach_room
#   api_snooze              = _editing.api_snooze
#   api_complete            = _editing.api_complete
#   api_complete_with_note  = _editing.api_complete_with_note
#   api_toggle              = _editing.api_toggle
#   list_all                = _editing.list_all
#   set_field               = _editing.set_field
#   api_set_field           = _editing.api_set_field
#   _resolve_task_id        = _editing._resolve_task_id  # @staticmethod
#   api_set_due             = _editing.api_set_due
#   api_reschedule          = _editing.api_reschedule
# Adding a new method here? Add a matching binding line in app.py.
# ─────────────────────────────────────────────────────────────────────


# idempotent: a phone keeps a task added offline and sends it later, possibly twice
@web_route("POST", "/api/add", idempotent=True)
async def api_add(self, request):
    """Add a task from the web UI — body ``{text, due?, project?}``.

    Routes through ``add()`` (projects inbox by default), same as the
    CLI and cross-app callers.
    """
    data = await request.json()
    text = (data.get("text") or "").strip()
    if not text:
        return {"error": "text is required"}
    due = (data.get("due") or "").strip()
    # Natural-language quick-add: extract a due date + priority from the
    # typed text (deterministic, no LLM). Dark-flagged — off ⇒ the text is
    # used verbatim, byte-identical to before. An explicit ``due`` param
    # always wins over a parsed one.
    if self._nl_quickadd_enabled():
        parsed = queries.parse_quick_add(text)
        text = parsed["text"] or text
        if not due:
            due = parsed["due"]
        if parsed["priority"]:
            text = f"{text} {mutations.PRIORITY_EMOJI[parsed['priority']]}"
    try:
        task = await self.add(
            text,
            due=due,
            project=(data.get("project") or "").strip(),
        )
    except RuntimeError as e:
        return {"error": str(e)}
    return task.to_dict()


@web_route("POST", "/api/snooze-batch")
async def api_snooze_batch(self, request):
    """Bulk-reschedule open tasks — body ``{items: [{file, line}], days}``.

    Grouped per file with one locked read-modify-write each (same shape
    as ``archive_tasks``). Lines that are no longer open checkboxes are
    skipped rather than mangled.
    """
    data = await request.json()
    items = data.get("items")
    if not isinstance(items, list):
        return {"error": "items must be a list of {file, line}"}
    try:
        days = int(data.get("days", 7))
    except (TypeError, ValueError):
        return {"error": "days must be an integer"}

    by_file: dict[str, list[int]] = {}
    skipped = 0
    for it in items:
        f = (it.get("file") or "").replace("\\", "/") if isinstance(it, dict) else ""
        try:
            ln = int(it.get("line"))
        except (TypeError, AttributeError, ValueError):
            skipped += 1
            continue
        if not f or ln < 1:
            skipped += 1
            continue
        by_file.setdefault(f, []).append(ln)

    rescheduled = 0
    for f, lns in by_file.items():
        abs_src = self._abs_path(f)
        if not abs_src:
            skipped += len(lns)
            continue
        async with self._file_lock(f):
            try:
                lines = await self._read_lines(abs_src)
            except Exception:
                skipped += len(lns)
                continue
            changed = False
            for ln in lns:
                if 1 <= ln <= len(lines) and mutations.is_open(lines[ln - 1]):
                    lines[ln - 1] = mutations.snooze(lines[ln - 1], days)
                    rescheduled += 1
                    changed = True
                else:
                    skipped += 1
            if changed:
                await self._write_lines(abs_src, lines)
    if rescheduled:
        await self.emit(
            "task:updated", {"batch": "snooze", "count": rescheduled, "days": days}
        )
    return {"ok": True, "rescheduled": rescheduled, "skipped": skipped}


@web_route("POST", "/api/attach-room")
async def api_attach_room(self, request):
    """Append (or replace) a 🗨️ <room_id> marker on a task line so the
    room sees it under its attached-tasks panel. Mirrors the file+line
    addressing used by snooze/toggle. POST {file, line, room_id} or
    {file, line, room_id: ""} to detach.
    """
    import re
    data = await request.json()
    file_rel = data.get("file", "")
    line_num = int(data.get("line", 0))
    room_id = (data.get("room_id") or "").strip()

    abs_path = self._abs_path(file_rel)
    if not abs_path:
        return {"error": "No notes path configured"}
    # Same per-file lock as snooze/toggle: without it a marker written here can
    # overwrite a snooze or a completion that landed between the read and the write.
    async with self._file_lock(file_rel):
        lines = await self._read_lines(abs_path)
        if line_num < 1 or line_num > len(lines):
            return {"error": f"Line {line_num} out of range"}

        # Strip any existing room marker first — one task, one room.
        cleaned = re.sub(r"\s*\U0001f5e8️?\s*[A-Za-z0-9_\-]+", "", lines[line_num - 1]).rstrip()
        if room_id:
            cleaned = f"{cleaned} \U0001f5e8️ {room_id}"
        lines[line_num - 1] = cleaned
        await self._write_lines(abs_path, lines)
    return {
        "status": "attached" if room_id else "detached",
        "file": file_rel, "line": line_num, "room_id": room_id,
    }


@web_route("POST", "/api/snooze")
async def api_snooze(self, request):
    data = await self.read_json(request)
    file_rel = data.get("file", "")
    line_num = int(data.get("line", 0))
    days = int(data.get("days", 7))
    expected_text = data.get("text")
    # Existing line-only callers can omit text. Web actions send the
    # displayed text so moving or replacing that line refuses the write.
    if "text" in data:
        expected_text = (
            split_task_ids(expected_text.strip())[0].strip() if isinstance(expected_text, str) else ""
        )
        if not expected_text:
            return {"error": "Task text is required for verification"}

    abs_path = self._abs_path(file_rel)
    if not abs_path:
        return {"error": "No notes path configured"}
    async with self._file_lock(file_rel):
        lines = await self._read_lines(abs_path)
        if line_num < 1 or line_num > len(lines):
            if expected_text:
                return {"error": "Task changed; refresh and try again"}
            return {"error": f"Line {line_num} out of range"}

        target = lines[line_num - 1]
        if expected_text:
            parsed, _ = match_task(target)
            if not parsed or parsed.group(1) != " ":
                return {"error": "Task changed; refresh and try again"}
            if not mutations.text_matches(target, expected_text):
                # Projects exposes the raw body, including any due marker.
                raw_body = split_task_ids(target)[0].partition("- [ ] ")[2].strip()
                if expected_text != raw_body:
                    return {"error": "Task changed; refresh and try again"}
        new_line = mutations.snooze(target, days)
        lines[line_num - 1] = new_line
        await self._write_lines(abs_path, lines)

    from emptyos.sdk import DUE_PATTERN

    m = DUE_PATTERN.search(new_line)
    new_due = m.group(1) if m else ""
    return {"status": "snoozed", "file": file_rel, "line": line_num, "new_due": new_due}


@web_route("POST", "/api/complete")
async def api_complete(self, request):
    """Mark one task done. Body ``{file, line, text}``.

    One-way, unlike ``/api/toggle``: sent twice it completes once and then answers
    ``already-done``, so a caller that lost the first answer can ask again without
    un-ticking the task. ``text`` is the task as the caller last saw it; a line that
    has changed since is refused.
    """
    data = await self.read_json(request)
    if not isinstance(data, dict):
        return {"error": "a JSON object is required"}
    file_rel = str(data.get("file") or "").strip()
    expected_text = str(data.get("text") or "").strip()
    raw_line = data.get("line", 0)
    line_num = raw_line if isinstance(raw_line, int) and not isinstance(raw_line, bool) else 0
    if isinstance(raw_line, str) and raw_line.isascii() and raw_line.isdigit() and len(raw_line) <= 9:
        line_num = int(raw_line)
    if not expected_text:
        return {"error": "task text is required for verification"}
    abs_path = self._abs_path(file_rel)
    if not abs_path:
        return {"error": "No notes path configured"}
    # A task is ticked in a note, never in a file outside the notes folder.
    notes = Path(self._notes_dir())
    if not file_rel or contained_path(notes, notes / file_rel) is None:
        return {"error": "file must be a note inside the notes folder"}
    regenerated = None
    async with self._file_lock(file_rel):
        lines = await self._read_lines(abs_path)
        if line_num < 1 or line_num > len(lines):
            return {"error": f"Line {line_num} out of range"}
        target = lines[line_num - 1]
        if not mutations.text_matches(target, expected_text):
            return {"error": "Task changed; refresh and try again"}
        if mutations.is_done(target):
            return {"status": "already-done", "file": file_rel, "line": line_num}
        if not mutations.is_open(target):
            return {"error": "No checkbox found on this line"}
        lines[line_num - 1] = mutations.complete(target, date.today().isoformat())
        regenerated = self._regen_recurring(target)
        if regenerated:
            lines.insert(line_num, regenerated)  # fresh occurrence just below
        await self._write_lines(abs_path, lines)
    # emits stay outside the file lock so a handler can call back into this app
    await self.emit("task:completed", {"file": file_rel, "line": line_num, "text": mutations.task_text(target)})
    if regenerated:
        await self.emit("task:recurred", {"file": file_rel, "line": line_num})
    return {"status": "completed", "file": file_rel, "line": line_num, "recurred": bool(regenerated)}


@web_route("POST", "/api/complete-with-note")
async def api_complete_with_note(self, request):
    data = await request.json()
    file_rel = (data.get("file") or "").strip()
    expected_text = str(data.get("text") or "").strip()
    try:
        line_num = int(data.get("line", 0))
    except (TypeError, ValueError):
        line_num = 0
    note_lines = mutations.completion_note_lines(str(data.get("note") or ""))
    if not note_lines:
        return {"error": "note is required"}
    if not expected_text:
        return {"error": "task text is required for verification"}

    abs_path = self._abs_path(file_rel)
    if not abs_path:
        return {"error": "No notes path configured"}

    status = "completed"
    async with self._file_lock(file_rel):
        lines = await self._read_lines(abs_path)
        if line_num < 1 or line_num > len(lines):
            return {"error": f"Line {line_num} out of range"}

        target = lines[line_num - 1]
        if not mutations.text_matches(target, expected_text):
            return {"error": "Task changed; refresh and try again"}

        if mutations.is_open(target):
            lines[line_num - 1] = mutations.complete(target, date.today().isoformat())
        elif mutations.is_done(target):
            status = "noted"
        else:
            return {"error": "No checkbox found on this line"}

        lines[line_num:line_num] = note_lines
        regenerated = self._regen_recurring(target) if status == "completed" else None
        if regenerated:
            lines.insert(line_num + len(note_lines), regenerated)  # below the note block
        await self._write_lines(abs_path, lines)

    event_payload = {"file": file_rel, "line": line_num, "has_note": True}
    await self.emit(
        "task:completed" if status == "completed" else "task:updated",
        event_payload,
    )
    if regenerated:
        await self.emit("task:recurred", {"file": file_rel, "line": line_num})
    return {
        "status": status,
        "file": file_rel,
        "line": line_num,
        "note_lines": len(note_lines),
    }


@web_route("POST", "/api/toggle")
async def api_toggle(self, request):
    data = await request.json()
    file_rel = data.get("file", "")
    line_num = int(data.get("line", 0))
    expected_text = str(data.get("text") or "").strip()

    abs_path = self._abs_path(file_rel)
    if not abs_path:
        return {"error": "No notes path configured"}
    today_str = date.today().isoformat()
    async with self._file_lock(file_rel):
        lines = await self._read_lines(abs_path)
        if line_num < 1 or line_num > len(lines):
            return {"error": f"Line {line_num} out of range"}

        target = lines[line_num - 1]
        if expected_text and not mutations.text_matches(target, expected_text):
            return {"error": "Task changed; refresh and try again"}

        new_line, action = mutations.toggle(target, today_str)
        if new_line is None:
            return {"error": "No checkbox found on this line"}

        lines[line_num - 1] = new_line
        regenerated = self._regen_recurring(target) if action == "completed" else None
        if regenerated:
            lines.insert(line_num, regenerated)  # fresh occurrence just below
        await self._write_lines(abs_path, lines)
    if action == "completed":
        await self.emit(
            "task:completed",
            {"file": file_rel, "line": line_num, "text": mutations.task_text(target)},
        )
        if regenerated:
            await self.emit("task:recurred", {"file": file_rel, "line": line_num})
    return {"status": action, "file": file_rel, "line": line_num, "recurred": bool(regenerated)}


async def list_all(self) -> list[dict]:
    """Flat list shape consumed by boards. Stable id = ``{file}:{line}``."""
    open_tasks, done_tasks = await self._idx.get()
    rows: list[dict] = []
    for t in open_tasks + done_tasks[:200]:
        f = t.get("file", "") or ""
        ln = int(t.get("line", 0) or 0)
        rows.append(
            {
                "id": f"{f}:{ln}",
                "file": f,
                "line": ln,
                "text": t.get("text", ""),
                "done": bool(t.get("done")),
                "due": t.get("due", ""),
                "done_date": t.get("done_date", ""),
                "tier": t.get("tier", "fresh"),
                "focus_score": t.get("focus_score", 0),
                "overdue_days": t.get("overdue_days", 0),
                "actionability": t.get("actionability", "someday"),
                "priority": mutations.priority_level(t.get("text", "")),
                "project": queries.project_from_path(f),
            }
        )
    return rows


async def set_field(self, id: str, field: str, value, *, text: str = "") -> dict:
    """Cross-app setter — same contract as ``projects.set_field``.

    ``text`` is an optional staleness guard (only consulted for
    ``field == "done"``): when provided, the mutation is refused unless
    it still matches the line's indexed task text. Omit it to preserve
    the historical no-guard behaviour existing callers (e.g. boards)
    rely on.
    """
    if field not in self.SETTABLE_FIELDS:
        return {
            "error": f"field '{field}' not settable",
            "settable": sorted(self.SETTABLE_FIELDS),
        }

    file_rel, _, line_str = (id or "").rpartition(":")
    try:
        line_num = int(line_str)
    except ValueError:
        return {"error": f"bad task id '{id}' — expected '<file>:<line>'"}
    if not file_rel or line_num < 1:
        return {"error": f"bad task id '{id}'"}

    abs_path = self._abs_path(file_rel)
    if not abs_path:
        return {"error": "No notes path configured"}
    today_str = date.today().isoformat()
    emit_completed = False
    regenerated = None
    async with self._file_lock(file_rel):
        lines = await self._read_lines(abs_path)
        if line_num > len(lines):
            return {"error": f"Line {line_num} out of range"}

        target = lines[line_num - 1]
        original_target = target

        if field == "done":
            expected_text = (text or "").strip()
            if expected_text and not mutations.text_matches(target, expected_text):
                return {"error": "Task changed; refresh and try again"}
            want_done = (
                bool(value)
                if not isinstance(value, str)
                else value.lower() in ("true", "1", "yes", "x", "done")
            )
            if want_done and mutations.is_open(target):
                target = mutations.complete(target, today_str)
                emit_completed = True
                regenerated = self._regen_recurring(original_target)
            elif (not want_done) and mutations.is_done(target):
                target = mutations.reopen(target)
            else:
                return {"ok": True, "noop": True}

        elif field == "due":
            target = mutations.set_due(target, str(value or "").strip())

        elif field == "actionability":
            state = str(value or "").strip().lower()
            if state not in ("next", "someday", "waiting", ""):
                return {"error": f"actionability must be next/someday/waiting (got '{value}')"}
            rewritten = mutations.set_actionability(target, state)
            if rewritten is None:
                return {"error": "Line is not a task checkbox"}
            target = rewritten

        elif field == "priority":
            level = str(value or "").strip().lower()
            if level not in ("highest", "high", "medium", "low", "lowest", ""):
                return {"error": f"priority must be highest/high/medium/low/lowest (got '{value}')"}
            rewritten = mutations.set_priority(target, level)
            if rewritten is None:
                return {"error": "Line is not a task checkbox"}
            target = rewritten

        elif field == "text":
            new_text = str(value or "").strip()
            if not new_text:
                return {"error": "text must be non-empty"}
            rewritten = mutations.rewrite_text(target, new_text)
            if rewritten is None:
                return {"error": "Line is not a task checkbox"}
            target = rewritten

        lines[line_num - 1] = target
        if regenerated:
            lines.insert(line_num, regenerated)  # fresh occurrence just below
        await self._write_lines(abs_path, lines)
    if emit_completed:
        await self.emit(
            "task:completed",
            {"file": file_rel, "line": line_num, "text": mutations.task_text(original_target)},
        )
        if regenerated:
            await self.emit("task:recurred", {"file": file_rel, "line": line_num})
    await self.emit(
        "task:updated", {"file": file_rel, "line": line_num, "field": field, "value": value}
    )
    return {"ok": True, "id": id, "field": field, "value": value}


@web_route("POST", "/api/set-field")
async def api_set_field(self, request):
    data = await request.json()
    return await self.set_field(
        id=data.get("id", ""),
        field=data.get("field", ""),
        value=data.get("value"),
        text=str(data.get("text") or ""),
    )


@staticmethod
def _resolve_task_id(data: dict) -> str:
    """Accept either {id: '<file>:<line>'} or {file, line}; return '<file>:<line>'."""
    tid = (data.get("id") or "").strip()
    if tid:
        return tid
    file_rel = (data.get("file") or "").strip()
    line = data.get("line")
    if file_rel and line:
        try:
            return f"{file_rel}:{int(line)}"
        except (TypeError, ValueError):
            return ""
    return ""


@web_route("POST", "/api/set-due")
async def api_set_due(self, request):
    """Set a task's due date (absolute). Accepts {id} or {file,line} + {due}.
    Common verb users reach for; thin alias over set_field(field='due')."""
    data = await request.json()
    tid = self._resolve_task_id(data)
    if not tid:
        return {"error": "provide 'id' as '<file>:<line>', or 'file' + 'line'"}
    return await self.set_field(id=tid, field="due", value=str(data.get("due", "")).strip())


@web_route("POST", "/api/reschedule")
async def api_reschedule(self, request):
    """Reschedule a task: {due} sets an absolute date, {days} snoozes by N days.
    Thin alias unifying the two verbs users guess for 'move this task'."""
    data = await request.json()
    tid = self._resolve_task_id(data)
    if not tid:
        return {"error": "provide 'id' as '<file>:<line>', or 'file' + 'line'"}
    due = str(data.get("due", "")).strip()
    if due:
        return await self.set_field(id=tid, field="due", value=due)
    days = int(data.get("days", 7))
    file_rel, _, line_str = tid.rpartition(":")
    line_num = int(line_str) if line_str.isdigit() else 0
    abs_path = self._abs_path(file_rel)
    if not abs_path:
        return {"error": "No notes path configured"}
    async with self._file_lock(file_rel):
        lines = await self._read_lines(abs_path)
        if line_num < 1 or line_num > len(lines):
            return {"error": f"Line {line_num} out of range"}
        lines[line_num - 1] = mutations.snooze(lines[line_num - 1], days)
        await self._write_lines(abs_path, lines)
        new_line = lines[line_num - 1]
    from emptyos.sdk import DUE_PATTERN

    m = DUE_PATTERN.search(new_line)
    new_due = m.group(1) if m else ""
    await self.emit(
        "task:updated",
        {"file": file_rel, "line": line_num, "field": "due", "value": new_due},
    )
    return {"ok": True, "id": tid, "new_due": new_due}
