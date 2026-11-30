// Journal's day list: an entry's Markdown links render as links through the
// shared rule (EOS.safeHref); everything else stays escaped text. The renderer
// is the page's own renderTodayEntries, sliced from index.html and run with
// the shipped journal-links.js and eos.js.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { loadStatic, REPO_ROOT } from "./shim.mjs";

const TAB = String.fromCharCode(9);

function load() {
  const w = loadStatic(["emptyos/web/static/eos.js", "apps/public/standard/journal/pages/journal-links.js"], {
    localStorage: { getItem: () => null, setItem: () => {}, removeItem: () => {} },
    setTimeout: () => 0,
    setInterval: () => 0,
  });
  assert.equal(typeof w.journalTextHtml, "function");
  assert.equal(typeof w.EOS.safeHref, "function");
  return w;
}

test("a link to the meal's record renders as a link that opens Nutrition", () => {
  const { journalTextHtml } = load();
  assert.equal(journalTextHtml("Ate [zero](/nutrition/#f5d57d18) at lunch"),
    'Ate <a href="/nutrition/#f5d57d18">zero</a> at lunch');
});

test("text around and inside a link is escaped", () => {
  const { journalTextHtml } = load();
  assert.equal(journalTextHtml("<b> [a<i>](/x?a=1&b=2) & done"),
    '&lt;b&gt; <a href="/x?a=1&amp;b=2">a&lt;i&gt;</a> &amp; done');
});

test("another site opens in a new tab; several links in one entry all render", () => {
  const { journalTextHtml } = load();
  assert.equal(journalTextHtml("[a](/one) then [b](https://example.com/two)"),
    '<a href="/one">a</a> then <a href="https://example.com/two" target="_blank" rel="noopener noreferrer">b</a>');
});

test("an address the shared rule refuses stays as the characters written", () => {
  const { journalTextHtml } = load();
  for (const href of ["javascript:alert(1)", "//evil.example/", "/" + TAB + "/evil.example", "data:text/html,x"]) {
    const html = journalTextHtml(`see [x](${href}) here`);
    assert.doesNotMatch(html, /<a /, JSON.stringify(href));
    assert.match(html, /^see \[x\]\(/, JSON.stringify(href));
  }
});

test("an image and plain brackets are not links", () => {
  const { journalTextHtml } = load();
  assert.equal(journalTextHtml("![pic](/a.png) and [note] (x)"), "![pic](/a.png) and [note] (x)");
  assert.equal(journalTextHtml(null), "");
});

test("the day list renders each entry through journalTextHtml", () => {
  const w = load();
  const page = fs.readFileSync(path.join(REPO_ROOT, "apps/public/standard/journal/pages/index.html"), "utf8");
  const start = page.indexOf("function renderTodayEntries(");
  const end = page.indexOf("function renderRecentEntries(");
  assert.ok(start > 0 && end > start, "renderTodayEntries found");
  const list = { innerHTML: "" };
  w.document.getElementById = (id) => (id === "today-entries" ? list : null);
  vm.runInContext(page.slice(start, end), w);
  w.renderTodayEntries([{ time: "12:30", emoji: "🙂", text: "Ate [zero](/nutrition/#f5d57d18)" },
                        { time: "13:00", emoji: "", text: "[bad](javascript:alert(1))" }]);
  assert.match(list.innerHTML, /<span class="te-text eos-personal">Ate <a href="\/nutrition\/#f5d57d18">zero<\/a><\/span>/);
  assert.match(list.innerHTML, /<span class="te-text eos-personal">\[bad\]\(javascript:alert\(1\)\)<\/span>/);
});

test("the links found match the shared fixture (the same cases parser.py runs)", () => {
  const { journalTextHtml } = load();
  const { cases } = JSON.parse(fs.readFileSync(path.join(REPO_ROOT, "tests/fixtures/journal_markdown_links.json"), "utf8"));
  for (const c of cases) {
    const html = journalTextHtml(c.text);
    const found = [...html.matchAll(/<a href="([^"]*)"[^>]*>([^<]*)<\/a>/g)].map((m) => [m[2], m[1]]);
    const want = c.links.map(([label, href]) => [label, href.replace(/&/g, "&amp;")]);
    assert.deepEqual(found, want, JSON.stringify(c.text));
  }
});

test("a relative address that would open nothing from /journal/ stays text", () => {
  const { journalTextHtml } = load();
  for (const href of ["notes.md", "./x", "?q=1", "#x"]) {
    assert.doesNotMatch(journalTextHtml(`[a](${href})`), /<a /, href);
  }
});

test("snippets show a link as its label, like the Recent preview", () => {
  const { journalPlainText } = load();
  assert.equal(journalPlainText("x".repeat(110) + " [zero](/nutrition/#f5d57d18)  after", 120),
    ("x".repeat(110) + " zero after").slice(0, 120));
  const page = fs.readFileSync(path.join(REPO_ROOT, "apps/public/standard/journal/pages/index.html"), "utf8");
  for (const use of ["journalPlainText(h.text, 120)", "journalPlainText(first.text, 120)"]) {
    assert.equal(page.split(use).length - 1, 1, use);
  }
});

test("the page defines renderTodayEntries once, so the tested one is the one that runs", () => {
  const page = fs.readFileSync(path.join(REPO_ROOT, "apps/public/standard/journal/pages/index.html"), "utf8");
  assert.equal(page.split("function renderTodayEntries(").length - 1, 1);
});

test("a pasted run of brackets costs milliseconds, not seconds", () => {
  const { journalTextHtml } = load();
  const start = Date.now();
  journalTextHtml("[".repeat(100000));
  assert.ok(Date.now() - start < 2000);  // unbounded it took 3 s
});
