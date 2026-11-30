r"""Mutation table for tests/test_unit_search_embed_text.py — empty notes in the sweep.

    EOS_TEST_BASE_URL=http://127.0.0.1:9 python .claude/skills/eos-mutation-verify/run_mutations.py tests/mutations/search_empty_note.py
"""

TARGET = "apps/public/core/search/indexer.py"
TESTS = "tests/test_unit_search_embed_text.py"

MUTATIONS = [
    ("empty note dropped by the reader (old behaviour)",
     "        out.append((rel, embed_text(text, self._EMBED_TEXT_LIMIT) if text.strip() else \"\"))",
     "        if text.strip():\n            out.append((rel, embed_text(text, self._EMBED_TEXT_LIMIT)))",
     "test_read_changed_reports_an_empty_note_as_read"),
    ("empty note's entry not written, old vector keeps serving",
     "            entries[rel] = {\"m\": mt, \"s\": sz, \"sig\": \"\", \"t\": EMBED_TEXT_VERSION}",
     "            pass",
     "test_emptied_note_drops_its_old_vector_and_completes"),
    ("empty note recorded without its stat, so it is read every sweep",
     "            entries[rel] = {\"m\": mt, \"s\": sz, \"sig\": \"\", \"t\": EMBED_TEXT_VERSION}",
     "            entries[rel] = {\"m\": 0.0, \"s\": -1, \"sig\": \"\", \"t\": EMBED_TEXT_VERSION}",
     "test_emptied_note_drops_its_old_vector_and_completes"),
    ("only notes already in the manifest get an empty entry",
     "    for rel, text in pairs:\n        if not text:\n",
     "    for rel, text in pairs:\n        if not text and rel in entries:\n",
     "test_new_empty_note_settles_in_one_sweep"),
    ("completeness counts attempts, not vectors (old behaviour)",
     "    complete = len(todo) <= len(pairs) and all(_has_vector(cache, sig) for _, _, sig in missing)",
     "    complete = len(missing) <= len(to_embed) and len(todo) <= len(pairs)",
     "test_failed_batch_does_not_report_complete"),
    ("empty text sent to the embedder",
     "    fresh = [(rel, text, _sig(text)) for rel, text in pairs if text]",
     "    fresh = [(rel, text, _sig(text)) for rel, text in pairs]",
     "test_emptied_note_drops_its_old_vector_and_completes"),
    ("report counts empty entries as indexed",
     "        \"indexed\": _searchable(entries),\n        \"changed\"",
     "        \"indexed\": len(entries),\n        \"changed\"",
     "test_emptied_note_drops_its_old_vector_and_completes"),
    ("status counts empty entries as indexed",
     "        \"enabled\": self._background_index_on(),\n        \"indexed\": _searchable(entries),",
     "        \"enabled\": self._background_index_on(),\n        \"indexed\": len(entries),",
     "test_status_counts_only_searchable_entries"),
    ("a failed read is treated as empty",
     "        except Exception:\n            continue\n        out.append(",
     "        except Exception:\n            text = \"\"\n        out.append(",
     "test_unreadable_note_still_keeps_the_index_incomplete"),
]
