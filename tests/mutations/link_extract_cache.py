r"""Mutation table for tests/test_unit_link_extract_cache.py — the per-note link cache.

    EOS_TEST_BASE_URL=http://127.0.0.1:9 python .claude/skills/eos-mutation-verify/run_mutations.py tests/mutations/link_extract_cache.py
"""

TARGET = "apps/public/core/link/app.py"
TESTS = "tests/test_unit_link_extract_cache.py"

_KEY_CHECK = "if _usable_link_entry(hit) and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:"
_LOAD_CHECK = (
    "        if (not isinstance(data, dict) or data.get(\"parser\") != _extract_fingerprint()\n"
    "                or data.get(\"root\") != str(root)):"
)
_SAVE_GATE = (
    "        if cache and changed and (not self._link_cache_saved\n"
    "                                  or time.monotonic() - self._link_cache_saved > self._LINK_CACHE_SAVE_EVERY_S):"
)

MUTATIONS = [
    ("cache never hits (old behaviour: parse every note)",
     "                cache[rel] = hit\n                continue",
     "                pass",
     "test_unchanged_notes_are_not_parsed_again"),
    ("cache keyed on size only",
     _KEY_CHECK,
     "if _usable_link_entry(hit) and hit[1] == st.st_size:",
     "test_same_size_edit_with_a_new_mtime_is_parsed"),
    ("cache keyed on mtime only",
     _KEY_CHECK,
     "if _usable_link_entry(hit) and hit[0] == st.st_mtime_ns:",
     "test_same_mtime_new_size_is_parsed"),
    ("entry shape not checked",
     "            and isinstance(hit[2], list) and all(isinstance(t, str) for t in hit[2]))",
     "            )",
     "test_a_malformed_cache_entry_is_parsed_again"),
    ("no racy window",
     "            key = st.st_mtime_ns if now_ns - st.st_mtime_ns >= racy_ns else -1",
     "            key = st.st_mtime_ns",
     "test_a_note_too_fresh_to_trust_is_read_again"),
    ("deleted notes kept from the old cache",
     "        cache: dict[str, list] = {}\n        reread = 0",
     "        cache: dict[str, list] = dict(old)\n        reread = 0",
     "test_deleted_and_added_notes"),
    ("unreadable note kept with no links",
     "            except Exception:\n                continue  # dropped, as before",
     "            except Exception:\n                text = \"\"  # dropped, as before",
     "test_an_unreadable_note_is_left_out_as_before"),
    ("unmounted vault wipes the saved cache",
     "        if not root.exists():\n            # An unmounted",
     "        if False:\n            # An unmounted",
     "test_an_unmounted_vault_keeps_the_saved_cache"),
    ("saved cache never loaded",
     "            self._link_cache = self._load_link_cache(root)",
     "            self._link_cache = {}",
     "test_saved_cache_spares_a_restart_the_full_parse"),
    ("parser fingerprint not checked",
     _LOAD_CHECK,
     "        if (not isinstance(data, dict)\n                or data.get(\"root\") != str(root)):",
     "test_cache_from_another_vault_or_parser_is_ignored"),
    ("vault root not checked",
     _LOAD_CHECK,
     "        if not isinstance(data, dict) or data.get(\"parser\") != _extract_fingerprint():",
     "test_cache_from_another_vault_or_parser_is_ignored"),
    ("fingerprint ignores the shared markdown parser",
     "        for f in (linkindex.__file__, markdown_render.__file__):",
     "        for f in (linkindex.__file__,):",
     "test_fingerprint_covers_both_parser_modules"),
    ("unreadable cache file raises",
     "            data = json.loads(path.read_text(encoding=\"utf-8\"))\n        except Exception:\n            return {}",
     "            data = json.loads(path.read_text(encoding=\"utf-8\"))\n        except OSError:\n            return {}",
     "test_unreadable_cache_file_falls_back_to_a_full_parse"),
    ("saved on every change (no throttle)",
     _SAVE_GATE,
     "        if changed:",
     "test_saves_are_throttled_after_the_first"),
    ("first build never saved",
     _SAVE_GATE,
     "        if cache and changed and self._link_cache_saved and (\n"
     "                time.monotonic() - self._link_cache_saved > self._LINK_CACHE_SAVE_EVERY_S):",
     "test_saved_cache_spares_a_restart_the_full_parse"),
]
