r"""Mutation table: the watchdog's respawn breaks away from its own job.

    python .claude/skills/eos-mutation-verify/run_mutations.py tests/mutations/watchdog_respawn_breakaway.py
"""

TARGET = "scripts/daemon_watchdog.py"
TESTS = "tests/test_unit_daemon_watchdog.py"

MUTATIONS = [
    ("no breakaway attempt",
     "    attempts = ([0x00000008 | 0x00000200 | 0x01000000, 0x00000008 | 0x00000200]",
     "    attempts = ([0x00000008 | 0x00000200]",
     "test_respawn_breaks_away_from_the_watchdogs_job"),
    ("refused breakaway gives up",
     "                if getattr(e, \"winerror\", None) != 5 or i == len(attempts) - 1:",
     "                if True:",
     "test_respawn_breaks_away_from_the_watchdogs_job"),
    ("every failure retried",
     "                if getattr(e, \"winerror\", None) != 5 or i == len(attempts) - 1:",
     "                if i == len(attempts) - 1:",
     "test_respawn_does_not_retry_other_start_failures"),
]
