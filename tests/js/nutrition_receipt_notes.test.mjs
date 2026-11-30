// Nutrition's meal receipt shows the notes that link to the meal ("Mentioned
// in: …"), asked of Notebook. The receipt code is sliced from the shipped page
// and run with a fake element. apps/personal is gitignored, so this skips in a
// clone without it.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { REPO_ROOT } from "./shim.mjs";

const PAGE = path.join(REPO_ROOT, "apps/personal/nutrition/pages/index.html");
const skip = !fs.existsSync(PAGE) && "apps/personal/nutrition is gitignored";

function textNode(s) { return { textContent: s }; }

function fakeLine() {
  const el = { hidden: true, children: [] };
  Object.defineProperty(el, "textContent", {
    get() { return this.children.map((c) => c.textContent).join(""); },
    set(v) { this.children = v ? [textNode(v)] : []; },
  });
  el.appendChild = (c) => { el.children.push(c); };
  return el;
}

function receipt(answer) {
  const src = fs.readFileSync(PAGE, "utf8");
  const slice = (from, to) => {
    const a = src.indexOf(from), b = src.indexOf(to);
    assert.ok(a > 0 && b > a, from);
    return src.slice(a, b);
  };
  const line = fakeLine();
  const asked = [];
  const ctx = vm.createContext({
    BASE: "/nutrition",
    receiptRequest: 0,
    receiptLookup: {},
    receiptIdInput: {},
    receiptRoute: { set() {} },
    showPantryReceipt() {},
    document: {
      getElementById: (id) => (id === "pantry-receipt-notes" ? line : null),
      createTextNode: textNode,
      createElement: () => ({}),
    },
    EOS: {
      fileName: (p) => p.split("/").pop().replace(/\.md$/, ""),
      apiFetch: () => new Promise(() => {}),
      apiSafe: async (url) => { asked.push(url); return answer; },
    },
  });
  vm.runInContext(slice("function loadPantryReceipt(", "function openPantryReceipt(")
    + slice("function showLoggedPantryReceipt(", "// -- Smart Add --"), ctx);
  return { ctx, line, asked };
}

const settle = () => new Promise((r) => setImmediate(r));

test("the receipt lists the notes that link to the meal", { skip }, async () => {
  const { ctx, line, asked } = receipt({ notes: ["00_Inbox/t3.md", "50_Journal/2026/2026-11-28.md"], truncated: false });
  ctx.loadPantryReceipt("f5d57d18");
  await settle();
  assert.deepEqual(asked, ["/notebook/api/record-notes?href=" + encodeURIComponent("/nutrition/#f5d57d18")]);
  assert.equal(line.hidden, false);
  assert.equal(line.textContent, "Mentioned in: t3, 2026-11-28");
  assert.equal(line.children[1].href, "/notebook/#" + encodeURIComponent("00_Inbox/t3.md"));
});

test("a capped answer says there are more", { skip }, async () => {
  const { ctx, line } = receipt({ notes: ["a.md"], truncated: true });
  ctx.loadPantryReceipt("f5d57d18");
  await settle();
  assert.equal(line.textContent, "Mentioned in: a, and more");
});

test("a search that could not run says so; Notebook absent leaves the line out", { skip }, async () => {
  const failed = receipt({ error: "the vault search could not run (x)", unavailable: true });
  failed.ctx.loadPantryReceipt("f5d57d18");
  await settle();
  assert.equal(failed.line.hidden, false);
  assert.equal(failed.line.textContent, "Mentioned in: could not search the notes.");

  const absent = receipt({ error: "Not Found" });
  absent.ctx.loadPantryReceipt("f5d57d18");
  await settle();
  assert.equal(absent.line.hidden, true);
});

test("a newly logged meal does not keep the previous meal's notes", { skip }, async () => {
  const { ctx, line } = receipt({ notes: ["00_Inbox/t3.md"] });
  ctx.loadPantryReceipt("aaaa1111");
  await settle();
  assert.equal(line.hidden, false);
  ctx.showLoggedPantryReceipt({ log_id: "bbbb2222", pantry_update: {} });
  assert.equal(line.hidden, true);
  assert.equal(line.textContent, "");
});
