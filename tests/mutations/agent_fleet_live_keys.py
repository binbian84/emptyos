r"""Mutation table for the Agent Fleet sweep's live-session set — the sweep
reads only sessions that have not ended; ingest marks each session it writes.

    python .claude/skills/eos-mutation-verify/run_mutations.py tests/mutations/agent_fleet_live_keys.py
"""

TARGET = "apps/extension/dev/agent_fleet/app.py"
TESTS = "tests/test_sys_agent_fleet.py"

MUTATIONS = [
    ("the sweep rescans every record each time",
     "        live = self.__dict__.get(\"_fleet_live\")\n        if live is not None:\n            return live\n",
     "",
     "test_sweep_reads_only_sessions_that_have_not_ended"),
    ("ended sessions are kept in the set",
     "r.get(\"id\") and r.get(\"status\") != \"ended\"",
     "r.get(\"id\")",
     "test_sweep_reads_only_sessions_that_have_not_ended"),
    ("ingest does not mark the sessions it writes",
     "            self._mark_live(session_key)\n            await self._write_record(session_key, record)\n",
     "            await self._write_record(session_key, record)\n",
     "test_a_session_started_after_the_first_sweep_still_expires"),
    ("review: ingest marks a session only after its write",
     "            self._mark_live(session_key)\n            await self._write_record(session_key, record)\n",
     "            await self._write_record(session_key, record)\n            self._mark_live(session_key)\n",
     "test_a_write_cancelled_after_it_landed_is_still_swept"),
    ("the set is made only after the scan returns",
     "        live = self.__dict__[\"_fleet_live\"] = set()\n        try:\n            records = await self._all_records()\n",
     "        try:\n            records = await self._all_records()\n            live = self.__dict__[\"_fleet_live\"] = set()\n",
     "test_a_session_recorded_during_the_first_scan_is_not_missed"),
    ("ingest marks only sessions it has never seen",
     "        if live is not None:\n            live.add(session_key)\n",
     "        if live is not None and not self._registry_sync().get(self._storage_id(session_key)):\n            live.add(session_key)\n",
     "test_a_reopened_session_is_swept_again"),
    ("review: the sweep keeps sessions it finds ended",
     "                if not record or record.get(\"status\") == \"ended\":\n                    live.discard(session_key)\n",
     "                if not record or record.get(\"status\") == \"ended\":\n",
     "test_a_session_ended_after_the_first_scan_is_read_once_then_dropped"),
    ("review: the sweep keeps sessions it ends itself",
     "                    live.discard(session_key)\n                    transitions.append",
     "                    transitions.append",
     "test_a_session_the_sweep_ends_is_not_read_again"),
    ("review: a cancelled first scan leaves an empty set behind",
     "        except BaseException:\n",
     "        except Exception:\n",
     "test_a_cancelled_first_scan_is_retried_by_the_next_sweep"),
    ("a failed scan leaves an empty set behind",
     "            self.__dict__.pop(\"_fleet_live\", None)\n",
     "            pass\n",
     "test_a_failed_first_scan_is_retried_by_the_next_sweep"),
]
