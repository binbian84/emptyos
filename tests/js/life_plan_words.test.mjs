/* Pins the words the Life Plan page decides for itself.
 *
 * The page draws what /life-plan/api/* computes; what it words on its own is
 * here: how hours left read when a week is short, whether a week is the
 * current one, what a clock's day count is counted to, and how an Ask row is
 * named.
 *
 * `life-plan` is a PERSONAL app (apps/personal/ is gitignored from this repo),
 * so this file skips rather than fails where that tree is absent.
 */

import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { loadStatic, REPO_ROOT } from "./shim.mjs";

const REL = "apps/personal/life-plan/pages/life-plan-words.js";
const PRESENT = fs.existsSync(path.join(REPO_ROOT, REL));
const skip = !PRESENT && "apps/personal absent";
const W = PRESENT ? loadStatic([REL]).LifePlanWords : null;

test("the module under test is actually loaded", { skip }, () => {
  for (const f of ["hours", "leftShown", "overrunText", "weekWhen", "clockDays", "askWeekLabel"]) {
    assert.equal(typeof W[f], "function", f);
  }
});

test("hours left never show below zero", { skip }, () => {
  assert.equal(W.hours(W.leftShown([-2, 6])), "0–6 h");
  assert.equal(W.hours(W.leftShown([-5, -2])), "0 h");
  assert.equal(W.hours(W.leftShown([3, 3])), "3 h");
  assert.equal(W.hours(W.leftShown(null)), "—");
});

test("a week that may be short says by how much; one that is short says so", { skip }, () => {
  assert.equal(W.overrunText([-2, 6]), "may run over by up to 2 h");
  // the best case is still 2 h short: certain, and both ends are said
  assert.equal(W.overrunText([-5, -2]), "over by 2–5 h");
  assert.equal(W.overrunText([-3, -3]), "over by 3 h");
  assert.equal(W.overrunText([0, 6]), "");
  assert.equal(W.overrunText([4, 6]), "");
  assert.equal(W.overrunText(null), "");
});

test("a week is past, current or ahead, with both of its ends inside it", { skip }, () => {
  assert.equal(W.weekWhen("2026-11-11", "2026-11-09", "2026-11-15"), "now");
  assert.equal(W.weekWhen("2026-11-09", "2026-11-09", "2026-11-15"), "now");
  assert.equal(W.weekWhen("2026-11-15", "2026-11-09", "2026-11-15"), "now");
  assert.equal(W.weekWhen("2026-11-16", "2026-11-09", "2026-11-15"), "past");
  assert.equal(W.weekWhen("2026-11-08", "2026-11-09", "2026-11-15"), "");
  assert.equal(W.weekWhen(undefined, "2026-11-09", "2026-11-15"), "");
});

test("a clock's day count names the day it is counted to", { skip }, () => {
  const start = { kind: "date", date: "2026-11-14" };
  assert.equal(W.clockDays({ days: 3, status: "soon", latest_start: start }), "start in 3 d");
  assert.equal(W.clockDays({ days: 0, status: "start now", latest_start: start }), "start today");
  assert.equal(W.clockDays({ days: -3, status: "start now", latest_start: start }), "start was 3 d ago");
  // no latest-start day: the count runs to the deadline, and says so
  assert.equal(W.clockDays({ days: 39, status: "later", latest_start: { kind: "none" } }), "due in 39 d");
  assert.equal(W.clockDays({ days: -2, status: "overdue" }), "due was 2 d ago");
  assert.equal(W.clockDays({ days: null, status: "undated", latest_start: start }), "");
  assert.equal(W.clockDays({ days: -9, status: "done", latest_start: start }), "");
});

test("an Ask row carries the week name the answer uses", { skip }, () => {
  assert.equal(W.askWeekLabel({ week: 46, label: "W46 11-09 → 11-15" }), "W46 11-09 → 11-15");
  assert.equal(W.askWeekLabel({ week: 45, label: "11-06 → 11-08" }), "W45 11-06 → 11-08");
  assert.equal(W.askWeekLabel({ week: 47, label: "" }), "W47");
  assert.equal(W.askWeekLabel({ week: 47 }), "W47");
});

test("every status the two tabs show has a badge colour, and amber means look", { skip }, () => {
  for (const w of ["start now", "maybe"]) assert.equal(W.STATUS_MAP[w], "shelved", w);
  for (const w of ["overdue", "in progress", "soon", "later", "recurring", "done", "undated", "fits", "unknown", "no room"]) {
    assert.ok(W.STATUS_MAP[w], w);
  }
});
