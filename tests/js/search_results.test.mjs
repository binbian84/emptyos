/* Pure-logic pins for the search page's result list
 * (apps/public/core/search/pages/search-results.js — the shipped file).
 *
 * The page asks two lanes the same question (file names, note text) and draws
 * one list. What can go quietly wrong is all here: a file shown twice, a
 * filter left out of the request, a lane asked a question it cannot answer,
 * a file's own text coming back as markup.
 *
 * Values built inside the vm sandbox carry its prototypes, so they are
 * normalised with JSON before assert/strict compares them.
 */

import { test } from "node:test";
import assert from "node:assert/strict";
import { loadStatic } from "./shim.mjs";

const SR = loadStatic("apps/public/core/search/pages/search-results.js").SearchResults;
const plain = (v) => JSON.parse(JSON.stringify(v));

test("the module loads and exposes its functions", () => {
  for (const name of ["key", "params", "isActive", "lanes", "merge", "place", "metaParts",
    "highlight", "status", "captionLane", "clock", "captionRows", "captionSection"]) {
    assert.equal(typeof SR[name], "function", `${name} missing`);
  }
  assert.equal(SR.ANY, "all");
});

test("params sends q and only the filters that are set", () => {
  assert.equal(SR.params({ q: "cable rating", where: "all", kind: "all", when: "all", sort: "" }),
    "q=cable%20rating");
  assert.equal(
    SR.params({ q: "a&b", where: "10_Projects", kind: "pdf", when: "week", sort: "size", limit: 50 }),
    "q=a%26b&where=10_Projects&kind=pdf&when=week&sort=size&limit=50");
  assert.equal(SR.params({ q: "", where: "日记" }), "q=&where=%E6%97%A5%E8%AE%B0");
  assert.equal(SR.params({}), "q=");
});

test("isActive: words or any one filter make a search; nothing makes none", () => {
  const none = { q: "  ", where: "all", kind: "all", when: "all" };
  assert.equal(SR.isActive(none), false);
  assert.equal(SR.isActive({ ...none, q: "x" }), true);
  for (const one of [{ where: "outside" }, { kind: "pdf" }, { when: "today" }]) {
    assert.equal(SR.isActive({ ...none, ...one }), true, JSON.stringify(one));
  }
  // The sort alone is not a question.
  assert.equal(SR.isActive({ ...none, sort: "modified" }), false);
});

test("lanes: each lane is asked only what it can answer", () => {
  const f = (o) => ({ q: "cable", where: "all", kind: "all", when: "all", ...o });
  assert.deepEqual(plain(SR.lanes(f({}), true)), { names: true, text: true });
  // No file index (or not the operator): note text only.
  assert.deepEqual(plain(SR.lanes(f({}), false)), { names: false, text: true });
  // Note text lives only in the vault, and only in notes.
  assert.deepEqual(plain(SR.lanes(f({ where: "outside" }), true)), { names: true, text: false });
  assert.deepEqual(plain(SR.lanes(f({ kind: "pdf" }), true)), { names: true, text: false });
  assert.deepEqual(plain(SR.lanes(f({ kind: "notes" }), true)), { names: true, text: true });
  // Several kinds at once: note text is asked when notes are among them (the server's rule).
  assert.deepEqual(plain(SR.lanes(f({ kind: "pdf,notes" }), true)), { names: true, text: true });
  assert.deepEqual(plain(SR.lanes(f({ kind: "pdf,images" }), true)), { names: true, text: false });
  assert.deepEqual(plain(SR.lanes(f({ kind: "keynotes" }), true)), { names: true, text: false });
  assert.deepEqual(plain(SR.lanes(f({ where: "10_Projects" }), true)), { names: true, text: true });
  // No words: there is no text to look for, but a filter can still list files.
  assert.deepEqual(plain(SR.lanes(f({ q: "", kind: "pdf" }), true)), { names: true, text: false });
  assert.deepEqual(plain(SR.lanes(f({ q: "" }), true)), { names: false, text: false });
});

const N = (name, o = {}) => ({ path: `D:\\vault\\${name}`, name, match: "name", snippet: "", ...o });
const T = (name, o = {}) => ({ path: `D:/vault/${name}`, name, match: "text", snippet: `line of ${name}`, ...o });

test("merge: a file both lanes found is one row, in its name-lane place, with the snippet", () => {
  const out = plain(SR.merge([N("a.md"), N("b.pdf")], [T("c.md"), T("A.md")], ""));
  assert.deepEqual(out.map((r) => r.name), ["a.md", "b.pdf", "c.md"]);
  assert.deepEqual(out.map((r) => r.match), ["both", "name", "text"]);
  assert.equal(out[0].snippet, "line of A.md");
  assert.equal(out[1].snippet, "");
});

