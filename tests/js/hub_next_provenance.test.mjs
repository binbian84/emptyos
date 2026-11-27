/* The Next-move card's provenance chip lives in the shared
 * /static/eos-hub-renderers.js (moved there 2026-10-03 so portal and the hub
 * paint one lane). scripts/check_ai_native.py scans only an app's own
 * directory, so it cannot see this chip; this test is its pin. (The scanner
 * still pins hub's other chip, the app chooser's, in hub.js.)
 */

import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { loadStatic, makeWindow, REPO_ROOT } from "./shim.mjs";

const comps = loadStatic("emptyos/web/static/eos-components.js");
const esc = (s) => s == null ? "" : String(s).replace(/[&<>"']/g,
  (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const calls = [];
const EOS_UI = { provenance: (o) => { calls.push(o); return `<chip ${o.mode}/${o.provider}/${o.model}>`; } };
const inert = () => new Proxy({}, { get: () => () => ({}) });
const win = makeWindow({ esc, escAttr: comps.EOS_UI.escAttr, EOS_UI, EOS: inert(), URLSearchParams });
vm.createContext(win);
vm.runInContext(fs.readFileSync(path.join(REPO_ROOT, "emptyos/web/static/eos-hub-renderers.js"), "utf8"), win,
  { filename: "eos-hub-renderers.js" });
const R = win.EOS_HUB_RENDERERS;

const el = () => ({ innerHTML: "", querySelectorAll: () => [], querySelector: () => null });
const move = (extra) => ({ next_move: { title: "Close the day", action_href: "/task/", ...extra } });

test("bundle loaded with the next lane", () => {
  assert.equal(typeof R.lanes.next, "function");
});

test("an AI-written move carries the provenance chip naming the model", () => {
  calls.length = 0;
  const e = el();
  R.lanes.next(e, move({ source: "aura", provenance: { mode: "local", provider: "ollama", model: "qwen3" } }));
  assert.match(e.innerHTML, /hub-next-prov"><chip local\/ollama\/qwen3>/);
  assert.equal(calls.length, 1);
});

test("the deterministic template move carries no chip", () => {
  calls.length = 0;
  const e = el();
  // Provenance present on purpose: the guard is the source, not its absence.
  R.lanes.next(e, move({ source: "template", provenance: { mode: "local", provider: "ollama", model: "qwen3" } }));
  assert.match(e.innerHTML, /hub-next-title">Close the day</);
  assert.doesNotMatch(e.innerHTML, /hub-next-prov/);
  assert.equal(calls.length, 0);
});
