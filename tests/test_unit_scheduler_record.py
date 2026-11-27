"""@scheduled(record=False) — a frequent tick's successes are not stored as events.

Every successful run of every @scheduled job wrote one ``scheduler:job:executed``
row to data/events.db. In the 30 days to 2026-11-22 that was 82,582 of the
157,583 stored events, 88% of them from two once-a-minute ticks that mostly
return at once (hands-free's ritual tick, agent_fleet's TTL sweep). No handler
or history query keys on this event type. Generic counters do see it, so
app-analytics' per-source usage and the realtime feed show fewer scheduler
events once these jobs opt out. A job can now opt out of the success record;
its failures are always recorded.

agent_fleet is not public, so its opt-out is pinned in
test_unit_agent_fleet_tick_record.py: a path literal to it here would make the
release filter drop this whole file from the public snapshot.
"""

from __future__ import annotations

import ast
import asyncio
from pathlib import Path

import pytest

pytest.importorskip("apscheduler")

from emptyos.runtime.scheduler import Scheduler  # noqa: E402
from emptyos.sdk.decorators import scheduled  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


class _Config:
    def get(self, key, default=None):
        return {"scheduler.enabled": True}.get(key, default)


class _Events:
    def __init__(self):
        self.emitted: list[tuple[str, dict]] = []

    async def emit(self, event_type, data, source=""):
        self.emitted.append((event_type, data))


class _Kernel:
    def __init__(self):
        self.config = _Config()
        self.events = _Events()


class _App:
    """A BaseApp stand-in whose jobs carry the real decorator's metadata."""

    def __init__(self, fail: bool = False):
        self._fail = fail

    def _get_decorated(self, attr):
        out = []
        for name in ("quiet_tick", "loud_job"):
            fn = getattr(self, name)
            meta = getattr(fn, attr, None)
            if meta:
                out.append((meta, fn))
        return out

    @scheduled("* * * * *", id="quiet-tick", record=False)
    async def quiet_tick(self):
        if self._fail:
            raise RuntimeError("tick broke")

    @scheduled("0 22 * * *", id="loud-job")
    async def loud_job(self):
        if self._fail:
            raise RuntimeError("job broke")


def _run_each_job(fail: bool) -> list[tuple[str, dict]]:
    async def run():
        kernel = _Kernel()
        sched = Scheduler(kernel)
        await sched.start()
        try:
            sched.register_app_jobs("demo", _App(fail=fail))
            ids = sorted(j["id"] for j in sched.jobs)
            assert ids == ["demo:loud-job", "demo:quiet-tick"], ids
            for jid in ids:
                await sched._scheduler.get_job(jid).func()
            return kernel.events.emitted
        finally:
            await sched.stop()

    return asyncio.run(run())


def test_decorator_records_by_default_and_stores_the_opt_out():
    assert _App.loud_job._eos_scheduled["record"] is True
    assert _App.quiet_tick._eos_scheduled["record"] is False


def test_a_default_job_still_records_its_success():
    emitted = _run_each_job(fail=False)
    assert ("scheduler:job:executed", {"job_id": "demo:loud-job", "app": "demo"}) in emitted


def test_a_record_false_job_writes_nothing_when_it_succeeds():
    emitted = _run_each_job(fail=False)
    assert [e for e in emitted if e[1].get("job_id") == "demo:quiet-tick"] == []


def test_a_record_false_job_still_records_a_failure():
    emitted = _run_each_job(fail=True)
    failed = [e for e in emitted if e[0] == "scheduler:job:failed"]
    assert {e[1]["job_id"] for e in failed} == {"demo:quiet-tick", "demo:loud-job"}
    assert not [e for e in emitted if e[0] == "scheduler:job:executed"]


def scheduled_kwargs(path: Path, job_id: str) -> dict:
    """The keyword arguments of the @scheduled(...) call that declares job_id."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for dec in node.decorator_list:
            if isinstance(dec, ast.Call) and getattr(dec.func, "id", None) == "scheduled":
                kw = {k.arg: ast.literal_eval(k.value) for k in dec.keywords}
                if kw.get("id") == job_id:
                    found.append(kw)
    assert len(found) == 1, f"{job_id} declared {len(found)} times in {path}"
    return found[0]


def test_the_hands_free_minute_tick_opts_out():
    path = ROOT / "apps/public/standard/hands-free/app.py"
    assert scheduled_kwargs(path, "hands-free-ritual-tick").get("record") is False
