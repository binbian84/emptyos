// Recipes detail view — what is shown of one serving (pages/recipe-view.js).
// Personal app (gitignored) — skips when absent.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { loadStatic } from "./shim.mjs";

const REL = "apps/personal/recipes/pages/recipe-view.js";
const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..");
const present = fs.existsSync(path.join(ROOT, REL));
const view = () => loadStatic(REL).RecipeView;
const plain = (rows) => JSON.parse(JSON.stringify(Array.from(rows)));

test("the helper file loads its one global", { skip: !present }, () => {
  const v = view();
  for (const name of ["servingFigures", "servingLines", "unreadLine"]) {
    assert.equal(typeof v[name], "function", name);
  }
});

test("figures are shown with their labels, and an absent one is left out, not 0", { skip: !present }, () => {
  const v = view();
  assert.deepEqual(plain(v.servingFigures({ protein_per_serving: 40, carbs_per_serving: null, fat_per_serving: 0 })), [
    { value: "40", label: "g protein" }, { value: "0", label: "g fat" },
  ]);
  assert.deepEqual(plain(v.servingFigures({ protein_per_serving: 12.25 })), [{ value: "12.25", label: "g protein" }]);
  // Calories are already in the stats row, so they are not repeated here.
  assert.deepEqual(plain(v.servingFigures({ calories_per_serving: 365 })), []);
  assert.deepEqual(plain(v.servingFigures(null)), []);
  assert.deepEqual(plain(v.servingFigures({ protein_per_serving: "40" })), []);
});

test("each serving line is the name and the amount as the formatter words it", { skip: !present }, () => {
  const v = view();
  const fmt = (row) => (row.qty === null ? "?" : `${row.qty}|${row.unit}`);
  const r = { serving_items: [{ name: "鸡腿", qty: 200, unit: "g" }, { name: "裙带菜", qty: null, unit: "" }] };
  assert.deepEqual(plain(v.servingLines(r, fmt)), [["鸡腿", "200|g"], ["裙带菜", "?"]]);
  assert.deepEqual(plain(v.servingLines({}, fmt)), []);
});

test("unread parts are named, and nothing is said when all was read", { skip: !present }, () => {
  const v = view();
  assert.equal(v.unreadLine({ serving_unread: ["油 一点点", "x"] }), "Not read: 油 一点点, x");
  assert.equal(v.unreadLine({ serving_unread: [] }), "");
  assert.equal(v.unreadLine({}), "");
});
