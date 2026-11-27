r"""Mutation table for tests/test_unit_search_embed_text.py — the query-time walk.

    python .claude/skills/eos-mutation-verify/run_mutations.py tests/mutations/search_embed_text_semantic.py
"""

TARGET = "apps/public/core/search/semantic.py"
TESTS = "tests/test_unit_search_embed_text.py"

MUTATIONS = [
    ("walk path embeds the raw head",
     '            "text": embed_text(text, self._EMBED_TEXT_LIMIT),',
     '            "text": text[:self._EMBED_TEXT_LIMIT],',
     "test_query_time_walk_embeds_body_text"),
]
