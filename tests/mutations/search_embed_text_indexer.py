r"""Mutation table for tests/test_unit_search_embed_text.py — the background sweep.

Rows marked "review" were found by the hostile review of 2026-11-28: each was a
broken version the first suite still passed.

    python .claude/skills/eos-mutation-verify/run_mutations.py tests/mutations/search_embed_text_indexer.py
"""

TARGET = "apps/public/core/search/indexer.py"
TESTS = "tests/test_unit_search_embed_text.py"

MUTATIONS = [
    ("sweep reads the raw head",
     "            out.append((rel, embed_text(text, self._EMBED_TEXT_LIMIT)))",
     "            out.append((rel, text[: self._EMBED_TEXT_LIMIT]))",
     "test_sweep_reads_body_text"),
    ("old-text entries never re-read",
     '        elif e.get("t") != EMBED_TEXT_VERSION:\n            upgrade.append(rel)\n',
     "",
     "test_entry_from_old_text_is_reembedded_even_when_unchanged"),
    ("new entries not stamped with the text version",
     '"sig": sig, "t": EMBED_TEXT_VERSION}',
     '"sig": sig}',
     "test_entry_from_old_text_is_reembedded_even_when_unchanged"),
    ("every entry re-read on every sweep",
     '        elif e.get("t") != EMBED_TEXT_VERSION:\n',
     "        else:\n",
     "test_current_entry_is_left_alone"),
    ("review: entries stamped although not embedded",
     "    complete = len(missing)",
     '    for rel in todo:\n        entries.setdefault(rel, {})["t"] = EMBED_TEXT_VERSION\n    complete = len(missing)',
     "test_entry_not_embedded_this_sweep_keeps_its_old_stamp"),
    ("review: upgrades queued ahead of real changes",
     "    todo = changed + upgrade",
     "    todo = upgrade + changed",
     "test_new_note_is_embedded_before_upgrades"),
    ("review: a failed batch's zero vector counts as done",
     "    return bool(vec) and any(vec)",
     "    return sig in cache",
     "test_failed_batch_keeps_the_old_vector_serving"),
    ("review: cached zero vector never re-requested",
     "            cache.pop(sig, None)",
     "            pass",
     "test_cached_zero_vector_is_retried"),
]
