// Recipes pantry view — the page's DOM-free decisions (pages/pantry-view.js):
// how an amount is shown, which view a URL asks for, and what stays in the
// text box after a write. Personal app (gitignored) — skips when absent.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { loadStatic } from "./shim.mjs";

const REL = "apps/personal/recipes/pages/pantry-view.js";
const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..");
const present = fs.existsSync(path.join(ROOT, REL));
const view = () => loadStatic(REL, { URLSearchParams: globalThis.URLSearchParams }).PantryView;

test("the helper file loads its one global", { skip: !present }, () => {
  const v = view();
  for (const name of ["amount", "viewFromSearch", "searchForView", "textToKeep", "sorted"]) {
    assert.equal(typeof v[name], "function", name);
  }
});

// The same table as test_an_amount_is_worded_in_the_larger_unit_from_a_thousand_up
// in tests/personal/test_unit_recipes_pantry.py: the list and the server's reply
// line must show one row the same way.
test("an amount is shown as the server words it", { skip: !present }, () => {
  const v = view();
  const table = [
    [999, "g", "999 g"], [1000, "g", "1 kg"], [1500, "g", "1.5 kg"],
    [1000.7, "g", "1.0007 kg"], [999, "ml", "999 ml"], [1000, "ml", "1 L"],
    [2500, "ml", "2.5 L"], [1000, "个", "1000 个"], [0.5, "个", "0.5 个"],
    [0.3, "个", "0.3 个"], [1000000, "个", "1000000 个"],
  ];
  for (const [qty, unit, text] of table) {
    assert.equal(v.amount({ qty, unit }), text, `${qty} ${unit}`);
  }
  assert.equal(v.amount({ qty: null, unit: "" }), "amount not counted");
});

test("only ?view=pantry opens the pantry", { skip: !present }, () => {
  const v = view();
  assert.equal(v.viewFromSearch("?view=pantry"), "pantry");
  assert.equal(v.viewFromSearch("?a=1&view=pantry"), "pantry");
  assert.equal(v.viewFromSearch("?view=menu"), "menu");
  assert.equal(v.viewFromSearch("?view=shopping"), "shopping");
  for (const other of ["", "?view=recipes", "?view=", "?tab=pantry", "?view=Pantry", "?view=detail"]) {
    assert.equal(v.viewFromSearch(other), "recipes", other);
  }
});

test("switching view rewrites only the view parameter", { skip: !present }, () => {
  const v = view();
  assert.equal(v.searchForView("", "pantry"), "?view=pantry");
  assert.equal(v.searchForView("?view=pantry", "recipes"), "");
  assert.equal(v.searchForView("?debug=locate&view=pantry", "recipes"), "?debug=locate");
  assert.equal(v.searchForView("?debug=locate", "pantry"), "?debug=locate&view=pantry");
  assert.equal(v.viewFromSearch(v.searchForView("?x=1", "pantry")), "pantry");
  assert.equal(v.searchForView("?view=pantry", "shopping"), "?view=shopping");
  assert.equal(v.searchForView("?view=menu", "detail"), "");
});

test("after a write only the unread parts stay in the box", { skip: !present }, () => {
  const v = view();
  const typed = "鸡腿 600g, 600, 鸡蛋 12个";
  // Two parts were applied; sending them again would apply them twice.
  assert.equal(v.textToKeep(typed, { changed: true, unparsed: ["600"] }), "600");
  assert.equal(v.textToKeep(typed, { changed: true, unparsed: [] }), "");
  assert.equal(v.textToKeep(typed, { changed: true, unparsed: ["a 1", "b 2"] }), "a 1, b 2");
});

test("a write that applied nothing keeps everything typed", { skip: !present }, () => {
  const v = view();
  const typed = "鸡腿 600g";
  assert.equal(v.textToKeep(typed, { error: "pantry.json cannot be read" }), typed);
  assert.equal(v.textToKeep(typed, { refused: "too-long", unparsed: [] }), typed);
  assert.equal(v.textToKeep(typed, null), typed);
  // Read in full but nothing applied (a name not in the pantry, a unit it is
  // not stored in): kept, so it can be corrected.
  assert.equal(v.textToKeep(typed, { changed: false, unparsed: [] }), typed);
  assert.equal(v.textToKeep(typed, { changed: false, unparsed: ["x"] }), typed);
});

test("rows sort by name and one food's rows sit together", { skip: !present }, () => {
  const v = view();
  const rows = [
    { name: "牛奶", unit: "ml" }, { name: "鸡蛋", unit: "个" },
    { name: "milk", unit: "ml" }, { name: "鸡蛋", unit: "g" },
  ];
  const before = JSON.stringify(rows);
  const names = Array.from(v.sorted(rows), (r) => `${r.name}/${r.unit}`);
  assert.equal(names.indexOf("鸡蛋/g") + 1, names.indexOf("鸡蛋/个"));
  assert.equal(names.length, 4);
  assert.equal(JSON.stringify(rows), before, "the input is not reordered");
  assert.deepEqual(Array.from(v.sorted(null)), []);
});

test("a best-before date reads as past, due or later", { skip: !present }, () => {
  const v = view();
  const today = "2026-11-23";
  const bb = (d) => { const r = v.bestBefore({ best_before: d }, today); return [r.text, r.due, r.past]; };
  assert.deepEqual(bb("2026-11-20"), ["best before 11-20, past", true, true]);
  assert.deepEqual(bb("2026-11-23"), ["best before today", true, false]);
  assert.deepEqual(bb("2026-11-24"), ["best before 11-24 (1 day)", true, false]);
  assert.deepEqual(bb("2026-11-30"), ["best before 11-30 (7 days)", true, false]);
  assert.deepEqual(bb("2026-12-01"), ["best before 12-01", false, false]);
  // Across the turn of the year the days are counted, not the month numbers.
  assert.deepEqual(v.bestBefore({ best_before: "2027-01-02" }, "2026-12-30").text, "best before 01-02 (3 days)");
  assert.deepEqual(Object.assign({}, v.bestBefore({ name: "x" }, today)), { text: "", due: false, past: false });
});

test("the rows to eat first are past or within a week, earliest first", { skip: !present }, () => {
  const v = view();
  const rows = [
    { name: "希腊酸奶", best_before: "2026-12-16" }, { name: "菠菜", best_before: "2026-11-28" },
    { name: "米" }, { name: "旧牛奶", best_before: "2026-11-20" }, { name: "豆腐", best_before: "2026-11-28" },
  ];
  assert.deepEqual(Array.from(v.eatFirst(rows, "2026-11-23")).map((r) => r.name), ["旧牛奶", "菠菜", "豆腐"]);
  assert.deepEqual(Array.from(v.eatFirst([], "2026-11-23")), []);
  // One date: by name, whatever order they came in.
  const same = [{ name: "豆腐", best_before: "2026-11-28" }, { name: "菠菜", best_before: "2026-11-28" }];
  assert.deepEqual(Array.from(v.eatFirst(same, "2026-11-23")).map((r) => r.name), ["菠菜", "豆腐"]);
});
