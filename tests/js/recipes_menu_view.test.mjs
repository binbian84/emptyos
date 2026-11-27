// Recipes menu and shopping views — the page's DOM-free decisions
// (pages/menu-view.js). Personal app (gitignored) — skips when absent.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { loadStatic } from "./shim.mjs";

const REL = "apps/personal/recipes/pages/menu-view.js";
const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..");
const present = fs.existsSync(path.join(ROOT, REL));
const view = () => loadStatic(REL, { Date: globalThis.Date }).MenuView;
const plain = (x) => JSON.parse(JSON.stringify(x));
const fmt = (row) => `${row.qty}|${row.unit}`;

test("the helper file loads its one global", { skip: !present }, () => {
  const v = view();
  for (const name of ["days", "today", "grid", "shoppingGroups"]) assert.equal(typeof v[name], "function", name);
  assert.deepEqual(plain(v.MEALS), ["breakfast", "lunch", "snack", "dinner"]);
});

test("days run one per day, across a month end and a daylight-saving change", { skip: !present }, () => {
  const v = view();
  assert.deepEqual(plain(v.days("2026-11-29", 3)), ["2026-11-29", "2026-11-30", "2026-12-01"]);
  // Sydney's clocks go forward on 2026-10-04.
  assert.deepEqual(plain(v.days("2026-10-03", 3)), ["2026-10-03", "2026-10-04", "2026-10-05"]);
  assert.deepEqual(plain(v.days("2026-11-23", 0)), []);
});

test("today is the viewer's own calendar day", { skip: !present }, () => {
  const v = view();
  assert.equal(v.today(new Date(2026, 10, 23, 23, 59)), "2026-11-23");
  assert.equal(v.today(new Date(2026, 0, 5, 0, 1)), "2026-01-05");
});

test("the grid puts each entry in its day and meal, with servings when not one", { skip: !present }, () => {
  const v = view();
  const rows = v.grid([
    { date: "2026-11-24", meal: "lunch", label: "烤箱蔬菜鸡腿", servings: 1 },
    { date: "2026-11-24", meal: "lunch", label: "米饭 150g", servings: 1 },
    { date: "2026-11-24", meal: "dinner", label: "青椒炒牛肉", servings: 2 },
    { date: "2026-11-30", meal: "lunch", label: "outside the range", servings: 1 },
    { date: "2026-11-24", meal: "brunch", label: "unknown meal", servings: 1 },
  ], ["2026-11-24", "2026-11-25"]);
  assert.deepEqual(plain(rows), [
    { day: "2026-11-24", meals: { breakfast: [], lunch: ["烤箱蔬菜鸡腿", "米饭 150g"], snack: [], dinner: ["青椒炒牛肉 ×2"] } },
    { day: "2026-11-25", meals: { breakfast: [], lunch: [], snack: [], dinner: [] } },
  ]);
});

test("the shopping list leaves out what is covered and says what is at home", { skip: !present }, () => {
  const v = view();
  const groups = v.shoppingGroups([
    { name: "瘦牛肉", unit: "g", need: 300, have: 100, buy: 200, section: "肉蛋海鲜", at_home_uncounted: false, at_home_other_units: [], near: [] },
    { name: "鸡腿", unit: "g", need: 200, have: 0, buy: 200, section: "肉蛋海鲜", at_home_uncounted: false, at_home_other_units: [], near: ["鸡腿肉"] },
    { name: "青椒", unit: "g", need: 200, have: 500, buy: 0, section: "蔬菜水果", at_home_uncounted: false, at_home_other_units: [], near: [] },
    { name: "味噌", unit: "", need: null, have: 0, buy: null, section: "调料", at_home_uncounted: true, at_home_other_units: [], near: [] },
    { name: "鸡蛋", unit: "个", need: 4, have: 0, buy: 4, section: "肉蛋海鲜", at_home_uncounted: false, at_home_other_units: [[300, "g"]], near: [] },
  ], fmt);
  assert.deepEqual(plain(groups), [
    { section: "肉蛋海鲜", rows: [
      { name: "瘦牛肉", amount: "200|g", notes: ["need 300|g, 100|g at home"] },
      { name: "鸡腿", amount: "200|g", notes: ["close at home: 鸡腿肉"] },
      { name: "鸡蛋", amount: "4|个", notes: ["300|g at home"] },
    ] },
    { section: "调料", rows: [{ name: "味噌", amount: "amount not written", notes: ["some at home, not counted"] }] },
  ]);
  assert.deepEqual(plain(v.shoppingGroups([], fmt)), []);
  assert.deepEqual(plain(v.shoppingGroups(null, fmt)), []);
});

test("a meal goes back into the form as text the server reads", { skip: !present }, () => {
  const v = view();
  const f = (labels) => { const r = v.formFromLabels(labels); return { text: r.text, servings: r.servings, missing: Array.from(r.missing) }; };
  assert.deepEqual(f(["青椒炒牛肉 ×2"]), { text: "青椒炒牛肉 2份", servings: 1, missing: [] });
  // Food carries no count of its own: its amount already holds the servings.
  assert.deepEqual(f(["烤箱蔬菜鸡腿 ×3", "米饭 300g"]), { text: "烤箱蔬菜鸡腿 3份, 米饭 300g", servings: 1, missing: [] });
  assert.deepEqual(f(["青椒炒牛肉 ×0.5"]), { text: "青椒炒牛肉 0.5份", servings: 1, missing: [] });
  // A recipe no longer saved is left out, with or without a count, and named.
  assert.deepEqual(f(["旧菜（找不到）", "米饭 300g", "另一道（找不到） ×2"]),
    { text: "米饭 300g", servings: 1, missing: ["旧菜", "另一道"] });
  assert.deepEqual(f(["x×2 dish"]), { text: "x×2 dish", servings: 1, missing: [] });
  assert.deepEqual(f([]), { text: "", servings: 1, missing: [] });
});
