/* pdf-reader — annotation geometry and text helpers (pages/annot-core.js).
 *
 * A highlight is stored as boxes in page fractions, so it lands on the same
 * words at any zoom. These pin the selection → boxes step (line merging,
 * clipping, column gutters), clicking a highlight, notebook order, and the
 * quote/tag clean-up. Selecting in a real PDF is covered by
 * tests/test_sys_pdf_reader.py.
 */
import { test } from "node:test";
import assert from "node:assert/strict";
import { loadStatic } from "./shim.mjs";

const G = loadStatic("apps/public/standard/pdf-reader/pages/annot-core.js").PDFR_GEOM;
const PAGE = { left: 100, top: 50, width: 200, height: 400 };
const rect = (l, t, r, b) => ({ left: l, top: t, right: r, bottom: b });
const boxes = (rs) => Array.from(G.lineRects(rs, PAGE), (b) => Array.from(b));

test("the surface under test actually loaded", () => {
  for (const fn of ["lineRects", "hitTest", "compare", "cleanQuote", "parseTags"]) {
    assert.equal(typeof G[fn], "function", fn);
  }
  assert.deepEqual(Array.from(G.COLORS), ["y", "g", "b", "p", "r", "o"]);
});

test("a span box and its text box on one line become one box, in page fractions", () => {
  assert.deepEqual(boxes([rect(120, 90, 220, 100), rect(121, 91, 219, 99)]), [[0.1, 0.1, 0.5, 0.025]]);
});

test("words side by side on a line join; lines stay separate, top first", () => {
  assert.deepEqual(boxes([rect(150, 110, 200, 120), rect(120, 90, 160, 100), rect(163, 90, 220, 100)]),
    [[0.1, 0.1, 0.5, 0.025], [0.25, 0.15, 0.25, 0.025]]);
});

test("a selection across a column gutter stays two boxes", () => {
  // same line height (10 px), 100 px apart: far more than 1.5 line-heights
  assert.deepEqual(boxes([rect(110, 90, 150, 100), rect(250, 90, 290, 100)]),
    [[0.05, 0.1, 0.2, 0.025], [0.75, 0.1, 0.2, 0.025]]);
});

test("boxes are clipped to the page; off-page and caret-thin rects are dropped", () => {
  assert.deepEqual(boxes([rect(250, 90, 400, 100)]), [[0.75, 0.1, 0.25, 0.025]]);
  assert.deepEqual(boxes([rect(10, 90, 60, 100), rect(150, 500, 200, 510), rect(150, 90, 150.5, 100)]), []);
  assert.deepEqual(Array.from(G.lineRects([rect(1, 1, 5, 5)], { left: 0, top: 0, width: 0, height: 10 })), []);
});

test("clicking a highlight finds the newest one under the point, on that page only", () => {
  const older = { id: "old", page: 2, rects: [[0.1, 0.1, 0.5, 0.05]] };
  const newer = { id: "new", page: 2, rects: [[0.3, 0.12, 0.1, 0.01]] };
  const pageNote = { id: "legacy", page: 2, rects: [] };
  const anns = [older, newer, pageNote];
  assert.equal(G.hitTest(anns, 2, 0.35, 0.125, 0).id, "new");
  assert.equal(G.hitTest(anns, 2, 0.15, 0.12, 0).id, "old");
  assert.equal(G.hitTest(anns, 3, 0.35, 0.125, 0), null);
  assert.equal(G.hitTest(anns, 2, 0.9, 0.9, 0), null);
  // just below an underline: missed without padding, found with it
  assert.equal(G.hitTest(anns, 2, 0.15, 0.153, 0), null);
  assert.equal(G.hitTest(anns, 2, 0.15, 0.153, 0.004).id, "old");
});

test("the notebook lists annotations in reading order", () => {
  const a = (id, page, rects) => ({ id, page, rects });
  const list = [a("p2-low", 2, [[0.1, 0.8, 0.2, 0.02]]), a("p1-right", 1, [[0.6, 0.3, 0.2, 0.02]]),
    a("p2-top", 2, [[0.1, 0.1, 0.2, 0.02]]), a("p1-left", 1, [[0.1, 0.3, 0.2, 0.02]]),
    a("p2-page-note", 2, [])];
  assert.deepEqual(list.sort(G.compare).map((x) => x.id),
    ["p1-left", "p1-right", "p2-page-note", "p2-top", "p2-low"]);
});

test("a quote is one clean line; a hyphen at a line break is kept", () => {
  assert.equal(G.cleanQuote("  Turning left:\nwait for a\n  6 second gap "), "Turning left: wait for a 6 second gap");
  assert.equal(G.cleanQuote("a well-\nknown rule"), "a well-known rule");
  assert.equal(G.cleanQuote("in­ter­section"), "intersection");
  assert.equal(G.cleanQuote(null), "");
});

test("tags: split on spaces or commas, leading # dropped, no duplicates", () => {
  assert.deepEqual(Array.from(G.parseTags("safety, #gaps  turns,Safety ##x")), ["safety", "gaps", "turns", "x"]);
  assert.deepEqual(Array.from(G.parseTags('a"b c#d')), ["ab", "cd"]);
  assert.deepEqual(Array.from(G.parseTags("")), []);
});
