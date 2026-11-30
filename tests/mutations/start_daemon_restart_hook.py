r"""Mutation table: the restart script must start the daemon through the launcher.

    python .claude/skills/eos-mutation-verify/run_mutations.py tests/mutations/start_daemon_restart_hook.py
"""

TARGET = "restart" + ".bat"
TESTS = "tests/test_unit_start_daemon_detached.py"

MUTATIONS = [
    ("foreground start restored",
     "    python scripts\\start_daemon_detached.py\n",
     "    python -m emptyos start\n",
     "test_restart_bat_starts_the_daemon_through_the_launcher"),
]
