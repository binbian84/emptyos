import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import { test } from "node:test";

const page = readFileSync(new URL("../../apps/public/standard/vlog/pages/index.html", import.meta.url), "utf8");
const search = page.slice(page.indexOf("var _searchT"), page.indexOf("// ── Detail ──"));

test("an older search failure cannot replace the newer result status", async () => {
  const input = {value: "old"};
  const status = {textContent: ""};
  const day = {date: "2026-01-02"};
  const rendered = [];
  let fail;
  const slow = new Promise((_, reject) => { fail = reject; });
  const context = vm.createContext({
    document: {getElementById: id => id === "search" ? input : status},
    EOS: {api: url => url.endsWith("old") ? slow : Promise.resolve({results: [{date: day.date}]})},
    STATE: {days: [day]}, renderGrid: rows => rendered.push(rows),
  });
  const first = vm.runInContext(search + '\nrunSearch("old")', context);
  input.value = "fresh";
  await vm.runInContext('runSearch("fresh")', context);
  fail(new Error("The older request timed out"));
  await first;
  assert.equal(status.textContent, "1 match");
  assert.equal(rendered.length, 1);
  assert.equal(rendered[0][0], day);
});

test("a legacy day still shows its transcript after the media is gone", () => {
  const clipRenderer = page.slice(page.indexOf("function showClip("), page.indexOf("function renderMoods("));
  const text = {};
  const day = {date: "2026-01-01", clips: [], transcript: "Legacy source phrase"};
  const context = {
    STATE: {detail: day}, _route: {current: () => day.date}, renderClipTabs() {},
    document: {getElementById: id => id === "transcript" ? text : {removeAttribute() {}, load() {}}},
  };
  vm.runInNewContext(clipRenderer + "\nshowClip(0);", context);
  assert.equal(text.textContent, "Day transcript\nLegacy source phrase");
});
