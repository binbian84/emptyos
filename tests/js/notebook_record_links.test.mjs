// Notebook's "Links to" panel lists a note's links to app records (a logged
// meal: "nutrition: f5d57d18") beside its note links. The item renderer is
// sliced from the shipped notebook.js and run with the real link rule.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { eosLinkRules, loadStatic, REPO_ROOT } from "./shim.mjs";

const SRC = fs.readFileSync(path.join(REPO_ROOT, "apps/public/standard/notebook/pages/notebook.js"), "utf8");

function nbRecordItem() {
  const { EOS_UI } = loadStatic("emptyos/web/static/eos-components.js");
  const start = SRC.indexOf("function nbRecordItem(");
  const end = SRC.indexOf("function nbRenderLinks(");
  assert.ok(start > 0 && end > start, "nbRecordItem found");
  const ctx = vm.createContext({
    EOS: eosLinkRules(),
    nbEsc: (s) => EOS_UI.esc(s == null ? "" : String(s)),
    nbAttr: (s) => EOS_UI.escAttr(s),
  });
  vm.runInContext(SRC.slice(start, end), ctx);
  return ctx.nbRecordItem;
}

test("a record link renders as an item that opens the record in its app", () => {
  const item = nbRecordItem();
  assert.equal(item({ app: "nutrition", id: "f5d57d18", href: "/nutrition/#f5d57d18" }),
    '<li><a class="nb-item" href="/nutrition/#f5d57d18"><span class="nb-name" title="/nutrition/#f5d57d18">nutrition: f5d57d18</span></a></li>');
});

test("an address that is not a path on this site renders nothing", () => {
  const item = nbRecordItem();
  for (const href of ["javascript:alert(1)", "//evil.example/", "https://example.com/"]) {
    assert.equal(item({ app: "x", id: "y", href }), "", href);
  }
});

// The panel code from nbRecordItem through nbLoadLinks, run against two fake
// list elements and a fake fetch: the outgoing answer's records land in the
// "Links to" list after its note links.
function linksPanel(answer) {
  const { EOS_UI } = loadStatic("emptyos/web/static/eos-components.js");
  const start = SRC.indexOf("function nbRecordItem(");
  const end = SRC.indexOf("async function nbLoadBacklinks(");
  assert.ok(start > 0 && end > start, "panel code found");
  const els = { "nb-backlinks": { innerHTML: "" }, "nb-outgoing": { innerHTML: "" } };
  const ctx = vm.createContext({
    EOS: { ...eosLinkRules(), apiSafe: async () => answer },
    NB: { path: "00_Inbox/t3.md", blSeq: 0, links: {} },
    document: { getElementById: (id) => els[id] },
    clearTimeout: () => {},
    nbEsc: (s) => EOS_UI.esc(s == null ? "" : String(s)),
    nbAttr: (s) => EOS_UI.escAttr(s),
    nbKey: (s) => s,
    nbLinkItem: (p) => "<li>note " + p + "</li>",
    nbLoadBacklinks: () => {},
  });
  vm.runInContext(SRC.slice(start, end), ctx);
  return { ctx, els };
}

test("the panel adds the outgoing answer's records after the note links", async () => {
  const { ctx, els } = linksPanel({
    links: [{ target: "Other", paths: ["Other.md"] }],
    records: [{ app: "nutrition", id: "f5d57d18", href: "/nutrition/#f5d57d18" }],
  });
  await ctx.nbLoadLinks("00_Inbox/t3.md");
  const html = els["nb-outgoing"].innerHTML;
  assert.ok(html.startsWith("<li>note Other.md</li>"), html);
  assert.ok(html.includes('href="/nutrition/#f5d57d18"') && html.includes("nutrition: f5d57d18"), html);
});

test("a note with only record links is not reported as having no links", async () => {
  const { ctx, els } = linksPanel({
    links: [], records: [{ app: "nutrition", id: "f5d57d18", href: "/nutrition/#f5d57d18" }],
  });
  await ctx.nbLoadLinks("00_Inbox/t3.md");
  assert.ok(!els["nb-outgoing"].innerHTML.includes("No links."), els["nb-outgoing"].innerHTML);
});
