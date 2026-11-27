/* learn — lesson Q&A panel rules (pages/lesson-ask.js).
 *
 * Rendering, focus and the request are exercised by a browser walk; what is
 * testable here is which media an answer may load, when an ask may start, and
 * what a reply does to the lesson's record.
 */
import { test } from "node:test";
import assert from "node:assert/strict";
import { loadStatic } from "./shim.mjs";

const W = loadStatic("apps/public/standard/learn/pages/lesson-ask.js");
const A = W.LessonAsk;
const plain = (v) => JSON.parse(JSON.stringify(v));

test("the surface under test actually loaded", () => {
  assert.equal(typeof A, "object");
  for (const name of ["mountLesson", "newRecord", "keepsMedia", "begin", "settle"]) {
    assert.equal(typeof A[name], "function", name);
  }
  assert.equal(A.MAX_QUESTION_CHARS, 2000);
  assert.equal(A.HISTORY_TURNS, 4);
});

test("only media served from the vault is kept", () => {
  assert.equal(A.keepsMedia("/api/vault/file?path=a%2Fb.png"), true);
  for (const src of [
    "https://evil.example/x.png",
    "//evil.example/x.png",
    "data:image/png;base64,AAAA",
    "https://evil.example/api/vault/file?path=x.png",
    "/other/api/vault/file?path=x.png",
    "/api/vault/file-list?path=x.png",
    "/api/vault/file",
    "", null, undefined,
  ]) {
    assert.equal(A.keepsMedia(src), false, String(src));
  }
});

test("an ask starts: pending is set, the error and draft are cleared", () => {
  const rec = A.newRecord();
  rec.error = "an old error"; rec.draft = "  why?  ";
  const out = A.begin(rec, "  why?  ");
  assert.deepEqual(plain(out), { ok: true, question: "why?", history: [] });
  assert.deepEqual(plain(rec), { turns: [], pending: "why?", error: "", draft: "" });
});

test("a second ask is refused while one is pending, and changes nothing", () => {
  const rec = A.newRecord();
  A.begin(rec, "first");
  const before = plain(rec);
  assert.deepEqual(plain(A.begin(rec, "second")), { ok: false, reason: "busy" });
  assert.deepEqual(plain(rec), before);
});

test("a blank question does not start an ask", () => {
  const rec = A.newRecord();
  for (const text of ["", "   ", "\n\t", null, undefined]) {
    assert.deepEqual(plain(A.begin(rec, text)), { ok: false, reason: "blank" });
  }
  assert.equal(rec.pending, null);
  assert.equal(rec.error, "");
});

test("an over-long question is refused whole, with its length and the limit", () => {
  const rec = A.newRecord();
  const out = A.begin(rec, "x".repeat(A.MAX_QUESTION_CHARS + 1));
  assert.deepEqual(plain(out), { ok: false, reason: "long" });
  assert.equal(rec.pending, null);
  assert.ok(rec.error.includes(String(A.MAX_QUESTION_CHARS + 1)), rec.error);
  assert.ok(rec.error.includes(String(A.MAX_QUESTION_CHARS)), rec.error);
});

test("a question exactly at the limit starts", () => {
  const rec = A.newRecord();
  assert.equal(A.begin(rec, "x".repeat(A.MAX_QUESTION_CHARS)).ok, true);
});

test("history is the most recent turns, questions and answers only", () => {
  const rec = A.newRecord();
  for (let i = 0; i < A.HISTORY_TURNS + 2; i++) {
    rec.turns.push({ q: "q" + i, a: "a" + i, provenance: { mode: "local" }, lessonCut: false });
  }
  const out = A.begin(rec, "next");
  assert.deepEqual(plain(out.history), [
    { q: "q2", a: "a2" }, { q: "q3", a: "a3" }, { q: "q4", a: "a4" }, { q: "q5", a: "a5" },
  ]);
});

test("an answer becomes a turn and ends the pending state", () => {
  const rec = A.newRecord();
  A.begin(rec, "why?");
  const turn = A.settle(rec, "why?", { answer: "Because.", provenance: { mode: "local" }, lesson_cut: true });
  assert.deepEqual(plain(turn), { q: "why?", a: "Because.", provenance: { mode: "local" }, lessonCut: true });
  assert.equal(rec.pending, null);
  assert.equal(rec.turns.length, 1);
  assert.equal(rec.error, "");
  assert.equal(rec.draft, "");
});

test("lessonCut is true only for an explicit true from the server", () => {
  for (const [value, expected] of [[true, true], [false, false], [undefined, false], ["yes", false], [1, false]]) {
    const rec = A.newRecord();
    A.begin(rec, "q");
    assert.equal(A.settle(rec, "q", { answer: "a", lesson_cut: value }).lessonCut, expected, String(value));
  }
});

test("a failed ask keeps the server's reason and puts the question back", () => {
  const rec = A.newRecord();
  A.begin(rec, "why?");
  assert.equal(A.settle(rec, "why?", { error: "This month's AI limit is reached." }), null);
  assert.deepEqual(plain(rec), { turns: [], pending: null, error: "This month's AI limit is reached.", draft: "why?" });
});

test("no reply, an empty answer or a non-text answer is a failure, never a blank turn", () => {
  for (const res of [null, undefined, {}, { answer: "" }, { answer: 42 }, { answer: null }]) {
    const rec = A.newRecord();
    A.begin(rec, "why?");
    assert.equal(A.settle(rec, "why?", res), null);
    assert.equal(rec.turns.length, 0);
    assert.ok(rec.error.length > 0);
    assert.equal(rec.draft, "why?");
    assert.equal(rec.pending, null);
  }
});

test("an answer that also carries an error is a failure", () => {
  const rec = A.newRecord();
  A.begin(rec, "q");
  assert.equal(A.settle(rec, "q", { answer: "partial", error: "cut off" }), null);
  assert.equal(rec.error, "cut off");
});

test("a failed question does not overwrite text typed since", () => {
  const rec = A.newRecord();
  A.begin(rec, "first");
  rec.draft = "something newer";
  A.settle(rec, "first", { error: "failed" });
  assert.equal(rec.draft, "something newer");
});

test("after a failure the same lesson can ask again", () => {
  const rec = A.newRecord();
  A.begin(rec, "q");
  A.settle(rec, "q", { error: "failed" });
  assert.equal(A.begin(rec, "q").ok, true);
  assert.equal(rec.error, "");
});
