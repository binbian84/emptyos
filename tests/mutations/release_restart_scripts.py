r"""Mutation table: a build ships every script restart.bat runs, and what they import.

    python .claude/skills/eos-mutation-verify/run_mutations.py tests/mutations/release_restart_scripts.py
"""

TARGET = "release.toml"
# A node id, not the file: the file's TestVersionIsOneNumber has been red since
# v0.9.0 (pyproject.toml never bumped past 0.8.1), which would fail the pre-check.
TESTS = "tests/test_unit_package_release.py::test_every_script_restart_bat_needs_ships"

MUTATIONS = [
    ("port check left out",
     '    "scripts/free_daemon_port.py",\n',
     "",
     "test_every_script_restart_bat_needs_ships"),
    ("the module it imports left out",
     '    "scripts/daemon_watchdog.py",\n',
     "",
     "test_every_script_restart_bat_needs_ships"),
    ("watchdog installer left out",
     '    "scripts/install_watchdog_task.ps1",\n',
     "",
     "test_every_script_restart_bat_needs_ships"),
    ("script the watchdog runs by path left out",
     '    "scripts/find_console_spawner.ps1",\n',
     "",
     "test_every_script_restart_bat_needs_ships"),
    ("detached launcher left out",
     '    "scripts/start_daemon_detached.py",\n',
     "",
     "test_every_script_restart_bat_needs_ships"),
]
