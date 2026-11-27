"""A run missed while the machine slept: when it still fires, and what wakes it.

staff registers its agents straight on the APScheduler instance with no
misfire setting, so they got APScheduler's 1-second grace and were dropped on
every morning the Mac slept through 06:00-09:00 (2026-11-13). The kernel
scheduler now gives every job a 300 s default (what @scheduled jobs had), a job
that should catch up after a sleep passes its own grace (staff: 6 h), and a
tick re-checks due jobs because the scheduler's wait runs on a clock that stops
while macOS sleeps.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

pytest.importorskip("apscheduler")

from emptyos.runtime import scheduler as sched_mod  # noqa: E402
from emptyos.runtime.scheduler import Scheduler  # noqa: E402


class _Config:
    def get(self, key, default=None):
        return {"scheduler.enabled": True, "scheduler.timezone": "UTC"}.get(key, default)


class _Events:
    async def emit(self, *args, **kwargs):
        return None


class _Kernel:
    config = _Config()
    events = _Events()


class _App:
    def _get_decorated(self, attr):
        return [({"cron": "0 6 * * *", "id": "morning"}, self.run)]

    async def run(self):
        return None


def _run(coro_fn):
    async def wrapper():
        s = Scheduler(_Kernel())
        await s.start()
        try:
            return await coro_fn(s)
        finally:
            await s.stop()

    return asyncio.run(wrapper())


async def _wait_for(pred, tries=50):
    for _ in range(tries):
        if pred():
            return True
        await asyncio.sleep(0.02)
    return pred()


def _missed_date_job_runs(late: timedelta, **job_kwargs) -> bool:
    """Add a one-off job whose slot passed `late` ago, wake the scheduler, report if it ran."""

    async def body(s):
        ran = []
        past = datetime.now(timezone.utc) - late
        s._scheduler.add_job(lambda: ran.append(1), "date", run_date=past, id="j", **job_kwargs)
        s._scheduler.wakeup()
        await _wait_for(lambda: ran, tries=15)
        return bool(ran)

    return _run(body)


def test_default_grace_is_300_seconds():
    # The staff shape: add_job on the APScheduler instance, no misfire kwargs.
    async def body(s):
        return s._scheduler.add_job(lambda: None, "cron", hour=6, id="x").misfire_grace_time

    assert _run(body) == 300


def test_scheduled_app_job_gets_the_default_and_one_instance():
    async def body(s):
        s.register_app_jobs("growth", _App())
        job = s._scheduler.get_job("growth:morning")
        return job.misfire_grace_time, job.coalesce, job.max_instances

    assert _run(body) == (300, True, 1)


def test_run_four_minutes_late_fires():
    assert _missed_date_job_runs(timedelta(minutes=4)) is True


def test_run_ten_minutes_late_is_dropped():
    # The default must stay short: a run hours late would do the wrong day's work.
    assert _missed_date_job_runs(timedelta(minutes=10)) is False


def test_job_with_its_own_grace_catches_up_after_hours():
    # The staff path: a 6 h grace passed per job lets a 06:00 slot run at a 10:00 wake.
    assert _missed_date_job_runs(timedelta(hours=4), misfire_grace_time=6 * 3600) is True


def test_several_missed_runs_coalesce_into_one():
    async def body(s):
        ran = []
        start = datetime.now(timezone.utc) - timedelta(minutes=3, seconds=30)
        # next_run_time in the past = four 1-minute slots missed (an interval
        # trigger added with a past start_date would just skip to the future).
        s._scheduler.add_job(
            lambda: ran.append(1), "interval", minutes=1, next_run_time=start, id="i"
        )
        s._scheduler.wakeup()
        await _wait_for(lambda: ran)
        await asyncio.sleep(0.1)
        return len(ran)

    assert _run(body) == 1


def test_tick_runs_a_job_whose_timer_was_stretched(monkeypatch):
    # Simulate the sleep: the scheduler's own timer never fires (its wait was
    # measured on a clock that stopped). Only the tick can notice the job is due.
    monkeypatch.setattr(sched_mod, "RESYNC_S", 0.01)

    async def body(s):
        s._scheduler._start_timer = lambda wait: s._scheduler._stop_timer()
        ran = []
        due = datetime.now(timezone.utc) + timedelta(milliseconds=50)
        s._scheduler.add_job(lambda: ran.append(1), "date", run_date=due, id="due")
        await _wait_for(lambda: ran)
        return ran

    assert _run(body) == [1]


def test_without_the_tick_a_stretched_timer_never_runs_the_job(monkeypatch):
    # The control for the test above: same stall, tick period far away -> nothing runs.
    monkeypatch.setattr(sched_mod, "RESYNC_S", 3600)

    async def body(s):
        s._scheduler._start_timer = lambda wait: s._scheduler._stop_timer()
        ran = []
        due = datetime.now(timezone.utc) + timedelta(milliseconds=50)
        s._scheduler.add_job(lambda: ran.append(1), "date", run_date=due, id="due")
        await asyncio.sleep(0.3)
        return ran

    assert _run(body) == []


def test_second_start_keeps_one_scheduler_and_one_tick():
    async def body(s):
        first_sched, first_task = s._scheduler, s._resync_task
        await s.start()
        return s._scheduler is first_sched and s._resync_task is first_task

    assert _run(body) is True


def test_stop_cancels_the_tick():
    async def body(s):
        task = s._resync_task
        # Let the tick reach its sleep first: a task that never ran exits on
        # its own when it sees _running False, which would hide a missing cancel.
        await asyncio.sleep(0.01)
        await s.stop()
        await asyncio.sleep(0)
        return task.cancelled() or task.done(), s._resync_task

    done, ref = _run(body)
    assert done and ref is None
