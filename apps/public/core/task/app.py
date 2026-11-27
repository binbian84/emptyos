"""Task Manager — find, add, complete, snooze tasks across notes.

Decomposed into:
- ``indexer.py``  — vault scan + delegated fetch + cache
- ``mutations.py`` — pure markdown checkbox line transforms
- ``queries.py``  — pure aggregations over task dicts
- this file      — BaseApp orchestrator: lifecycle, web routes, CLI, voice intents, hub panels
"""

from __future__ import annotations

import json
import logging
from collections import deque
from datetime import date, datetime, timedelta
from pathlib import Path

from emptyos.sdk import BaseApp, cli_command, on_event, scheduled
from emptyos.sdk.utils import clamp_days

from . import archive as _archive
from . import editing as _editing
from . import mutations, queries
from . import triage as _triage
from . import views as _views
from . import voice as _voice
from .indexer import Task, TaskIndexer

log = logging.getLogger("emptyos.task")


class TaskApp(BaseApp):

    SETTABLE_FIELDS = frozenset({"done", "due", "text", "actionability", "priority"})

    def _recurrence_enabled(self) -> bool:
        """Live ⚙-toggle first, then emptyos.toml; default OFF (ships dark)."""
        v = self.setting("task.feature.recurrence.enabled", None)
        if v is not None:
            return bool(v)
        return bool(self.app_config("feature.recurrence.enabled", False))

    def _nl_quickadd_enabled(self) -> bool:
        """Live ⚙-toggle first, then emptyos.toml; default OFF (ships dark)."""
        v = self.setting("task.feature.nl-quickadd.enabled", None)
        if v is not None:
            return bool(v)
        return bool(self.app_config("feature.nl-quickadd.enabled", False))

    def _reminder_push_enabled(self) -> bool:
        """Daily due-task summary toggle (dark default)."""
        live = self.setting("task.feature.task-reminders-push.enabled", None)
        if live is not None:
            return bool(live)
        return bool(self.app_config("feature.task-reminders-push.enabled", False))

    def _regen_recurring(self, original_line: str) -> str | None:
        """Fresh open line for a recurring task's next occurrence, or None.

        Gated by the recurrence feature flag — returns None (no regeneration,
        byte-identical completion behaviour) when the flag is off. ``original``
        is the line as it was *before* completion.
        """
        if not self._recurrence_enabled():
            return None
        return mutations.regenerate_recurring(original_line, date.today())

    async def setup(self):
        await super().setup()
        self._idx = TaskIndexer(self)
        # Recent-adds ring — voice "list_recent" surfaces these so newly added
        # tasks without a due date are visible (the prioritised today-list
        # buries them behind overdue ones).
        self._recent_adds: deque[dict] = deque(maxlen=20)
        try:
            persisted = (self.data_dir / "recent_adds.json").read_text(encoding="utf-8")
            for item in json.loads(persisted):
                if isinstance(item, dict) and item.get("text"):
                    self._recent_adds.append(item)
        except FileNotFoundError:
            pass
        except Exception:
            pass

    def _persist_recent_adds(self):
        try:
            (self.data_dir / "recent_adds.json").write_text(
                json.dumps(list(self._recent_adds)), encoding="utf-8"
            )
        except Exception:
            pass

    def _notes_dir(self) -> Path | None:
        return self.kernel.config.notes_path

    def _abs_path(self, rel: str) -> str | None:
        notes = self._notes_dir()
        return str(notes / rel) if notes else None

    async def _read_lines(self, abs_path: str) -> list[str]:
        content = await self.read(abs_path)
        return content.split("\n")

    async def _write_lines(self, abs_path: str, lines: list[str]):
        await self.write(abs_path, "\n".join(lines))
        self._idx.invalidate()

    def _file_lock(self, file_rel: str):
        """Lock for serialising a read-modify-write of ``file_rel``.

        ``write_lock`` keys are per-app-instance (``BaseApp._write_locks`` is a
        cached_property), so a task-app write and a projects-app write to the
        *same* project note only mutually exclude if they acquire the **same**
        lock object. For files under the projects dir we therefore borrow the
        projects app's own lock, keyed exactly as projects keys it
        (``projects:{id}``); otherwise we use our own per-file lock. Without
        this, toggling a project task here races ``add_task_to_project`` /
        reactor writes and one clobbers the other (CLAUDE.md § Development
        Gotchas — vault read-modify-write races)."""
        norm = (file_rel or "").replace("\\", "/")
        parts = norm.split("/")
        if len(parts) >= 2 and parts[0].lower() in ("10_projects", "projects"):
            # Directory project (10_Projects/<id>/...) → id is the dir name;
            # legacy flat project (10_Projects/<id>.md) → id is the stem, which
            # is how projects keys its lock (_find_project_file → target.stem).
            seg = parts[1]
            pid = seg[:-3] if (len(parts) == 2 and seg.endswith(".md")) else seg
            apps = getattr(getattr(self, "kernel", None), "apps", None)
            proj = apps.instances.get("projects") if apps is not None else None
            if proj is not None:
                return proj.write_lock(f"projects:{pid}")
        return self.write_lock(f"task:{norm}")

    @on_event("vault:changed")
    async def _on_vault_changed(self, event):
        """Hand-edited checkboxes must surface before the 5-min cache TTL."""
        path = event.data.get("path") or ""
        if path.endswith(".md"):
            self._idx.invalidate()

    async def companion_context(self) -> str | None:
        """Focus-mode live context — open tasks the user is looking at."""
        try:
            open_tasks, _ = await self._idx.get()
        except Exception:
            return None
        if not open_tasks:
            return "No open tasks right now."
        lines = [f"{len(open_tasks)} open task(s). Most recent:"]
        for t in open_tasks[:5]:
            txt = (t.get("text") or "").strip()
            if txt:
                lines.append(f"- {txt}")
        return "\n".join(lines)

    async def panel_pulse_stats(self) -> list[dict]:
        open_tasks, done_tasks = await self._idx.get()
        return queries.pulse_stats(open_tasks, done_tasks, date.today())

    async def panel_todays_tasks(self) -> list[dict] | None:
        open_tasks, _ = await self._idx.get()
        return queries.todays_tasks_rows(open_tasks, date.today(), limit=5)

    async def slot_needs_attention(self) -> list[dict]:
        open_tasks, _ = await self._idx.get()
        return queries.needs_attention_slot(open_tasks)

    async def slot_today(self) -> list[dict]:
        open_tasks, _ = await self._idx.get()
        return queries.due_today_slot(open_tasks, date.today())

    async def list_tasks(self, overdue_only: bool = False, done: bool = False) -> list[Task]:
        open_tasks, done_tasks = await self._idx.get()
        source = done_tasks if done else open_tasks
        out: list[Task] = []
        for t in source:
            if overdue_only and t.get("overdue_days", 0) <= 0:
                continue
            out.append(
                Task(
                    text=t["text"],
                    done=t["done"],
                    file=t["file"],
                    line=t["line"],
                    due=t.get("due", ""),
                    done_date=t.get("done_date", ""),
                    overdue_days=t.get("overdue_days", 0),
                    tier=t.get("tier", "fresh"),
                    focus_score=t.get("focus_score", 0),
                    # Without these two the dataclass defaults went out instead, so
                    # every listed task read "someday" whatever the index said.
                    mtime=t.get("mtime", 0.0),
                    actionability=t.get("actionability", "someday"),
                    task_id=t.get("task_id", ""),
                    id_conflict=t.get("id_conflict", ""),
                )
            )
        return out

    async def timeline_items(self, days: int = 1) -> list[dict]:
        """Life-suite timeline contribution ([[contributes.life.timeline]]).

        Flagged in gap analysis (life-three-contributors): `task` owns
        day-shaped events (things due, things completed) but declared
        nothing. One item per task completed in the window, plus one per
        currently-overdue open task whose due date falls in the window —
        most recent first. Item shape (suite contract,
        docs/suites/life-cohesion.md): {ts, title, kind, href}.
        """
        n = clamp_days(days)
        cutoff = (date.today() - timedelta(days=n - 1)).isoformat()
        open_tasks, done_tasks = await self._idx.get()
        items: list[dict] = []
        for t in done_tasks:
            done_date = (t.get("done_date") or "")[:10]
            if not done_date or done_date < cutoff:
                continue
            items.append({
                "ts": f"{done_date}T00:00:00",
                "title": f"✓ {t['text']}".strip(),
                "kind": "task-done",
                "href": "/task/",
            })
        for t in open_tasks:
            due_date = (t.get("due") or "")[:10]
            if not due_date or due_date < cutoff or t.get("overdue_days", 0) <= 0:
                continue
            items.append({
                "ts": f"{due_date}T00:00:00",
                "title": f"{t['text']} (overdue)".strip(),
                "kind": "task-overdue",
                "href": "/task/",
            })
        return items

    @scheduled("5 8 * * *", id="task-reminders-push")
    async def scheduled_task_reminders_push(self):
        """Push one bounded daily summary for due and overdue open tasks."""
        if not self._reminder_push_enabled():
            return {"enabled": False, "count": 0}
        open_tasks, _ = await self._idx.get()
        today = date.today().isoformat()
        due = []
        for task in open_tasks:
            due_day = (task.get("due") or "")[:10]
            try:
                parsed_due = date.fromisoformat(due_day)
            except ValueError:
                continue
            if parsed_due <= date.today():
                due.append(task)
        due.sort(key=lambda t: ((t.get("due") or "")[:10], -t.get("focus_score", 0)))
        if not due:
            return {"enabled": True, "count": 0}
        overdue = sum(1 for task in due if (task.get("due") or "")[:10] < today)
        top = "; ".join((task.get("text") or "").strip()[:80] for task in due[:3])
        label = f"{len(due)} task{'s' if len(due) != 1 else ''} due"
        if overdue:
            label += f" ({overdue} overdue)"
        await self.proactive_notify_or_raw(
            kind="task-reminder",
            text=f"{label}: {top}",
            dedup_key=f"task-reminders:{today}",
            priority="high" if overdue else "info",
            source="task",
        )
        return {"enabled": True, "count": len(due), "overdue": overdue}

    async def add(
        self,
        text: str,
        file: str = "",
        due: str = "",
        project: str = "",
        done: bool = False,
    ) -> Task:
        """Add a task. Routes to a project when no explicit file is given."""
        if project or not file:
            task, _placed = await self._add_to_project(
                text, project=project or "inbox", due=due, done=done,
            )
            return task

        if due:
            text = f"{text} 📅 {due}"
        line = f"- [x] {text} ✅ {date.today().isoformat()}\n" if done else f"- [ ] {text}\n"
        # Serialize read→append→write on this (possibly shared) file so two
        # concurrent explicit-file adds can't both read the pre-write content
        # and drop the earlier line. emit stays OUTSIDE the lock.
        async with self._file_lock(file):
            existing = await self.read(file)
            body = existing.rstrip("\n")
            # 1-based line number of the task we're about to append, so the
            # emitted payload is addressable without waiting for a rescan.
            new_line_num = body.count("\n") + 2
            await self.write(file, body + "\n" + line)

        task = Task(text=text, done=done, file=file, line=new_line_num, due=due)
        self._record_recent_add(text=text, due=due, file=file)
        await self.emit("task:completed" if done else "task:added", task.to_dict())
        self._idx.invalidate()
        return task

    async def _add_to_project(
        self, text: str, *, project: str, due: str = "", done: bool = False,
    ) -> tuple[Task, dict]:
        """Add through the projects app; return the task plus what projects
        reported placing (its exact ``line``), which is what an undo needs."""
        result = await self.call_app(
            "projects",
            "add_task_to_project",
            project_id=project,
            text=text,
            due=due,
            done=done,
        )
        if result.get("error"):
            raise RuntimeError(result["error"])
        display_text = f"{text} 📅 {due}" if due else text
        # The file projects actually wrote. The flat guess is a fallback for a
        # projects app that predates `path` (the key is absent); the standard
        # layout is <id>/<id>.md, so the guess names a file that may not exist.
        projects_dir = self.vault_config("projects_dir", "10_Projects")
        file = result.get("path")
        if file is None:
            file = f"{projects_dir}/{project}.md"
        elif not file:
            # projects found the file but could not express it vault-relative
            # (it resolves outside the vault) — say so rather than guess quietly.
            log.warning("task: projects wrote %r outside the vault; recording the flat guess", project)
            file = f"{projects_dir}/{project}.md"
        task = Task(
            text=display_text,
            done=done,
            file=file,
            line=0,
            due=due,
        )
        self._record_recent_add(text=display_text, due=due, file=task.file)
        await self.emit("task:completed" if done else "task:added", task.to_dict())
        self._idx.invalidate()
        return task, result

    def _record_recent_add(self, *, text: str, due: str, file: str):
        self._recent_adds.append(
            {
                "text": text,
                "due": due or "",
                "file": file,
                "ts": datetime.now().isoformat(timespec="seconds"),
            }
        )
        self._persist_recent_adds()

    async def complete(self, query: str) -> Task | None:
        return await self._fuzzy_mutate(query, want_done=False, op="complete")

    async def reopen(self, query: str) -> Task | None:
        return await self._fuzzy_mutate(query, want_done=True, op="reopen")

    async def snooze(self, query: str, days: int = 7) -> Task | None:
        return await self._fuzzy_mutate(query, want_done=False, op="snooze", days=days)

    async def note(self, query: str, note: str) -> Task | None:
        """Fuzzy-match a task (open OR done) by text and attach a note.

        Mirrors the UI's line-based ``/api/complete-with-note`` semantics,
        but resolved by fuzzy text match instead of an exact (file, line) —
        the shape an agent/voice/mcp caller actually has in hand. An open
        task is completed and the note attached; an already-done task just
        gets the note appended.
        """
        note_lines = mutations.completion_note_lines(note)
        if not note_lines:
            return None
        candidates = await self.list_tasks() + await self.list_tasks(done=True)
        ql = query.lower()
        match = next((t for t in candidates if ql in t.text.lower()), None)
        if not match:
            return None

        abs_path = self._abs_path(match.file)
        if not abs_path:
            return None
        today_str = date.today().isoformat()
        status = "completed"

        async with self._file_lock(match.file):
            lines = await self._read_lines(abs_path)
            idx = next((i for i, ln in enumerate(lines) if mutations.matches(ln, match.text)), None)
            if idx is None:
                return None
            if mutations.is_open(lines[idx]):
                lines[idx] = mutations.complete(lines[idx], today_str)
            else:
                status = "noted"
            lines[idx + 1 : idx + 1] = note_lines
            await self._write_lines(abs_path, lines)

        match.done = True
        await self.emit("task:completed" if status == "completed" else "task:updated", match.to_dict())
        return match

    async def _fuzzy_mutate(self, query: str, want_done: bool, op: str, **kw) -> Task | None:
        """Find a task by fuzzy text match and apply a line transform."""
        tasks = await self.list_tasks(done=want_done)
        ql = query.lower()
        match = next((t for t in tasks if ql in t.text.lower()), None)
        if not match:
            return None

        abs_path = self._abs_path(match.file)
        if not abs_path:
            return None
        today_str = date.today().isoformat()
        new_due = ""
        regenerated = None

        async with self._file_lock(match.file):
            lines = await self._read_lines(abs_path)
            for i, ln in enumerate(lines):
                if not mutations.matches(ln, match.text, want_done=want_done):
                    continue
                if op == "complete":
                    lines[i] = mutations.complete(ln, today_str)
                    regenerated = self._regen_recurring(ln)
                    if regenerated:
                        lines.insert(i + 1, regenerated)
                elif op == "reopen":
                    lines[i] = mutations.reopen(ln)
                elif op == "snooze":
                    new_line = mutations.snooze(ln, kw["days"])
                    lines[i] = new_line
                    # Recover the new due-date for the emit payload.
                    from emptyos.sdk import DUE_PATTERN

                    m = DUE_PATTERN.search(new_line)
                    new_due = m.group(1) if m else ""
                break

            await self._write_lines(abs_path, lines)
        if op == "complete":
            match.done = True
            await self.emit("task:completed", match.to_dict())
            if regenerated:
                await self.emit("task:recurred", match.to_dict())
        elif op == "reopen":
            match.done = False
            await self.emit("task:reopened", match.to_dict())
        elif op == "snooze":
            await self.emit(
                "task:snoozed", {**match.to_dict(), "new_due": new_due, "days": kw["days"]}
            )
        return match

    @cli_command("task", help="Manage tasks")
    async def cmd_task(self, action: str = "list", text: str = "", due: str = "", file: str = ""):
        if action == "add" and text:
            t = await self.add(text, file, due)
            self.print_rich(f"[green]Added:[/green] {t.text}")
        elif action == "done" and text:
            t = await self.complete(text)
            if t:
                self.print_rich(f"[green]Done:[/green] {t.text}")
            else:
                self.print_rich(f"[red]No matching task:[/red] {text}")
        elif action == "list":
            tasks = await self.list_tasks()
            if not tasks:
                self.print_rich("[dim]No open tasks.[/dim]")
                return
            for t in tasks[:30]:
                due_str = f" [dim]📅 {t.due}[/dim]" if t.due else ""
                self.print_rich(f"  [ ] {t.text}{due_str}")
                self.print_rich(f"      [dim]{t.file}[/dim]")
        elif action == "overdue":
            tasks = await self.list_tasks(overdue_only=True)
            if not tasks:
                self.print_rich("[green]No overdue tasks.[/green]")
                return
            for t in tasks:
                self.print_rich(f"  [red][ ] {t.text} 📅 {t.due}[/red]")
        elif action == "suggest":
            tasks = await self.list_tasks()
            task_text = "\n".join(f"- {t.text} (due: {t.due or 'none'})" for t in tasks[:20])
            suggestion = await self.think(
                f"Tasks:\n{task_text}",
                system=_views.TASK_SUGGEST_SYSTEM,
                domain="text",
                temperature=0.4,
            )
            print(suggestion)
        else:
            self.print_rich(
                "[dim]Usage: eos task {add|done|list|overdue|suggest} [text] [--due DATE][/dim]"
            )

    async def assistant_context(self) -> str | None:
        try:
            open_tasks, _ = await self._idx.get()
            if not open_tasks:
                return None
            return "Top Open Tasks:\n" + "\n".join(f"- {t['text']}" for t in open_tasks[:5])
        except Exception:
            return None

    # ── Archive (extracted to archive.py) ──
    ARCHIVE_DIR       = _archive.ARCHIVE_DIR

    archive_tasks     = _archive.archive_tasks

    api_archive       = _archive.api_archive

    api_archive_batch = _archive.api_archive_batch

    # ── Triage (extracted to triage.py) ──
    TRIAGE_OLD_SOMEDAY_DAYS  = _triage.TRIAGE_OLD_SOMEDAY_DAYS

    triage_scan              = _triage.triage_scan

    api_triage_scan          = _triage.api_triage_scan

    api_triage_dedup         = _triage.api_triage_dedup

    _ai_triage_enabled       = _triage._ai_triage_enabled

    classify_someday_batch   = _triage.classify_someday_batch

    api_triage_ai_status     = _triage.api_triage_ai_status

    api_triage_classify      = _triage.api_triage_classify

    api_triage_promote_batch = _triage.api_triage_promote_batch

    # ── Voice (extracted to voice.py) ──
    voice_add_task    = _voice.voice_add_task

    voice_undo_add    = _voice.voice_undo_add

    _normalize_due    = _voice._normalize_due

    _recent_duplicate_add = _voice._recent_duplicate_add

    narrate_after_add = _voice.narrate_after_add

    voice_list_recent = _voice.voice_list_recent

    voice_list_today  = _voice.voice_list_today

    voice_list_due    = _voice.voice_list_due

    # ── Editing (extracted to editing.py) ──
    api_add                = _editing.api_add
    api_snooze_batch       = _editing.api_snooze_batch
    api_attach_room        = _editing.api_attach_room
    api_snooze             = _editing.api_snooze
    api_complete           = _editing.api_complete
    api_complete_with_note = _editing.api_complete_with_note
    api_toggle             = _editing.api_toggle
    list_all               = _editing.list_all
    set_field              = _editing.set_field
    api_set_field          = _editing.api_set_field
    _resolve_task_id       = _editing._resolve_task_id
    api_set_due            = _editing.api_set_due
    api_reschedule         = _editing.api_reschedule

    # ── Views (extracted to views.py) ──
    _apply_filter      = _views._apply_filter
    api_tasks          = _views.api_tasks
    api_list           = _views.api_list
    api_focus_view     = _views.api_focus_view
    api_today          = _views.api_today
    api_overdue        = _views.api_overdue
    api_tomorrow       = _views.api_tomorrow
    api_refresh        = _views.api_refresh
    api_someday_sample = _views.api_someday_sample
    api_suggest        = _views.api_suggest
    api_calendar       = _views.api_calendar
    api_agenda         = _views.api_agenda
    api_focus          = _views.api_focus
    api_read_feed      = _views.api_read_feed
    api_tags           = _views.api_tags
    api_recurring      = _views.api_recurring
    api_by_context     = _views.api_by_context
    api_stats          = _views.api_stats
