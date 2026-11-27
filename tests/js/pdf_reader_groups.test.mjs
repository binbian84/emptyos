/* pdf-reader — the home list grouped by vault folder (pages/home-groups.js).
 *
 * Pins how PDFs are filed (top folder, then the folder below it), the labels,
 * the counts and the order. Rendering and collapsing are covered by
 * tests/test_sys_pdf_reader.py.
 */
import { test } from "node:test";
import assert from "node:assert/strict";
import { loadStatic } from "./shim.mjs";

const G = loadStatic("apps/public/standard/pdf-reader/pages/home-groups.js").PDFR_GROUPS;
const pdf = (path) => ({ path });
// values built inside the sandbox carry its Array prototype, which assert/strict
// compares: hand them over as plain data (tests/js rule, test-authoring.md)
const plain = (v) => JSON.parse(JSON.stringify(v));
const shape = (groups) => plain(groups.map((g) => [g.label, g.count, g.subs.map((s) => [s.label, s.count, s.items.map((p) => p.path)])]));

test("the surface under test actually loaded", () => {
  assert.equal(typeof G.group, "function");
  assert.equal(typeof G.folderLabel, "function");
});

test("folder labels drop the vault's ordering prefix, nothing else", () => {
  assert.equal(G.folderLabel("10_Projects"), "Projects");
  assert.equal(G.folderLabel("99_Attachments"), "Attachments");
  assert.equal(G.folderLabel("00 Inbox"), "Inbox");
  assert.equal(G.folderLabel("Career"), "Career");
  assert.equal(G.folderLabel("2024-reports"), "2024-reports");   // a year is part of the name
  assert.equal(G.folderLabel("2023 Tax"), "2023 Tax");
  assert.equal(G.folderLabel("_claude"), "_claude");
  assert.equal(G.folderLabel("42_"), "42_");           // only a prefix: keep it
  assert.equal(G.folderLabel(""), "Vault root");
});

test("filed by top folder, then the folder below; counts add up", () => {
  const groups = G.group([
    pdf("20_Areas/Career/cv.pdf"), pdf("10_Projects/b/x.pdf"), pdf("20_Areas/Finances/tax.pdf"),
    pdf("10_Projects/a/y.pdf"), pdf("20_Areas/Career/sub/deep.pdf"), pdf("10_Projects/top.pdf"),
  ]);
  assert.deepEqual(shape(groups), [
    ["Projects", 3, [["(this folder)", 1, ["10_Projects/top.pdf"]], ["a", 1, ["10_Projects/a/y.pdf"]], ["b", 1, ["10_Projects/b/x.pdf"]]]],
    ["Areas", 3, [["Career", 2, ["20_Areas/Career/cv.pdf", "20_Areas/Career/sub/deep.pdf"]], ["Finances", 1, ["20_Areas/Finances/tax.pdf"]]]],
  ]);
});

test("keys are unique and say where the folder is", () => {
  const groups = G.group([pdf("A/x/1.pdf"), pdf("B/x/2.pdf"), pdf("A/3.pdf")]);
  const keys = groups.flatMap((g) => [g.key, ...g.subs.map((s) => s.key)]);
  assert.deepEqual(plain(keys), ["A", "A/", "A/x", "B", "B/x"]);
});

test("the vault root comes last; names sort without regard to case", () => {
  const groups = G.group([pdf("root.pdf"), pdf("beta/1.pdf"), pdf("Alpha/2.pdf"), pdf("10_P/3.pdf")]);
  assert.deepEqual(plain(groups.map((g) => g.label)), ["P", "Alpha", "beta", "Vault root"]);
  assert.deepEqual(shape(groups).at(-1), ["Vault root", 1, [["(this folder)", 1, ["root.pdf"]]]]);
});

test("items keep the order they came in (the list arrives newest first)", () => {
  const groups = G.group([pdf("A/x/new.pdf"), pdf("A/x/old.pdf")]);
  assert.deepEqual(plain(groups[0].subs[0].items.map((p) => p.path)), ["A/x/new.pdf", "A/x/old.pdf"]);
});

test("nothing in, nothing out", () => {
  assert.deepEqual(Array.from(G.group([])), []);
  assert.deepEqual(Array.from(G.group(null)), []);
});

test("a real folder named like the built-in group stays apart from it", () => {
  const groups = G.group([pdf("A/top.pdf"), pdf("A/Top level/x.pdf")]);
  assert.deepEqual(shape(groups), [["A", 2, [["(this folder)", 1, ["A/top.pdf"]], ["Top level", 1, ["A/Top level/x.pdf"]]]]]);
});
