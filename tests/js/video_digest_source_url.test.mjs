/* Listen's caption links and the server-built ones must be the same link.
 *
 * tests/fixtures/transcript_source_urls.json holds the expected link for each
 * case, measured from Listen's own transcriptFragment. This test holds Listen
 * to it; tests/test_unit_video_digest_source_url.py holds the Python builder
 * (video-digest shared.transcript_source_url, used by global Search) to the
 * same file. A change to either side alone turns one of the two red.
 */

import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";
import { test } from "node:test";
import { loadStatic } from "./shim.mjs";

const script = fs.readFileSync(
  new URL("../../apps/public/standard/video-digest/pages/listen.js", import.meta.url), "utf8");
const cases = JSON.parse(fs.readFileSync(
  new URL("../fixtures/transcript_source_urls.json", import.meta.url), "utf8"));

function listen() {
  const noop = () => {};
  const element = () => ({classList: {add: noop, remove: noop}, dataset: {}, style: {},
    addEventListener: noop, querySelectorAll: () => [], querySelector: () => null});
  const document = {body: element(), getElementById: element, createElement: element,
    querySelector: () => null, addEventListener: noop, removeEventListener: noop};
  const window = {location: {hash: "", search: ""}, addEventListener: noop, removeEventListener: noop, document};
  const context = vm.createContext({window, document, URLSearchParams, URL,
    localStorage: {getItem: () => null, setItem: noop}, setTimeout, clearTimeout, setInterval, clearInterval});
  vm.runInContext(script, context);
  return window.VL;
}

test("the fixture covers the cases that differ between the two languages", () => {
  assert.ok(cases.length >= 6);
  assert.ok(cases.some((c) => c.expected === null), "a caption with no link");
  assert.ok(cases.some((c) => /[\u{10000}-\u{10FFFF}]/u.test(c.line.text)), "a surrogate pair");
  assert.ok(cases.some((c) => Number.isInteger(c.line.start)), "an integral start");
});

test("Search shows a caption's time exactly as Listen does", () => {
  const VL = listen();
  const SR = loadStatic("apps/public/core/search/pages/search-results.js").SearchResults;
  assert.equal(typeof VL.transcriptTime, "function");
  assert.equal(typeof SR.clock, "function");
  for (const t of [0, 12.375, 48, 59.999, 60, 125.5, 3599.25, 3600, 0.00005, 1e-7]) {
    assert.equal(SR.clock(t), VL.transcriptTime(t), String(t));
  }
});

test("Listen builds exactly the fixture's links", () => {
  const VL = listen();
  assert.equal(typeof VL.transcriptFragment, "function");
  for (const c of cases) {
    const fragment = VL.transcriptFragment(c.digest_path, c.video_id, c.line, c.index);
    assert.equal(fragment ? fragment.source_url : null, c.expected, c.name);
  }
});
