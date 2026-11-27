/* Pins the Layers timeline's pure geometry and words (life-system P5.1).
 *
 * The page draws what /life-plan/api/layers computes; the few decisions it
 * makes itself are here: where a day sits on a band, which days a funnel joins,
 * which dot words a label says, and the words counted beside a band's name.
 *
 * `life-plan` is a PERSONAL app (apps/personal/ is gitignored from this repo),
 * so this file skips rather than fails where that tree is absent.
 */

import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { loadStatic, REPO_ROOT } from "./shim.mjs";

const REL = "apps/personal/life-plan/pages/life-plan-layers.js";
const PRESENT = fs.existsSync(path.join(REPO_ROOT, REL));
const skip = !PRESENT && "apps/personal absent";
const L = PRESENT ? loadStatic(["emptyos/web/static/eos-components.js", REL]).LifePlanLayers : null;
const close = (a, b) => assert.ok(Math.abs(a - b) < 1e-9, `${a} != ${b}`);

test("the module under test is actually loaded", { skip }, () => {
  assert.equal(typeof L.pct, "function");
  assert.equal(typeof L.funnel, "function");
});

test("a day starts and ends where the band's days put it", { skip }, () => {
  // November: 30 days, so each day is 1/30 of the band.
  close(L.pct("2026-11-01", "2026-11-01", "2026-11-30"), 0);
  close(L.pctEnd("2026-11-30", "2026-11-01", "2026-11-30"), 100);
  close(L.pct("2026-11-16", "2026-11-01", "2026-11-30"), 50);
  close(L.pctEnd("2026-11-15", "2026-11-01", "2026-11-30"), 50);
  // Outside the band pins to an edge (the server sends only dots inside).
  close(L.pct("2027-01-01", "2026-11-01", "2026-11-30"), 100);
  close(L.pct("2026-01-01", "2026-11-01", "2026-11-30"), 0);
});

test("a funnel joins only the days both bands cover", { skip }, () => {
  const two = { from: "2026-08-01", to: "2028-07-31" };
  const year = { from: "2026-01-01", to: "2026-12-31" };
  const f = Array.from(L.funnel(year, two));
  // Top: Aug-Dec 2026 inside the two-year band, from its left edge.
  close(f[0], 0);
  close(f[1], L.pctEnd("2026-12-31", two.from, two.to));
  // Bottom: only the August-December part of the year band, not all of it.
  close(f[2], L.pct("2026-08-01", year.from, year.to));
  close(f[3], 100);
  assert.ok(f[2] > 50, "the year's January-July has no parent above it");
});

test("a band inside its parent narrows to its own days", { skip }, () => {
  const f = Array.from(L.funnel({ from: "2026-11-01", to: "2026-11-30" }, { from: "2026-10-01", to: "2026-12-31" }));
  close(f[0], L.pct("2026-11-01", "2026-10-01", "2026-12-31"));
  close(f[1], L.pctEnd("2026-11-30", "2026-10-01", "2026-12-31"));
  assert.deepEqual([f[2], f[3]], [0, 100]);
});

test("a week under 22 years still has a visible funnel", { skip }, () => {
  const f = Array.from(L.funnel({ from: "2026-11-09", to: "2026-11-15" }, { from: "2024-01-01", to: "2046-12-31" }));
  close(f[1] - f[0], 0.6);
});

test("bands with no days in common have no funnel", { skip }, () => {
  assert.equal(L.funnel({ from: "2029-01-01", to: "2029-12-31" }, { from: "2026-01-01", to: "2028-12-31" }), null);
});

test("a dot label says every word but the quiet ones, and keeps an emoji whole", { skip }, () => {
  assert.equal(L.dotLabel({ kind: "clock", label: "will", status: "done" }), "will · done");
  assert.equal(L.dotLabel({ kind: "clock", label: "will", status: "later" }), "will");
  assert.equal(L.dotLabel({ kind: "review", layer_label: "Half-year", status: "passed", from_above: true }),
    "review · Half-year · passed · from above");
  const long = L.dotLabel({ kind: "clock", label: "x".repeat(26) + "🛂🛂🛂", status: "later" });
  assert.equal(long, "x".repeat(26) + "🛂…");
});

test("a band's words are counted, quiet ones left out", { skip }, () => {
  const words = L.bandWords({ dots: [
    { kind: "clock", status: "start now" }, { kind: "clock", status: "later" },
    { kind: "clock", status: "start now" }, { kind: "review", status: "passed" },
  ] });
  assert.deepEqual(Array.from(words, (x) => `${x.n} ${x.word}`), ["2 start now", "1 passed"]);
});

test("a status word becomes a safe class name", { skip }, () => {
  assert.equal(L.cssWord('start now"><x'), "start-now-x");
});
