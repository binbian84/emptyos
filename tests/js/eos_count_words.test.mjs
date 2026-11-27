/* EOS.countWords — the dictation / hands-free polish threshold (eos.js).
 *
 * Both overlays decided "is this long enough to polish?" by splitting on
 * whitespace, so a spoken Chinese sentence (no spaces) counted as ONE word and
 * was never polished — on the very engine (local Whisper) the dictation page
 * recommends for Chinese. The server mirror is count_words in
 * emptyos/sdk/text_cleanup.py. CASES below is a hand-kept COPY of
 * tests/test_sdk_text_cleanup.py::COUNT_CASES: add a row to both, or a case
 * one implementation gets wrong goes unchecked in the other. (Python's
 * str.split and JS \s also disagree on a few characters: Python alone splits
 * on U+001C-001F and U+0085, JS alone on U+FEFF; speech-to-text produces none.)
 */

import { test } from "node:test";
import assert from "node:assert/strict";
import { loadStatic } from "./shim.mjs";

const CASES = [
  ["", 0],
  ["   ", 0],
  ["add milk to the list", 5],
  ["今天天气很好", 6],
  ["明天下午三点开会", 8],
  ["call 张伟 tomorrow", 4],
  ["これはテストです", 8],
  ["오늘 날씨가 좋다", 3],
  ["CAB-700502 is late", 3],
  // CJK touching Latin / digits with no space (a CJK char must split, not glue).
  ["明天meeting改到3点", 7],
  // Full-width punctuation between ideographs is not a word.
  ["好的，明天见。", 5],
  [" — ", 0],
  // The two outer ranges: Extension A (U+3400) and compatibility ideographs (U+F900).
  ["㐀豈", 2],
];

function load() {
  const store = new Map();
  const ctx = loadStatic("emptyos/web/static/eos.js", {
    // eos.js reads preferences at load; a pure helper needs only a stub store.
    localStorage: {
      getItem: (k) => (store.has(k) ? store.get(k) : null),
      setItem: (k, v) => store.set(k, String(v)),
      removeItem: (k) => store.delete(k),
    },
    fetch: () => Promise.resolve({ ok: true, status: 200, json: async () => ({}), headers: { get: () => null } }),
    // Load-time timers are DOM auto-mount (see eos_byok_fetch.test.mjs).
    setTimeout: () => 0,
    setInterval: () => 0,
  });
  assert.equal(typeof ctx.EOS?.countWords, "function", "eos.js did not expose EOS.countWords");
  return ctx.EOS;
}

test("countWords counts CJK characters, whitespace tokens otherwise", () => {
  const EOS = load();
  for (const [text, want] of CASES) {
    assert.equal(EOS.countWords(text), want, JSON.stringify(text));
  }
});

test("countWords tolerates null and undefined", () => {
  const EOS = load();
  assert.equal(EOS.countWords(null), 0);
  assert.equal(EOS.countWords(undefined), 0);
});

test("a long Chinese sentence clears the default polish threshold", () => {
  // The defect: this used to count as 1, below every threshold (6 / 8).
  const EOS = load();
  assert.ok(EOS.countWords("我想把这个会议改到下周三上午十点") > 8);
});
