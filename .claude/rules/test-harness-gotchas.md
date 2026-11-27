---
paths:
  - "tests/**"
  - ".github/workflows/**"
  - ".claude/skills/eos-mutation-verify/**"
---

# Test Harness Gotchas — pytest, CI and mocks

Split out of `dev-gotchas.md` (2026-11-11) to keep the always-loaded rule set
under its 150k budget. The harness traps that are not pytest-specific (pipe
timeouts, reading through a filter, a walk on the wrong page) stay there.

## CI

- **CI installs pytest unpinned, so a test green on this machine can be red in CI on a version change alone.** Local pytest 9.0.2 accepted `pytest.approx` over a list of `(id, value)` tuples; CI's 9.2.0 refuses nested data, and Engine conformance went red with no code change (`test_backfill_bank.py`, 2026-11-08). Compare such pairs as `dict(pairs) == pytest.approx(dict(expected))`, which also checks the ids. When a CI-only failure has no diff to blame, compare the `Successfully installed pytest-…` line in the job log with `python -m pytest --version`.
- **A CI failure that repeats with identical numbers on identical package versions, while other runs pass, is the machine, not flakiness.** GitHub's runners are not one hardware type, and OpenBLAS picks its kernels per CPU, so an ill-conditioned solve rounds one way on some runners and another way on others, deterministically on each. A test comparing two routes that are equal in exact arithmetic (a coefficient vector against the model built from it) then flips with the runner, and re-running "until green" hides it. Measured 2026-11-10 on `engines/line_model`: three failing runs printed exactly 6.361658658463519e-06 against 6.3243035309309515e-06 on numpy 2.5.4, while the runs between them passed on the same numpy (hardware is the likely cause; the jobs did not log their CPU). Report a figure through the route a user re-measures (`evaluate`), and pin it there tightly; `d68135ff5`.

## A test that needs no daemon must be named `test_unit_*` or `test_sdk_*`

`tests/conftest.py::_require_daemon_for_http_tests` skips every test whose
module name does not start with `_DAEMON_FREE_TEST_PREFIXES` (`test_sdk_`,
`test_unit_`) whenever the daemon is down. So a pure unit test named
`test_podcast_*.py` passes while `:9000` is up and quietly skips when it is
not: in CI, on a fresh clone, or after the daemon dies mid-session. Measured
2026-11-15: three daemon-free podcast test files read "passed" all session,
then skipped all 106 tests the moment the daemon was unreachable; renamed to
`test_unit_podcast_*` they ran. Name a test by what it needs, and when a
daemon-free run reports skips, read the reason (`-rs`) before calling it green.

## A pytest run on a file under `%TEMP%` scans all of `%TEMP%`

With no ini file, pytest sets no `confcutdir`, walks every ancestor of the
argument from the drive root, and **lists each level in full**. A throwaway test
under `%TEMP%` therefore stats every sibling there, and one deleted by another
process mid-walk fails collection (`FileNotFoundError` in "ERROR collecting test
session"): 1 run in 3 on 2026-09-28, with many sessions churning the directory.
Write a `pytest.ini` beside throwaway tests; it pins the rootdir and ends the
walk there (and cut that suite from 65-150 s to 46 s). Repo tests are immune:
`pyproject.toml` stops the walk at the repo root.

## `--timeout` bounds only the FIRST attempt when `--reruns` is on

pytest-timeout is not re-armed on a pytest-rerunfailures retry, so `--reruns N`
silently removes the protection that `--timeout` exists to provide. The first
attempt is killed on schedule; every retry runs unbounded.

Measured 2026-09-11 on the CI API job, which runs `--timeout=60 --reruns 2`:

```
04:33:32  test_config PASSED
04:34:32  test_check_safety RERUN     60.1s   <- pytest-timeout fired
04:44:32  test_check_safety RERUN    600.4s   <- the httpx client timeout fired
04:45:28  job cancelled at timeout-minutes: 15, attempt 3 still running
```

The second attempt ran **ten times its limit** and was stopped only by the
test's own `timeout=600` httpx client; had that been absent it would have run
to the job ceiling. The whole job read as a silent 15-minute hang.

Two consequences. A per-test timeout is not a bound on a suite that retries —
size `timeout-minutes` as if the slowest test can run `reruns + 1` times
unbounded. And when a run stalls with **no output at all**, suspect this before
suspecting a wedged server: `-q` gives dots that name nothing, so switch to `-v`
(pytest writes the nodeid *before* running the item, making the last log line
the culprit) rather than guessing from the progress percentage.

Sibling of the harness traps above: a harness that cannot bound the thing under
test does not report a timeout, it reports nothing.

## A route mock copies a real response, never the shape you expected

A UI test that mocks an API with the shape the page code *assumes* agrees with
the bug it should catch. markitup's "send to tasks" read `/projects/api/projects`
as `{projects: [...]}`; the real route answers a bare array, so the project
datalist and the typo notice were dead — and the test passed, because its mock
returned the same wrong shape (caught in review, `672aaa24`). Build a mock from
a captured response (`curl` the real route once) and say so beside it.
