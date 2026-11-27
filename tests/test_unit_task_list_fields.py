"""The task list reports what the index computed, not the dataclass defaults.

`list_tasks` rebuilds each row field by field. Two fields were left out, so
every listed task read `actionability: someday` and `mtime: 0`, which is what
the Android task list then showed for every task.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from helpers import load_app_module

TaskApp = load_app_module("task", "app").TaskApp


def _app(open_tasks):
    app = TaskApp.__new__(TaskApp)

    async def get():
        return open_tasks, []

    app._idx = SimpleNamespace(get=get)
    return app


def test_listed_task_carries_its_indexed_actionability_and_mtime():
    row = {"text": "Call the supplier", "done": False, "file": "a.md", "line": 3,
           "actionability": "waiting", "mtime": 1234.5}
    listed = asyncio.run(_app([row]).list_tasks())
    assert [t.to_dict()["actionability"] for t in listed] == ["waiting"]
    assert listed[0].to_dict()["mtime"] == 1234.5


def test_listed_task_carries_its_id_and_id_conflict():
    row = {"text": "Copied task", "done": False, "file": "a.md", "line": 5,
           "task_id": "t-0123456789abcdef0123456789abcdef", "id_conflict": "duplicate"}
    d = asyncio.run(_app([row]).list_tasks())[0].to_dict()
    assert (d["task_id"], d["id_conflict"]) == ("t-0123456789abcdef0123456789abcdef", "duplicate")


def test_task_the_index_did_not_classify_still_lists():
    row = {"text": "Unclassified", "done": False, "file": "a.md", "line": 1}
    listed = asyncio.run(_app([row]).list_tasks())
    assert listed[0].to_dict()["actionability"] == "someday"
