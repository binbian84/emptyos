/* Reader — the reading shelf's page logic (apps/public/standard/reader/pages/shelf.js).
 * Rows copy the shape GET /reader/api/shelf returns (reader/shelf.py). */
import { test } from "node:test";
import assert from "node:assert/strict";
import { loadStatic } from "./shim.mjs";

const W = loadStatic(["emptyos/web/static/eos-components.js", "apps/public/standard/reader/pages/shelf.js"]);
const S = W.READER_SHELF;
const NOW = Date.parse("2026-11-15T12:00:00+00:00");

const row = (over) => ({ kind: "book", id: "x", title: "X", href: "/reader/#x",
  last_opened: null, progress: null, detail: "", ...over });

const ROWS = [
  row({ id: "m", href: "/reader/#m", title: "The Machine Stops", last_opened: "2026-11-15T09:00:00.123456+00:00", progress: 0.0385, detail: "¶ 10 of 260" }),
  row({ kind: "pdf", id: "t.pdf", title: "Tax notice", href: "/pdf-reader/?path=t.pdf", last_opened: "2026-11-14T12:00:00+00:00", progress: 0.5, detail: "Page 2 of 4" }),
  row({ kind: "original", id: "w", title: "Walden", href: "/reader/?original=w", last_opened: "2026-11-13T12:00:00+00:00", progress: 0.25, detail: "EPUB" }),
  row({ kind: "paper", id: "nsw", title: "Hazard Perception Handbook", href: "/library/#nsw", detail: "Transport for NSW · 2021" }),
  row({ id: "med", title: "Meditations" }),
];

test("the surface under test actually loaded", () => {
  assert.equal(typeof S.group, "function");
  assert.equal(typeof S.card, "function");
  assert.equal(typeof W.EOS_UI.entityCard, "function");
});

test("continue reading is the opened rows in the server's order, across kinds", () => {
  const g = S.group(ROWS, "");
  assert.deepEqual(Array.from(g.continueRows, (r) => r.id), ["m", "t.pdf", "w"]);
  assert.equal(g.total, 5);
});

test("continue reading stops at its cap", () => {
  const many = Array.from({ length: 9 }, (_, i) => row({ id: "b" + i, title: "B" + i, last_opened: "2026-11-15T00:00:00+00:00" }));
  assert.equal(S.group(many, "").continueRows.length, S.CONTINUE_MAX);
});

test("each kind gets its own section, in a fixed order", () => {
  const g = S.group(ROWS, "");
  assert.deepEqual(Array.from(g.sections, (s) => s.kind), ["book", "original", "pdf", "paper"]);
  assert.deepEqual(Array.from(g.sections[0].rows, (r) => r.id), ["m", "med"]);
  assert.equal(g.sections[2].more.href, "/pdf-reader/");
});

test("search filters every section by title, ignoring case", () => {
  const g = S.group(ROWS, "  hazard ");
  assert.equal(g.total, 1);
  assert.deepEqual(Array.from(g.sections, (s) => s.rows.length), [0, 0, 0, 1]);
  assert.equal(g.continueRows.length, 0);
});

test("search also finds a row by its detail (a paper's author or year)", () => {
  assert.deepEqual(Array.from(S.group(ROWS, "transport for nsw").sections[3].rows, (r) => r.id), ["nsw"]);
  assert.equal(S.group(ROWS, "2021").total, 1);
});

test("a card says what it is in words, how far in, and when it was opened", () => {
  const html = S.card(ROWS[0], NOW);
  assert.match(html, /The Machine Stops/);
  assert.match(html, />Book</);
  assert.match(html, /4% read/);
  assert.match(html, /<div class="eos-bar" aria-hidden="true">/, "the bar repeats the text, so it is hidden from screen readers");
  assert.match(html, /width:4%/);
  assert.match(html, /¶ 10 of 260/);
  assert.match(html, /opened 2h ago/);
  assert.match(html, /onclick="location\.href=&quot;\/reader\/#m&quot;"/);
});

test("an original names its format and opens through its link", () => {
  const html = S.card(ROWS[2], NOW);
  assert.match(html, />EPUB</);
  assert.match(html, /onclick="location\.href=&quot;\/reader\/\?original=w&quot;"/);
  assert.equal((html.match(/EPUB/g) || []).length, 1, "the format is not repeated in the meta line");
});

test("an original's format is its kind word and the rest of its detail is meta", () => {
  const html = S.card(row({ kind: "original", title: "Walden", href: "/reader/#walden",
    detail: "EPUB · ¶ 3 of 40 · 60% on the phone" }), NOW);
  assert.match(html, /eos-badge[^>]*>EPUB</);
  assert.match(html, /eec-meta">¶ 3 of 40 · 60% on the phone/);
});

test("a row without a link is not clickable", () => {
  assert.doesNotMatch(S.card(row({ href: null }), NOW), /onclick=/);
});

test("a row never opened shows no progress bar and no time", () => {
  const html = S.card(ROWS[4], NOW);
  assert.doesNotMatch(html, /eos-bar/);
  assert.doesNotMatch(html, /opened/);
});

test("titles and details are escaped", () => {
  const html = S.card(row({ title: '<img src=x onerror=alert(1)>', detail: "<b>x</b>" }), NOW);
  assert.doesNotMatch(html, /<img/);
  assert.doesNotMatch(html, /<b>x/);
});

test("percent rounds and clamps, and ignores what is not a number", () => {
  assert.equal(S.percent(0.0385), 4);
  assert.equal(S.percent(1.7), 100);
  assert.equal(S.percent(-1), 0);
  assert.equal(S.percent(null), null);
  assert.equal(S.percent("0.5"), null);
});
