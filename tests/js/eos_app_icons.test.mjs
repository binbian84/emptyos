import { test } from "node:test";
import assert from "node:assert/strict";
import { loadStatic } from "./shim.mjs";

const EOS_JS = "emptyos/web/static/eos.js";

function loadEOS() {
  return loadStatic(EOS_JS, {
    localStorage: { getItem: () => null, setItem: () => {}, removeItem: () => {} },
    setTimeout: () => 0,
    setInterval: () => 0,
  }).EOS;
}

test("approved app ids may contain underscores", () => {
  const EOS = loadEOS();
  EOS.registerAppIconIds(["agent_fleet"]);
  assert.match(EOS.appIcon("agent_fleet", "🧪"), /#app-agent_fleet-ink/);
});

test("only registered ids produce references to the app sprite", () => {
  const EOS = loadEOS();
  EOS.registerAppIconIds(["../unknown", "_leading"]);
  for (const id of ["../unknown", "_leading", "constructor", "toString", "__proto__"]) {
    assert.match(EOS.appIcon(id, "🧪"), /eos-app-icon-fallback/);
  }
});
