r"""Mutation table for tests/test_unit_kb_off_loop.py — a source's clause list.

    EOS_TEST_BASE_URL=http://127.0.0.1:9 python .claude/skills/eos-mutation-verify/run_mutations.py tests/mutations/kb_sources_off_loop.py
"""

TARGET = "apps/public/standard/kb/sources.py"
TESTS = "tests/test_unit_kb_off_loop.py"

MUTATIONS = [
    ("bodies read on the loop",
     "        await asyncio.to_thread(_read_bodies)",
     "        _read_bodies()",
     "test_source_clauses_reads_bodies_off_the_loop"),
    ("bodies read even for the outline",
     "    if bodies and rows:",
     "    if rows:",
     "test_source_clauses_outline_reads_no_bodies"),
    ("route returns the coroutine",
     "    return await self.source_clauses(slug, bodies=bodies)",
     "    return self.source_clauses(slug, bodies=bodies)",
     "test_source_clauses_route_answers_the_list_not_a_coroutine"),
    ("bodies attached to the wrong rows after sort",
     "                row[\"body\"] = self.vault_read_body(row[\"path\"]) or \"\"",
     "                row[\"body\"] = self.vault_read_body(rows[0][\"path\"]) or \"\"",
     "test_source_clauses_reads_bodies_off_the_loop"),
    ("slug lookup moved into the worker",
     "    ref = self._note_by_slug(reference_slug)\n    if not ref:\n        return {\"error\": \"source not found\"",
     "    ref = await asyncio.to_thread(self._note_by_slug, reference_slug)\n    if not ref:\n        return {\"error\": \"source not found\"",
     "test_source_clauses_reads_bodies_off_the_loop"),
]