test("merge: best match keeps both lanes' own orders; nothing is dropped or doubled", () => {
  const names = [N("z.md"), N("y.md"), N("z.md")];           // a repeat inside one lane
  const texts = [T("m.md"), T("y.md"), T("k.md"), T("m.md")];
  const out = plain(SR.merge(names, texts, ""));
  assert.deepEqual(out.map((r) => r.name), ["z.md", "y.md", "m.md", "k.md"]);
  assert.deepEqual(plain(SR.merge(null, undefined, "")), []);
  // The inputs are not modified: a re-render merges the same lane rows again.
  assert.equal(names[1].match, "name");
});

test("merge: a chosen order sorts the whole list, unknown values last", () => {
  const rows = [
    N("b.md", { mtime: 200, size: 5 }), N("a.md", { mtime: null, size: 50 }),
  ];
  const texts = [T("C.md", { mtime: 300, size: null }), T("d.md", { mtime: 100, size: 20 })];
  const names = (sort) => plain(SR.merge(rows, texts, sort)).map((r) => r.name);
  assert.deepEqual(names("modified"), ["C.md", "b.md", "d.md", "a.md"]);
  assert.deepEqual(names("size"), ["a.md", "d.md", "b.md", "C.md"]);
  assert.deepEqual(names("name"), ["a.md", "b.md", "C.md", "d.md"]);
  assert.deepEqual(names(""), ["b.md", "a.md", "C.md", "d.md"]);
});

test("key: one identity however a path is spelled", () => {
  assert.equal(SR.key("D:\\Vault\\A.md"), SR.key("d:/vault/a.md"));
  assert.notEqual(SR.key("d:/vault/a.md"), SR.key("d:/vault/b.md"));
  assert.equal(SR.key("\\\\nas\\Share\\A.md"), SR.key("//NAS/share/a.md"));
  // Where names are case-sensitive, two spellings are two files — neither is dropped.
  assert.notEqual(SR.key("/v/Notes/A.md"), SR.key("/v/notes/a.md"));
  assert.deepEqual(plain(SR.merge([{ path: "/v/Notes/A.md", name: "A.md", match: "name" }],
    [{ path: "/v/notes/a.md", name: "a.md", match: "text", snippet: "x" }], "")).map((r) => r.name),
    ["A.md", "a.md"]);
  assert.equal(SR.key(null), "");
});

test("place: a vault file shows its vault folder, anything else its full folder", () => {
  assert.equal(SR.place({ vault_path: "10_Projects/cable/sizing.md", folder: "D:/vault/10_Projects/cable" }),
    "10_Projects/cable");
  assert.equal(SR.place({ vault_path: "top.md", folder: "D:/vault" }), "Vault");
  assert.equal(SR.place({ vault_path: "", folder: "D:/work/specs" }), "D:/work/specs");
  assert.equal(SR.place({}), "");
});

test("metaParts: state is a word, and an unknown value is left out, never zero", () => {
  const fmt = { date: (s) => `d${s}`, bytes: (n) => `${n}b` };
  assert.deepEqual(plain(SR.metaParts({ is_dir: false, mtime: 5, size: 0 }, fmt)), ["Modified d5", "0b"]);
  assert.deepEqual(plain(SR.metaParts({ is_dir: true, mtime: 5, size: null }, fmt)), ["Folder", "Modified d5"]);
  assert.deepEqual(plain(SR.metaParts({ is_dir: null, mtime: null, size: null }, fmt)),
    ["Not readable \u2014 moved, deleted or no access"]);
});

const esc = (s) => String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");

test("highlight: marks the words, and a file's own markup stays text", () => {
  assert.equal(SR.highlight("The Cable rating", "cable RATING", esc),
    "The <mark>Cable</mark> <mark>rating</mark>");
  assert.equal(SR.highlight("<script>alert(1)</script> cable", "cable", esc),
    "&lt;script&gt;alert(1)&lt;/script&gt; <mark>cable</mark>");
  // A query that is itself markup, or a regex, matches literally and breaks nothing.
  assert.equal(SR.highlight("a <b> c", "<b>", esc), "a <mark>&lt;b&gt;</mark> c");
  assert.equal(SR.highlight("cost (a+b)*", "(a+b)*", esc), "cost <mark>(a+b)*</mark>");
  // A word that also occurs inside the tag just written is not re-marked —
  // with a second word, which is what would walk back over the first one's tag.
  assert.equal(SR.highlight("mark my words", "mark", esc), "<mark>mark</mark> my words");
  assert.equal(SR.highlight("words mark", "words mark", esc), "<mark>words</mark> <mark>mark</mark>");
  assert.equal(SR.highlight("mark my words", "mark k", esc), "<mark>mark</mark> my words");
  // A word is never found inside an entity the escaping produced.
  assert.equal(SR.highlight("R&D", "a", esc), "R&amp;D");
  assert.equal(SR.highlight("a < b", "lt", esc), "a &lt; b");
  assert.equal(SR.highlight("R&D amp", "amp", esc), "R&amp;D <mark>amp</mark>");
  assert.equal(SR.highlight("x", "", esc), "x");
  assert.equal(SR.highlight("", "x", esc), "");
});

