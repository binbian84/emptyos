"""Scheduler — cron-based job execution for @scheduled app methods.

Uses APScheduler to run decorated methods on cron schedules.
Jobs are registered when apps are loaded and removed when apps stop.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from emptyos.kernel import Kernel

# How late a missed run may still fire (once: APScheduler coalesces by default).
# APScheduler's own default is 1 second, and staff, dogfood and
# BaseApp.add_cron_job add jobs straight to `_scheduler` without one, so a run
# missed by a moment's stall was dropped. 300 s is what @scheduled jobs already
# had; it is the default now for every caller. Kept short on purpose: many jobs
# read date.today() when they run (the 20:00 journal nudge, the 22:00 digest),
# so a run hours late does the wrong day's work. A job that should catch up
# after a sleep passes its own misfire_grace_time (staff: 6 h, 2026-11-13).
MISFIRE_GRACE_S = 300
JOB_DEFAULTS = {"misfire_grace_time": MISFIRE_GRACE_S}

# APScheduler waits for the next job with loop.call_later, i.e. on the
# monotonic clock, and on macOS that clock stops while the machine sleeps. A
# wait set at 22:00 for 06:00 then ends hours after wall-clock 06:00. Waking
# the scheduler on this period bounds the delay after a wake to one period.
RESYNC_S = 60


class Scheduler:
    """Manages scheduled jobs for apps."""

    def __init__(self, kernel: Kernel):
        self.kernel = kernel
        self._scheduler = None
        self._running = False
        self._skip: set[str] = set()
        self._resync_task: asyncio.Task | None = None

    async def start(self):
        """Start the scheduler."""
        if self._running or not self.kernel.config.get("scheduler.enabled", True):
            return

        try:
            from apscheduler.schedulers.asyncio import AsyncIOScheduler
        except ImportError:
            print("[Scheduler] APScheduler not installed, skipping")
            return

        self._skip = self._read_skip_jobs()
        tz = self.kernel.config.get("scheduler.timezone", "UTC")
        self._scheduler = AsyncIOScheduler(timezone=tz, job_defaults=dict(JOB_DEFAULTS))
        self._scheduler.start()
        self._running = True
        self._resync_task = asyncio.ensure_future(self._resync_loop())
        print(f"[Scheduler] Started (timezone: {tz})")

    async def _resync_loop(self):
        """Re-check due jobs every RESYNC_S, so a sleep-stretched wait can't delay them."""
        while self._running:
            await asyncio.sleep(RESYNC_S)
            if self._scheduler and self._running:
                try:
                    self._scheduler.wakeup()
                except Exception as e:  # never let the tick die
                    print(f"[Scheduler] resync failed: {e}")

    async def stop(self):
        """Stop the scheduler and all jobs."""
        if self._resync_task:
            self._resync_task.cancel()
            self._resync_task = None
        if self._scheduler and self._running:
            self._scheduler.shutdown(wait=False)
            self._running = False

    def register_app_jobs(self, app_id: str, instance):
        """Scan an app instance for @scheduled methods and register them."""
        if not self._scheduler or not self._running:
            return

        from apscheduler.triggers.cron import CronTrigger

        methods = (
            instance._get_decorated("_eos_scheduled") if hasattr(instance, "_get_decorated") else []
        )
        skip = self._skip

        for meta, method in methods:
            cron_expr = meta["cron"]
            job_id = f"{app_id}:{meta['id']}"
            if job_id in skip:
                # Machines sharing one synced vault: run a vault-writing job on
                # one of them only, or both write the same note and conflict.
                print(f"[Scheduler] Skipped job {job_id} (scheduler.skip_jobs)")
                continue

            try:
                trigger = CronTrigger.from_crontab(cron_expr)
            except ValueError as e:
                print(f"[Scheduler] Invalid cron '{cron_expr}' for {job_id}: {e}")
                continue

            async def job_wrapper(m=method, jid=job_id, aid=app_id, rec=meta.get("record", True)):
                try:
                    result = m()
                    if asyncio.iscoroutine(result):
                        await result
                    # @scheduled(record=False): a frequent tick's successes are
                    # not written to the event store. Failures still are.
                    if rec:
                        await self.kernel.events.emit(
                            "scheduler:job:executed",
                            {"job_id": jid, "app": aid},
                            source="scheduler",
                        )
                except Exception as e:
                    print(f"[Scheduler] Job {jid} failed: {e}")
                    await self.kernel.events.emit(
                        "scheduler:job:failed",
                        {"job_id": jid, "app": aid, "error": str(e)},
                        source="scheduler",
                    )

            self._scheduler.add_job(
                job_wrapper,
                trigger=trigger,
                id=job_id,
                replace_existing=True,
                max_instances=1,
            )
            print(f"[Scheduler] Registered job {job_id} ({cron_expr})")

    def _read_skip_jobs(self) -> set[str]:
        """@scheduled job ids ("<app>:<job>") this machine must not run.

        Read once at start from scheduler.skip_jobs: a TOML list, or one
        comma-separated string (the EOS_SCHEDULER_SKIP_JOBS env override can
        only be a string). Any other shape is ignored with a warning, so a
        config typo cannot fail every app's load.
        """
        raw = self.kernel.config.get("scheduler.skip_jobs", []) or []
        if isinstance(raw, str):
            raw = raw.split(",")
        elif not isinstance(raw, (list, tuple)):
            print(f"[Scheduler] Ignoring scheduler.skip_jobs: expected a list, got {raw!r}")
            return set()
        return {str(j).strip() for j in raw if str(j).strip()}

    def unregister_app_jobs(self, app_id: str):
        """Remove all jobs for an app."""
        if not self._scheduler:
            return
        for job in self._scheduler.get_jobs():
            if job.id.startswith(f"{app_id}:"):
                job.remove()

    @property
    def jobs(self) -> list[dict]:
        """List all registered jobs."""
        if not self._scheduler:
            return []
        return [
            {
                "id": job.id,
                "next_run": str(job.next_run_time) if job.next_run_time else None,
                "trigger": str(job.trigger),
            }
            for job in self._scheduler.get_jobs()
        ]
