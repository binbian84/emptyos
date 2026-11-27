"""Single-row Task writes guard the checkbox the caller last saw."""

from __future__ import annotations

import asyncio
import contextlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from helpers import load_app_module

TaskApp = load_app_module("task", "app").TaskApp

NOTE = "# Inbox\n\n- [ ] Buy milk\n- [ ] Call the bank\n- [x] Already done ✅ 2026-01-01\nplain line\n"


class Request:
    def __init__(self, body):
        self._body = json.dumps(body).encode("utf-8")

    async def body(self):
        return self._body


def app(tmp_path: Path, text: str = NOTE):
    (tmp_path / "inbox.md").write_text(text, encoding="utf-8")
    task = TaskApp.__new__(TaskApp)
    task.emitted = []
    task._notes_dir = lambda: tmp_path

    async def read(path):
        return Path(path).read_text(encoding="utf-8")

    async def write(path, content):
        Path(path).write_text(content, encoding="utf-8")

    async def emit(name, payload=None):
        task.emitted.append((name, payload))

    @contextlib.asynccontextmanager
    async def file_lock(_rel):
        yield

    task.read, task.write, task.emit, task._file_lock = read, write, emit, file_lock
    task._regen_recurring = lambda line: None
    task._idx = SimpleNamespace(invalidate=lambda: None)  # a write drops the task index
    return task


def complete(task, **body):
    return asyncio.run(task.api_complete(Request(body)))


def lines(tmp_path):
    return (tmp_path / "inbox.md").read_text(encoding="utf-8").split("\n")


@pytest.mark.parametrize(("line", "expected"), [
    (4, "Buy milk"), (5, "Already done [ ]"), (6, "Buy milk"), (70, "Buy milk"),
])
def test_snooze_refuses_a_replaced_or_missing_task(tmp_path, line, expected):
    task = app(tmp_path, NOTE.replace("Already done", "Already done [ ]"))
    before = lines(tmp_path)
    request = Request({"file": "inbox.md", "line": line, "text": expected, "days": 7})
    result = asyncio.run(task.api_snooze(request))
    assert result == {"error": "Task changed; refresh and try again"}
    assert lines(tmp_path) == before


@pytest.mark.parametrize("identity", [{}, {"text": "Buy milk"}, {"text": "Buy milk 📅 2026-03-01"}])
def test_snooze_writes_the_due_date_for_current_and_legacy_callers(tmp_path, identity):
    task = app(tmp_path, NOTE.replace("Buy milk", "Buy milk 🆔 test-id 📅 2026-03-01"))
    request = Request({"file": "inbox.md", "line": 3, "days": 7, **identity})
    result = asyncio.run(task.api_snooze(request))
    assert result["status"] == "snoozed"
    assert result["new_due"]
    assert lines(tmp_path)[2:4] == [f"- [ ] Buy milk 🆔 test-id 📅 {result['new_due']}", "- [ ] Call the bank"]


def test_it_ticks_the_named_task_and_no_other(tmp_path):
    task = app(tmp_path)
    answer = complete(task, file="inbox.md", line=3, text="Buy milk")
    assert answer["status"] == "completed" and answer["line"] == 3
    after = lines(tmp_path)
    assert after[2].startswith("- [x] Buy milk")
    assert after[3] == "- [ ] Call the bank", "the neighbouring task is untouched"
    assert [name for name, _ in task.emitted] == ["task:completed"]


def test_sent_twice_it_stays_done_and_says_so(tmp_path):
    """The reason this route exists beside /api/toggle, which would un-tick it."""
    task = app(tmp_path)
    complete(task, file="inbox.md", line=3, text="Buy milk")
    once = lines(tmp_path)
    again = complete(task, file="inbox.md", line=3, text="Buy milk")
    assert again["status"] == "already-done"
    assert lines(tmp_path) == once, "the file is not written a second time"
    assert len(task.emitted) == 1, "and nothing is announced twice"


def test_a_line_that_changed_since_the_phone_saw_it_is_refused(tmp_path):
    task = app(tmp_path)
    answer = complete(task, file="inbox.md", line=3, text="Call the bank")
    assert "changed" in answer["error"]
    assert lines(tmp_path)[2] == "- [ ] Buy milk" and task.emitted == []


def test_what_cannot_be_a_task_line_is_refused_in_band(tmp_path):
    task = app(tmp_path)
    assert "required" in complete(task, file="inbox.md", line=3)["error"]
    assert "out of range" in complete(task, file="inbox.md", line=99, text="Buy milk")["error"]
    assert "out of range" in complete(task, file="inbox.md", line=0, text="Buy milk")["error"]
    assert "out of range" in complete(task, file="inbox.md", line="x", text="Buy milk")["error"]
    assert "out of range" in complete(task, file="inbox.md", line=True, text="Buy milk")["error"]
    assert "out of range" in complete(task, file="inbox.md", line="²", text="Buy milk")["error"]
    assert lines(tmp_path) == NOTE.split("\n")


def test_only_a_note_inside_the_notes_folder_is_touched(tmp_path):
    notes = tmp_path / "notes"
    notes.mkdir()
    outside = tmp_path / "outside.md"
    outside.write_text("- [ ] Buy milk\n", encoding="utf-8")
    task = app(notes)
    for file in ("../outside.md", str(outside), "", "sub/../../outside.md"):
        answer = complete(task, file=file, line=1, text="Buy milk")
        assert "notes folder" in answer.get("error", ""), (file, answer)
    assert outside.read_text(encoding="utf-8") == "- [ ] Buy milk\n"
    assert complete(task, file="inbox.md", line=3, text="Buy milk")["status"] == "completed"


def test_a_body_that_is_not_an_object_is_refused_in_band(tmp_path):
    task = app(tmp_path)
    assert "JSON object" in asyncio.run(task.api_complete(Request(["inbox.md", 3])))["error"]


def test_a_line_number_sent_as_text_is_accepted(tmp_path):
    """A phone sends row fields as it holds them; a number may arrive as "3"."""
    task = app(tmp_path)
    assert complete(task, file="inbox.md", line="3", text="Buy milk")["status"] == "completed"


def test_a_line_with_no_checkbox_is_not_turned_into_one(tmp_path):
    task = app(tmp_path)
    answer = complete(task, file="inbox.md", line=6, text="plain line")
    assert "error" in answer
    assert lines(tmp_path)[5] == "plain line"


def test_a_recurring_task_gets_its_next_occurrence_once(tmp_path):
    task = app(tmp_path)
    task._regen_recurring = lambda line: "- [ ] Buy milk (next)"
    answer = complete(task, file="inbox.md", line=3, text="Buy milk")
    assert answer["recurred"] is True
    assert lines(tmp_path)[3] == "- [ ] Buy milk (next)"
    assert [name for name, _ in task.emitted] == ["task:completed", "task:recurred"]
    complete(task, file="inbox.md", line=3, text="Buy milk")
    assert lines(tmp_path).count("- [ ] Buy milk (next)") == 1, "a repeat does not add another occurrence"
