r"""Mutation table for tests/test_unit_link_scan.py — the scan behind the cached link index.

    EOS_TEST_BASE_URL=http://127.0.0.1:9 python .claude/skills/eos-mutation-verify/run_mutations.py tests/mutations/link_scan_offloop.py
"""

TARGET = "apps/public/core/link/app.py"
TESTS = "tests/test_unit_link_scan.py"

MUTATIONS = [
    ("scan runs on the event loop",
     "                links = await asyncio.to_thread(self._scan_links)",
     "                links = self._scan_links()",
     "test_read_and_build_both_run_off_the_event_loop"),
    ("dot-directories admitted",
     "            if any(part.startswith(\".\") for part in rel_parts):\n                continue\n            yield",
     "            yield",
     "test_dot_directories_are_excluded_like_vault_index_does"),
]
