r"""Mutation table for tests/test_unit_kb_off_loop.py.

    EOS_TEST_BASE_URL=http://127.0.0.1:9 python .claude/skills/eos-mutation-verify/run_mutations.py tests/mutations/kb_off_loop.py
"""

TARGET = "apps/public/standard/kb/notes.py"
TESTS = "tests/test_unit_kb_off_loop.py"

MUTATIONS = [
    ("enriched listing back on the loop",
     "    return await asyncio.to_thread(self.list_notes, **kwargs, all_notes=snapshot)",
     "    return self.list_notes(**kwargs, all_notes=snapshot)",
     "test_enriched_listing_reads_bodies_off_the_loop"),
    ("snapshot ignored, index read in the thread",
     "    if all_notes is None:\n        all_notes = _listing_snapshot(self, project)",
     "    all_notes = _listing_snapshot(self, project)",
     "test_enriched_listing_reads_bodies_off_the_loop"),
    ("review: enriched listing drops the project's sources",
     '    return self._all_notes(include_project=bool((project or "").strip()))',
     "    return self._all_notes(include_project=False)",
     "test_enriched_project_listing_includes_that_projects_sources"),
    ("health back on the loop",
     "    return await asyncio.to_thread(_health_report, self, all_notes)",
     "    return _health_report(self, all_notes)",
     "test_health_reads_bodies_off_the_loop"),
    ("note detail backlinks on the loop",
     "    backlinks = await asyncio.to_thread(self._kb_backlinks, slug, all_notes)",
     "    backlinks = self._kb_backlinks(slug, all_notes)",
     "test_note_detail_reads_backlinks_off_the_loop"),
    ("reference full text read on the loop",
     "            titles = await asyncio.to_thread(self._chapter_titles, props)",
     "            titles = self._chapter_titles(props)",
     "test_reference_note_reads_its_full_text_off_the_loop"),
    ("?enrich=1 ignored",
     '        enrich=(request.query_params.get("enrich", "") == "1"),\n        project=request.query_params.get("project", ""),\n    )\n    if not',
     '        enrich=False,\n        project=request.query_params.get("project", ""),\n    )\n    if not',
     "test_enriched_listing_reads_bodies_off_the_loop"),
]
