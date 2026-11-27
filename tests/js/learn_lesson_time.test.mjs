/* learn — study-time pure rules (pages/lesson-time.js).
 *
 * The timer, the listeners and the reports are exercised by a browser walk;
 * what is testable here is what counts as studying, how much one tick may
 * add, and the words the learner reads.
 */
import { test } from "node:test";
import assert from "node:assert/strict";
import { loadStatic } from "./shim.mjs";

const W = loadStatic("apps/public/standard/learn/pages/lesson-time.js");
const T = W.LessonTime;

test("the surface under test actually loaded", () => {
  assert.equal(typeof T, "object");
  for (const name of ["isActive", "step", "takeSeconds", "afterReply", "routeIsLesson", "label",
                      "countsLine", "start", "stop", "mountCatalog", "mountCourse"]) {
    assert.equal(typeof T[name], "function", name);
  }
  assert.equal(T.IDLE_MS, 120000);
  assert.equal(T.MAX_GAP_MS, 5000);
});

test("a hidden tab never counts, even with a video playing", () => {
  assert.equal(T.isActive({ visible: false, playing: true, now: 1000, lastInputAt: 1000 }), false);
});

test("recent input counts; input older than the idle limit does not", () => {
  const now = 1_000_000;
  assert.equal(T.isActive({ visible: true, playing: false, now, lastInputAt: now - (T.IDLE_MS - 1) }), true);
  assert.equal(T.isActive({ visible: true, playing: false, now, lastInputAt: now - T.IDLE_MS }), false);
});

test("a playing video counts with no input at all", () => {
  assert.equal(T.isActive({ visible: true, playing: true, now: 9_000_000, lastInputAt: 0 }), true);
});

test("an active tick adds the time since the last tick", () => {
  const s = { ...T.step({ last: 1000, pendingMs: 250 }, 2000, true) };
  assert.deepEqual(s, { last: 2000, pendingMs: 1250 });
});

test("an idle tick adds nothing but still moves the clock on", () => {
  const s = { ...T.step({ last: 1000, pendingMs: 250 }, 2000, false) };
  assert.deepEqual(s, { last: 2000, pendingMs: 250 });
});

test("a late tick adds at most the gap limit: sleep is not study", () => {
  const eightHours = 8 * 3600 * 1000;
  const s = T.step({ last: 0, pendingMs: 0 }, eightHours, true);
  assert.equal(s.pendingMs, T.MAX_GAP_MS);
  assert.equal(s.last, eightHours);
});

test("a clock that went backwards adds nothing", () => {
  assert.equal(T.step({ last: 5000, pendingMs: 100 }, 4000, true).pendingMs, 100);
});

test("only whole seconds are reported; the fraction is kept", () => {
  assert.deepEqual({ ...T.takeSeconds(30750) }, { seconds: 30, restMs: 750 });
  assert.deepEqual({ ...T.takeSeconds(999) }, { seconds: 0, restMs: 999 });
  assert.deepEqual({ ...T.takeSeconds(0) }, { seconds: 0, restMs: 0 });
});

test("one report carries at most the limit; the rest stays on the clock", () => {
  const max = T.MAX_REPORT_SECONDS;
  assert.equal(max, 120);
  assert.deepEqual({ ...T.takeSeconds(max * 1000) }, { seconds: max, restMs: 0 });
  // ten minutes built up while the daemon was away
  assert.deepEqual({ ...T.takeSeconds(600_500) }, { seconds: max, restMs: 480_500 });
});

test("a backlog drains completely over successive reports, losing nothing", () => {
  let pending = 600_500, sentTotal = 0, reports = 0;
  while (T.takeSeconds(pending).seconds > 0) {
    const take = T.takeSeconds(pending);
    pending = T.afterReply(take.restMs, take.seconds, { ok: true, counted: take.seconds });
    sentTotal += take.seconds; reports += 1;
  }
  assert.equal(sentTotal, 600);
  assert.equal(pending, 500);
  assert.equal(reports, 5);
});

test("a failed report gives all its seconds back", () => {
  for (const res of [null, undefined, {}, { error: "study time could not be saved" }, { ok: false }, { counted: 30 }]) {
    assert.equal(T.afterReply(750, 30, res), 30_750, JSON.stringify(res));
  }
});

test("a counted report gives nothing back", () => {
  assert.equal(T.afterReply(750, 30, { ok: true, counted: 30 }), 750);
});

test("seconds the server did not count go back on the clock", () => {
  assert.equal(T.afterReply(0, 300, { ok: true, counted: 120, capped: true }), 180_000);
  assert.equal(T.afterReply(500, 30, { ok: true, counted: 0 }), 30_500);
});

test("a reply cannot take more off the clock than was sent, or add to it", () => {
  assert.equal(T.afterReply(750, 30, { ok: true, counted: 999 }), 750);
  assert.equal(T.afterReply(750, 30, { ok: true, counted: -5 }), 750);
  assert.equal(T.afterReply(750, 30, { ok: true }), 750);
  assert.equal(T.afterReply(750, 30, { ok: true, counted: "30" }), 750);
});

test("the clock starts only while the address still names that lesson", () => {
  assert.equal(T.routeIsLesson("#course/c1/lesson/2", "c1", 2, false), true);
  assert.equal(T.routeIsLesson("#course/c1/lesson/2/quiz", "c1", 2, true), true);
  // gone back to the course page, the catalog, another lesson, another course
  for (const hash of ["#course/c1", "", "#", "#review", "#course/c1/lesson/3", "#course/c2/lesson/2",
                      "#course/c1/lesson/2/quiz", "#course/c1/diagnostic", "#course/c1/lesson/22"]) {
    assert.equal(T.routeIsLesson(hash, "c1", 2, false), false, hash);
  }
  // the quiz clock does not start on the lesson page, nor the reverse
  assert.equal(T.routeIsLesson("#course/c1/lesson/2", "c1", 2, true), false);
  assert.equal(T.routeIsLesson("#course/c1/lesson/2/quiz/extra", "c1", 2, true), false);
});

test("a course id is compared as the address spells it", () => {
  assert.equal(T.routeIsLesson("#course/my%20course/lesson/0", "my%20course", 0, false), true);
  assert.equal(T.routeIsLesson("#course/my%20course/lesson/0", "my course", 0, false), false);
});

test("the counts line leaves out what did not happen", () => {
  assert.equal(T.countsLine({ seconds: 4800, questions: 5, quizzes: 3, completed: 2 }),
    "1 h 20 min studied · 2 lessons completed · 3 quizzes taken · 5 questions asked");
  assert.equal(T.countsLine({ seconds: 0, questions: 1, quizzes: 1, completed: 1 }),
    "1 lesson completed · 1 quiz taken · 1 question asked");
  assert.equal(T.countsLine({ seconds: 30 }), "under a minute studied");
});

test("the counts line is empty when nothing was recorded", () => {
  assert.equal(T.countsLine({ seconds: 0, questions: 0, quizzes: 0, completed: 0 }), "");
  assert.equal(T.countsLine({}), "");
  assert.equal(T.countsLine(undefined), "");
});

test("the label a learner reads", () => {
  assert.equal(T.label(0), "no time yet");
  assert.equal(T.label(undefined), "no time yet");
  assert.equal(T.label(1), "under a minute");
  assert.equal(T.label(59), "under a minute");
  assert.equal(T.label(60), "1 min");
  assert.equal(T.label(119), "1 min");
  assert.equal(T.label(3599), "59 min");
  assert.equal(T.label(3600), "1 h");
  assert.equal(T.label(3660), "1 h 1 min");
  assert.equal(T.label(7325), "2 h 2 min");
});
