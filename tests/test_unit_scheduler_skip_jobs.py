"""scheduler.skip_jobs — a machine can opt out of individual @scheduled jobs.

Two machines sharing one synced vault both ran briefing:daily-digest at 22:00
and wrote the same note, leaving a sync-conflict copy each time. skip_jobs lets
one machine drop that job while keeping every other job it runs.
"""

from __future__ import annotations

import asyncio

import pytest

pytest.importorskip("apscheduler")

from emptyos.kernel.config import Config  # noqa: E402
from emptyos.runtime.scheduler import Scheduler  # noqa: E402

ALL_JOBS = {"briefing:daily-digest", "briefing:refresh", "reflect:daily-digest"}


class _DictConfig:
    def __init__(self, values: dict):
        self._values = values

    def get(self, key, default=None):
        return self._values.get(key, default)


class _Events:
    async def emit(self, *args, **kwargs):
        return None


class _Kernel:
    def __init__(self, config):
        self.config = config
        self.events = _Events()


class _App:
    """Stands in for a BaseApp with @scheduled methods."""

    def __init__(self, job_ids: list[str]):
        self._job_ids = job_ids

    def _get_decorated(self, attr):
        assert attr == "_eos_scheduled"
        return [({"cron": "0 22 * * *", "id": jid}, self.run) for jid in self._job_ids]

    async def run(self):
        return None


def _registered(config) -> set[str]:
    """Register two apps that share a job id; return the ids the scheduler kept."""

    async def run():
        sched = Scheduler(_Kernel(config))
        await sched.start()
        try:
            sched.register_app_jobs("briefing", _App(["daily-digest", "refresh"]))
            sched.register_app_jobs("reflect", _App(["daily-digest"]))
            return {j["id"] for j in sched.jobs}
        finally:
            await sched.stop()

    return asyncio.run(run())


def _with(skip) -> set[str]:
    return _registered(_DictConfig({"scheduler.enabled": True, "scheduler.skip_jobs": skip}))


def test_no_skip_list_registers_every_job():
    assert _registered(_DictConfig({"scheduler.enabled": True})) == ALL_JOBS


def test_listed_job_is_skipped_and_others_still_run():
    assert _with(["briefing:daily-digest"]) == ALL_JOBS - {"briefing:daily-digest"}


def test_same_job_id_in_another_app_is_not_skipped():
    # The app prefix is part of the key: skipping reflect's digest leaves briefing's.
    assert _with(["reflect:daily-digest"]) == ALL_JOBS - {"reflect:daily-digest"}


def test_bare_job_id_or_prefix_does_not_match():
    # Exact "<app>:<job>" only; a bare id or a prefix must not skip anything.
    assert _with(["daily-digest", "briefing:daily", "brief"]) == ALL_JOBS


def test_comma_separated_string_with_spaces():
    # The EOS_SCHEDULER_SKIP_JOBS env override always arrives as one string.
    assert _with(" briefing:daily-digest , ,reflect:daily-digest ") == {"briefing:refresh"}


@pytest.mark.parametrize("bad", [True, 1, {"briefing:daily-digest": 1}])
def test_wrong_type_is_ignored_and_every_job_still_registers(bad, capsys):
    assert _with(bad) == ALL_JOBS
    assert "Ignoring scheduler.skip_jobs" in capsys.readouterr().out


def test_read_through_real_config_from_toml(tmp_path):
    cfg = tmp_path / "emptyos.toml"
    cfg.write_text(
        '[scheduler]\nenabled = true\nskip_jobs = ["briefing:daily-digest"]\n', encoding="utf-8"
    )
    assert _registered(Config(str(cfg))) == ALL_JOBS - {"briefing:daily-digest"}
