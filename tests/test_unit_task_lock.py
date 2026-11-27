"""Unit tests for the cross-app write-lock sharing in the task app (daemon-free).

`write_lock` keys are per-app-instance (BaseApp._write_locks is a cached_property),
so a task-app write and a projects-app write to the *same* project note only
mutually exclude if they acquire the **same** lock object. `TaskApp._file_lock`
borrows the projects app's own lock for files under the projects dir. These tests
pin that invariant — the fix for the read-modify-write race where toggling a
project task from the task UI could clobber a concurrent add_task_to_project /
reactor write (CLAUDE.md § Development Gotchas).
"""

import asyncio
import types

from apps.task.app import TaskApp


class _FakeProjects:
    """Stand-in projects app whose write_lock mirrors BaseApp semantics:
    one stable Lock object per key."""

    def __init__(self):
        self._locks: dict[str, asyncio.Lock] = {}

    def write_lock(self, key: str) -> asyncio.Lock:
        return self._locks.setdefault(key, asyncio.Lock())


def _task_with_projects(proj) -> TaskApp:
    t = TaskApp.__new__(TaskApp)  # bypass setup; _file_lock only needs kernel + write_lock
    instances = {"projects": proj} if proj is not None else {}
    t.kernel = types.SimpleNamespace(apps=types.SimpleNamespace(instances=instances))
    return t


def test_project_file_borrows_projects_lock():
    proj = _FakeProjects()
    t = _task_with_projects(proj)
    lock = t._file_lock("10_Projects/foo/foo.md")
    # Identity: the exact lock object projects itself keys as projects:foo.
    assert lock is proj.write_lock("projects:foo")


def test_inbox_project_file_borrows_projects_lock():
    proj = _FakeProjects()
    t = _task_with_projects(proj)
    assert t._file_lock("10_Projects/inbox/inbox.md") is proj.write_lock("projects:inbox")


def test_legacy_flat_project_file_keys_on_stem():
    # 10_Projects/foo.md (legacy flat, pre-upgrade) — projects keys its lock on
    # target.stem ("foo"), NOT "foo.md", so the borrowed key must match.
    proj = _FakeProjects()
    t = _task_with_projects(proj)
    assert t._file_lock("10_Projects/foo.md") is proj.write_lock("projects:foo")


def test_windows_separators_normalized():
    proj = _FakeProjects()
    t = _task_with_projects(proj)
    assert t._file_lock("10_Projects\\foo\\foo.md") is proj.write_lock("projects:foo")


def test_non_project_file_uses_own_lock():
    proj = _FakeProjects()
    t = _task_with_projects(proj)
    lock = t._file_lock("00_Inbox/scratch.md")
    # Not the projects lock; a stable task-owned lock instead.
    assert lock is not proj.write_lock("projects:scratch")
    assert lock is t._file_lock("00_Inbox/scratch.md")  # stable per file


def test_missing_projects_instance_falls_back_to_own_lock():
    t = _task_with_projects(None)
    # Project-shaped path but no projects app loaded (e.g. export bundle):
    # must still return a usable lock, just the task's own.
    lock = t._file_lock("10_Projects/foo/foo.md")
    assert isinstance(lock, asyncio.Lock)
    assert lock is t._file_lock("10_Projects/foo/foo.md")


def test_same_project_two_files_share_one_lock():
    proj = _FakeProjects()
    t = _task_with_projects(proj)
    # The main note and any task line in the same project serialise together.
    a = t._file_lock("10_Projects/foo/foo.md")
    b = t._file_lock("10_Projects/foo/docs/spec.md")
    assert a is b is proj.write_lock("projects:foo")


# ── attach-room takes the same lock ──────────────────────────────────────
# It used to read and rewrite the note with no lock, so a snooze or a
# completion landing between its read and its write was overwritten.


class _Req:
    def __init__(self, body):
        self._body = body

    async def json(self):
        return self._body


def _task_on_a_note(text: str):
    t = _task_with_projects(None)
    store = {"lines": text.split("\n")}

    async def _read_lines(abs_path):
        await asyncio.sleep(0)      # a real read goes through the capability chain and can yield
        return list(store["lines"])

    async def _write_lines(abs_path, lines):
        store["lines"] = list(lines)

    t._abs_path = lambda rel: rel
    t._read_lines = _read_lines
    t._write_lines = _write_lines
    return t, store


def test_attach_room_waits_for_the_files_lock():
    async def scenario():
        t, store = _task_on_a_note("- [ ] buy milk")
        lock = t._file_lock("00_Inbox/a.md")
        await lock.acquire()
        attach = asyncio.ensure_future(
            t.api_attach_room(_Req({"file": "00_Inbox/a.md", "line": 1, "room_id": "r1"})))
        for _ in range(5):
            await asyncio.sleep(0)
        waited = store["lines"] == ["- [ ] buy milk"] and not attach.done()
        # the other writer finishes its change while it holds the lock
        store["lines"] = ["- [x] buy milk"]
        lock.release()
        out = await attach
        return waited, out, store["lines"]

    waited, out, lines = asyncio.run(scenario())
    assert waited, "attach-room wrote while another writer held the file's lock"
    assert out["status"] == "attached"
    # it read after the other writer finished, so the completion survives
    assert lines[0].startswith("- [x] buy milk") and lines[0].endswith("r1")


def test_attach_room_out_of_range_releases_the_lock():
    async def scenario():
        t, _ = _task_on_a_note("- [ ] buy milk")
        out = await t.api_attach_room(_Req({"file": "00_Inbox/a.md", "line": 9, "room_id": "r1"}))
        return out, t._file_lock("00_Inbox/a.md").locked()

    out, still_locked = asyncio.run(scenario())
    assert "out of range" in out["error"] and not still_locked


def test_attach_room_on_a_project_note_waits_for_the_projects_apps_lock():
    """The lock has to be the one `_file_lock` picks: for a project note that
    is the projects app's own, or a project write still races this one."""
    async def scenario():
        proj = _FakeProjects()
        t, store = _task_on_a_note("- [ ] buy milk")
        t.kernel = types.SimpleNamespace(apps=types.SimpleNamespace(instances={"projects": proj}))
        lock = proj.write_lock("projects:foo")
        await lock.acquire()
        attach = asyncio.ensure_future(
            t.api_attach_room(_Req({"file": "10_Projects/foo/foo.md", "line": 1, "room_id": "r1"})))
        for _ in range(5):
            await asyncio.sleep(0)
        waited = not attach.done() and store["lines"] == ["- [ ] buy milk"]
        lock.release()
        await attach
        return waited

    assert asyncio.run(scenario()), "attach-room did not wait for the projects app's lock"


def test_attach_room_still_holds_the_lock_while_it_writes():
    async def scenario():
        t, store = _task_on_a_note("- [ ] buy milk")
        seen = {}

        async def _write_lines(abs_path, lines):
            seen["locked"] = t._file_lock("00_Inbox/a.md").locked()
            store["lines"] = list(lines)

        t._write_lines = _write_lines
        await t.api_attach_room(_Req({"file": "00_Inbox/a.md", "line": 1, "room_id": "r1"}))
        return seen["locked"]

    assert asyncio.run(scenario()) is True