test("status: counts, a full page, and which lane is still answering", () => {
  assert.equal(SR.status(1, {}, false), "1 result");
  assert.equal(SR.status(0, {}, false), "0 results");
  assert.equal(SR.status(50, {}, true), "50+ results");
  assert.equal(SR.status(3, { text: true }, false), "3 results \u00b7 searching note text\u2026");
  assert.equal(SR.status(0, { names: true, text: true }, false),
    "0 results \u00b7 looking up file names\u2026 \u00b7 searching note text\u2026");
});

test("captions are asked only with words, Video Digest installed, and no filter that rules them out", () => {
  const any = { where: "all", kind: "all", when: "all" };
  assert.equal(SR.captionLane({ ...any, q: "pier" }, true), true);
  assert.equal(SR.captionLane({ ...any, q: "pier", where: "" }, true), true);
  assert.equal(SR.captionLane({ ...any, q: "pier" }, false), false);
  assert.equal(SR.captionLane({ ...any, q: "   " }, true), false);
  // Digests are found by tag wherever they are filed: no folder can be honoured.
  for (const ruled of [{ where: "30_Resources" }, { where: "10_Projects" }, { where: "outside" },
    { where: "gallery" }, { kind: "notes" }, { kind: "pdf" }, { when: "week" }]) {
    assert.equal(SR.captionLane({ ...any, q: "pier", ...ruled }, true), false, JSON.stringify(ruled));
  }
});

test("a caption's time reads as Listen shows it", () => {
  assert.equal(SR.clock(12.375), "0:12.375");
  assert.equal(SR.clock(48), "0:48");
  assert.equal(SR.clock(125.5), "2:05.5");
  assert.equal(SR.clock(0), "0:00");
});

test("caption hits become cards that open their row, and a hit with an unsafe link is dropped", () => {
  const hit = (href, extra = {}) => ({ title: "Video B", source_url: href,
    line: { text: "Lanterns drift past the pier.", start: 12.375, duration: 1.25 }, ...extra });
  const good = "/video-digest/?v=PLAYWRTSTB1&t=12.375&end=13.625&cue=2-lspvm#x.md";
  const out = plain(SR.captionRows({ total: 9, results: [
    hit(good), hit("//example.com/x"), hit("/\\example.com"), hit("https://example.com/"),
    hit("/\t/example.com"), hit("/\n/example.com"), hit("/\r/example.com"), hit(undefined),
    hit(good, { line: null }),
    hit(good, { title: "Second", line: { text: "  Lanterns\ndrift   past\tthe pier. ", start: 48 } }),
    hit(good, { title: "Third" }),
  ] }, 2));
  assert.equal(out.total, 9);
  assert.deepEqual(out.rows, [
    { href: good, title: "Video B", clock: "0:12.375", text: "Lanterns drift past the pier." },
    { href: good, title: "Second", clock: "0:48", text: "Lanterns drift past the pier." },
  ]);
  assert.deepEqual(plain(SR.captionRows({}, 5)), { rows: [], total: 0 });
});

const escTest = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const escAttrTest = (s) => escTest(s).replace(/'/g, "&#39;");

test("the caption section links each card to its row and escapes what it shows", () => {
  const href = "/video-digest/?v=PLAYWRTSTB1&t=12.375&end=13.625&cue=2-lspvm#a%22b.md";
  const html = SR.captionSection({ q: "pier & <b>", total: 7, rows: [
    { href, title: 'Talk <img src=x onerror="x()">', clock: "0:12.375", text: "the pier & <b>dusk</b>" },
  ] }, escTest, escAttrTest);
  assert.match(html, /<span class="section-title">Said in your videos<\/span>/);
  assert.match(html, /7 matches in saved captions/);
  assert.ok(html.includes('<a class="result-card caption-hit" href="' + escAttrTest(href) + '">'), html);
  assert.doesNotMatch(html, /<img|<b>/);
  assert.match(html, /Talk &lt;img src=x onerror=&quot;x\(\)&quot;&gt;/);
  assert.match(html, /<span class="result-path">0:12\.375<\/span>/);
  assert.match(html, /<mark>[^<]*pier[^<]*<\/mark>|<mark>pier<\/mark>/, "the query is highlighted");
  assert.ok(html.includes('href="/video-digest/?transcript=pier%20%26%20%3Cb%3E">All 7 in Video Digest</a>'), html);
});

test("the caption section says one match, omits the more link when all are shown, and is empty otherwise", () => {
  const row = { href: "/video-digest/?v=X&t=1&cue=0-a#x.md", title: "T", clock: "0:01", text: "word" };
  const one = SR.captionSection({ q: "word", total: 1, rows: [row] }, escTest, escAttrTest);
  assert.match(one, /1 match in saved captions/);
  assert.doesNotMatch(one, /All \d+ in Video Digest/);
  for (const state of [null, { pending: true }, { error: "HTTP 500" }, { q: "x", total: 0, rows: [] }]) {
    assert.equal(SR.captionSection(state, escTest, escAttrTest), "", JSON.stringify(state));
  }
});
