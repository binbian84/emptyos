/* TaskFocusCard.reason — the word a Tasks Focus card shows for why a task is
 * in the top three (apps/public/core/task/pages/focus-card.js). The cards
 * used to show the bare urgency score and "Due 2026-11-19" for a task eleven
 * days overdue; .claude/rules/list-card-density.md asks for status in words.
 */
import { test } from "node:test";
import assert from "node:assert/strict";
import { loadStatic } from "./shim.mjs";

const { TaskFocusCard } = loadStatic("apps/public/core/task/pages/focus-card.js");
const TODAY = "2026-11-30";
const why = (task) => ({ ...TaskFocusCard.reason(task, TODAY) });

test("the helper loaded", () => {
  assert.equal(typeof TaskFocusCard?.reason, "function");
});

test("an overdue task says how many days, in the danger chip", () => {
  assert.deepEqual(why({ due: "2026-11-19", overdue_days: 11 }), { label: "11d overdue", cls: "due-stale" });
});

test("overdue days come from the server, as on the list rows", () => {
  // The server and the browser can be on different dates (time zones); the card
  // must say what the list row beside it says, so it never recounts.
  assert.deepEqual(why({ due: "2026-11-29", overdue_days: 0 }), { label: "Due 2026-11-29", cls: "due-future" });
});

test("due today, tomorrow, within a week, and later", () => {
  assert.deepEqual(why({ due: "2026-11-30" }), { label: "Due today", cls: "due-aging" });
  assert.deepEqual(why({ due: "2026-12-01" }), { label: "Due tomorrow", cls: "due-future" });
  assert.deepEqual(why({ due: "2026-12-07" }), { label: "Due in 7d", cls: "due-future" });
  assert.deepEqual(why({ due: "2026-12-08" }), { label: "Due 2026-12-08", cls: "due-future" });
});

test("a due with a time part reads by its date", () => {
  assert.deepEqual(why({ due: "2026-11-30T09:00" }), { label: "Due today", cls: "due-aging" });
});

test("undated tasks name their reason without a date", () => {
  assert.deepEqual(why({ actionability: "next" }), { label: "Next action", cls: "due-future" });
  assert.deepEqual(why({ actionability: "someday" }), { label: "By urgency", cls: "due-future" });
  assert.deepEqual(why({ due: "not a date", actionability: "next" }), { label: "Next action", cls: "due-future" });
});

test("daysUntil is whole calendar days and null for a non-date", () => {
  assert.equal(TaskFocusCard.daysUntil("2026-11-28", "2026-11-30"), 2);
  assert.equal(TaskFocusCard.daysUntil("2026-11-30", "2026-11-28"), -2);
  assert.equal(TaskFocusCard.daysUntil("2026-11-30", ""), null);
});
