r"""Mutation table for tests/test_unit_kb_off_loop.py — the full-text reader routes.

    EOS_TEST_BASE_URL=http://127.0.0.1:9 python .claude/skills/eos-mutation-verify/run_mutations.py tests/mutations/kb_fulltext_off_loop.py
"""

TARGET = "apps/public/standard/kb/fulltext.py"
TESTS = "tests/test_unit_kb_off_loop.py"

MUTATIONS = [
    ("index reads the archive on the loop",
     "    contents = await asyncio.to_thread(_index)",
     "    contents = _index()",
     "test_fulltext_index_reads_the_archive_off_the_loop"),
    ("section reads the archive on the loop",
     "    text = await asyncio.to_thread(_slice)",
     "    text = _slice()",
     "test_fulltext_section_reads_the_archive_off_the_loop"),
    ("missing archive no longer reported",
     "        return parse_contents(txt) if txt else None",
     "        return parse_contents(txt)",
     "test_fulltext_index_without_an_archive_still_answers"),
]
