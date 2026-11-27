r"""Mutation table for tests/test_unit_kb_off_loop.py — the compose and atomize routes.

    EOS_TEST_BASE_URL=http://127.0.0.1:9 python .claude/skills/eos-mutation-verify/run_mutations.py tests/mutations/kb_compose_off_loop.py
"""

TARGET = "apps/public/standard/kb/compose.py"
TESTS = "tests/test_unit_kb_off_loop.py"

MUTATIONS = [
    ("compose index reads the archive on the loop",
     "    titles = await asyncio.to_thread(self._chapter_titles, props or {})",
     "    titles = self._chapter_titles(props or {})",
     "test_compose_index_reads_the_archive_off_the_loop"),
    ("compose chapter reads bodies on the loop",
     "    sections = await asyncio.to_thread(_sections)",
     "    sections = _sections()",
     "test_compose_chapter_reads_clause_bodies_off_the_loop"),
    ("atomize reads the archive on the loop",
     "    txt = await asyncio.to_thread(self._read_fulltext_for, props)",
     "    txt = self._read_fulltext_for(props)",
     "test_atomize_reads_the_archive_off_the_loop"),
    ("atomize plans on the loop",
     "    specs = await asyncio.to_thread(\n        plan_atomization,\n        txt,",
     "    specs = (lambda *a, **k: plan_atomization(*a, **k))(\n        txt,",
     "test_atomize_plans_off_the_loop"),
]
