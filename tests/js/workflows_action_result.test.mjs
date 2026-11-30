import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import { test } from "node:test";
import { eosLinkRules } from "./shim.mjs";

const EOS = eosLinkRules();  // currentLink asks the real same-site rule
const page = readFileSync(new URL("../../apps/public/labs/workflows/pages/index.html", import.meta.url), "utf8");
const renderer = page.slice(page.indexOf("function showGate("), page.indexOf("// ── visual editor"));

// Each result block holds a <pre> and a "Check current" line with one <a>.
function element() {
  const attrs = new Map();
  return {
    style: {}, hidden: false, textContent: "", innerHTML: "",
    setAttribute(k, v) { attrs.set(k, String(v)); },
    removeAttribute(k) { attrs.delete(k); },
    getAttribute(k) { return attrs.has(k) ? attrs.get(k) : null; },
  };
}
function harness(state) {
  const fields = new Map();
  function field(id) {
    if (!fields.has(id)) {
      const block = element();
      const pre = element();
      const current = element();
      const anchor = element();
      current.querySelector = (sel) => (sel === "a" ? anchor : null);
      block.querySelector = (sel) => ({pre, ".action-current": current}[sel] || null);
      block.parts = {pre, current, anchor};
      fields.set(id, block);
    }
    return fields.get(id);
  }
  // A real escaper, so a sink that forgets esc() is caught (String would hide it).
  const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]));
  const context = vm.createContext({
    document: {getElementById: field}, nodeById: () => ({}), esc, state, EOS,
  });
  vm.runInContext(renderer, context);
  return {field, run: (code) => vm.runInContext(code, context)};
}

test("an unconfirmed action result is visible at review and at the end of the run", () => {
  const state = {
    current: "review", history: ["log", "review"],
    last_result: {log_id: "fixture-id", pantry_update: {status: "unconfirmed"}},
  };
  const {field, run} = harness(state);
  run("showGate(state); showDone(state);");
  for (const id of ["gate-result", "done-result"]) {
    assert.equal(field(id).hidden, false);
    assert.deepEqual(JSON.parse(field(id).parts.pre.textContent), state.last_result);
  }
  assert.match(field("done-body").innerHTML, /Reached/);
  assert.doesNotMatch(field("done-body").innerHTML, /✅|after a refusal/);

  state.last_result = {};
  run("showDone(state)");
  assert.equal(field("done-result").hidden, true);
  assert.equal(field("done-result").parts.pre.textContent, "");

  state.last_result = {ok: false, error: "Could not apply this action"};
  run("showDone(state)");
  assert.match(field("done-body").innerHTML, /after a refusal/);
  assert.match(field("done-result").parts.pre.textContent, /Could not apply this action/);
});

test("a result that names its record gets a link to the record as it is now", () => {
  const state = {
    current: "done", history: ["log", "done"],
    last_result: {log_id: "f5d57d18", pantry_update: {status: "recorded"},
                  link: {text: "Pantry receipt", href: "/nutrition/#f5d57d18"}},
  };
  const {field, run} = harness(state);
  run("showGate(state); showDone(state);");
  for (const id of ["gate-result", "done-result"]) {
    const {current, anchor} = field(id).parts;
    assert.equal(current.hidden, false, id);
    assert.equal(anchor.textContent, "Pantry receipt");
    assert.equal(anchor.getAttribute("href"), "/nutrition/#f5d57d18");
  }

  // A later run with no link must not keep the previous run's door open.
  state.last_result = {ok: true};
  run("showDone(state)");
  const {current, anchor} = field("done-result").parts;
  assert.equal(current.hidden, true);
  assert.equal(anchor.textContent, "");
  assert.equal(anchor.getAttribute("href"), null);
});

test("only a same-site path becomes a link", () => {
  for (const href of ["https://example.com/x", "//example.com/x", "/\\example.com", "javascript:alert(1)", "nutrition/#x", "",
                      "/\t/example.com", "/\n/example.com", "/nutrition/#a b", "/"]) {
    const state = {current: "done", history: [], last_result: {link: {text: "Open", href}}};
    const {field, run} = harness(state);
    run("showDone(state)");
    assert.equal(field("done-result").parts.current.hidden, true, href);
    assert.equal(field("done-result").parts.anchor.getAttribute("href"), null, href);
  }
});

test("a link with no visible text is not shown", () => {
  for (const text of ["", "   ", 7, null]) {
    const state = {current: "done", history: [], last_result: {link: {text, href: "/nutrition/#x"}}};
    const {field, run} = harness(state);
    run("showDone(state)");
    assert.equal(field("done-result").parts.current.hidden, true, String(text));
  }
});

test("the review card shows an unconfirmed effect above the result", () => {
  const state = {current: "review", history: ["log", "review"],
                 last_result: {unconfirmed: "Pantry deduction could not be confirmed."}};
  const {field, run} = harness(state);
  run("showGate(state)");
  assert.equal(field("gate-unconfirmed").hidden, false);
  assert.equal(field("gate-unconfirmed").textContent, "⚠ Pantry deduction could not be confirmed.");

  // The next review step without the field clears it.
  state.last_result = {ok: true};
  run("showGate(state)");
  assert.equal(field("gate-unconfirmed").hidden, true);
  assert.equal(field("gate-unconfirmed").textContent, "");
});

test("the unconfirmed sentence is escaped in the end card heading", () => {
  const state = {current: "done", history: [], last_result: {unconfirmed: '<img src=x onerror="x()">'}};
  const {field, run} = harness(state);
  run("showDone(state)");
  assert.match(field("done-body").innerHTML, /&lt;img src=x onerror=&quot;x\(\)&quot;&gt;/);
  assert.doesNotMatch(field("done-body").innerHTML, /<img/);
});

test("an unconfirmed effect is named in the heading, and a refusal still wins", () => {
  const state = {
    current: "done", history: ["log", "done"],
    last_result: {pantry_update: {status: "unconfirmed"}, unconfirmed: "Pantry deduction could not be confirmed."},
  };
  const {field, run} = harness(state);
  run("showDone(state)");
  assert.match(field("done-body").innerHTML, /^⚠ Reached <b>done<\/b>\. Pantry deduction could not be confirmed\. /);

  state.last_result = {unconfirmed: "   "};
  run("showDone(state)");
  assert.match(field("done-body").innerHTML, /^Reached <b>done<\/b>\. /);

  state.last_result = {error: "Refused", unconfirmed: "Pantry deduction could not be confirmed."};
  run("showDone(state)");
  assert.match(field("done-body").innerHTML, /after a refusal/);
  assert.doesNotMatch(field("done-body").innerHTML, /could not be confirmed/);
});
