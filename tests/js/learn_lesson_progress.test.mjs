/* learn — lesson progress rules (pages/lesson-progress.js).
 *
 * The marks in the syllabus and the lesson sidebar, and the "% read" figure on
 * a long lesson. Painting them is a browser matter; the decisions are here.
 */
import { test } from "node:test";
import assert from "node:assert/strict";
import { loadStatic } from "./shim.mjs";

const W = loadStatic("apps/public/standard/learn/pages/lesson-progress.js");
const P = W.LessonProgress;

test("the surface under test actually loaded", () => {
  assert.equal(typeof P, "object");
  assert.equal(typeof P.of, "function");
  assert.equal(typeof P.readFraction, "function");
});

test("an untouched lesson has the empty mark and no words", () => {
  assert.deepEqual({ ...P.of({ completed: false, quiz_score: null }) }, { mark: "○", cls: "", note: "" });
  assert.deepEqual({ ...P.of({}) }, { mark: "○", cls: "", note: "" });
});

test("a quiz taken on a lesson not marked done shows as started, with the score", () => {
  assert.deepEqual({ ...P.of({ completed: false, quiz_score: 67 }) }, { mark: "◐", cls: "started", note: "Quiz 67%" });
});

test("a quiz score of 0 is a score, not a missing one", () => {
  assert.deepEqual({ ...P.of({ quiz_score: 0 }) }, { mark: "◐", cls: "started", note: "Quiz 0%" });
});

test("a completed lesson says Done, and keeps its quiz score beside it", () => {
  assert.deepEqual({ ...P.of({ completed: true }) }, { mark: "✓", cls: "done", note: "Done" });
  assert.deepEqual({ ...P.of({ completed: true, quiz_score: 100 }) }, { mark: "✓", cls: "done", note: "Done · Quiz 100%" });
});

test("every state carries a word or a distinct mark, never a class alone", () => {
  const marks = [P.of({}), P.of({ quiz_score: 50 }), P.of({ completed: true })].map((p) => p.mark);
  assert.equal(new Set(marks).size, 3);
});

test("a lesson that fits in the window below the nav has nothing to track", () => {
  assert.equal(P.readFraction(100, 600, 52, 800), null);
  assert.equal(P.readFraction(100, 748, 52, 800), null);
  assert.equal(P.readFraction(100, 0, 52, 800), null);
});

test("a long lesson reads as the share of its text that has come into view", () => {
  // 4000px of text whose top sits 200px down an 800px window: 600px are in view
  assert.equal(P.readFraction(200, 4000, 52, 800), 0.15);
  // scrolled so the text's top is 1200px above the window: 2000px seen
  assert.equal(P.readFraction(-1200, 4000, 52, 800), 0.5);
});

test("the figure stops at 0 and at 1", () => {
  assert.equal(P.readFraction(900, 4000, 52, 800), 0);
  assert.equal(P.readFraction(-3200, 4000, 52, 800), 1);
  assert.equal(P.readFraction(-9000, 4000, 52, 800), 1);
});
