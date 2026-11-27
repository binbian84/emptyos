r"""Mutation table for tests/test_unit_search_embed_text.py — the helper.

    python .claude/skills/eos-mutation-verify/run_mutations.py tests/mutations/search_embed_text_shared.py
"""

TARGET = "apps/public/core/search/shared.py"
TESTS = "tests/test_unit_search_embed_text.py"

MUTATIONS = [
    ("frontmatter kept in the embed text",
     "    body = strip_frontmatter(text)\n",
     "    body = text\n",
     "test_frontmatter_is_not_embedded"),
    ("frontmatter-only note embeds an empty body",
     "    if not body.strip():\n        body = text\n",
     "    if False:\n        body = text\n",
     "test_frontmatter_only_note_keeps_its_raw_head"),
    ("cut applied to the raw file again",
     "    return body[:limit]\n",
     "    return text[:limit]\n",
     "test_section_past_the_raw_cut_reaches_the_vector"),
    ("review: version string no longer names the limit",
     'EMBED_TEXT_VERSION = "body-1500"',
     'EMBED_TEXT_VERSION = "body"',
     "test_text_version_names_the_limit"),
]
