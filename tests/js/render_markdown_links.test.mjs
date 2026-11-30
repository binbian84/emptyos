/* renderMarkdown's [label](address) links follow EOS.safeHref.
 *
 * A note links to this site, to a web page written out as http(s)://, or to
 * mailto:/tel:. Every other address shows its label as plain text: the vault
 * holds computer:// and sandbox: links copied from chat exports, Windows drive
 * paths, file: links and other apps' schemes, which a web page either cannot
 * open or hands to software outside the browser. Before 2026-11-29 the
 * renderer refused only javascript:, vbscript: and data:.
 */

import { test } from "node:test";
import assert from "node:assert/strict";
import { eosLinkRules, loadStatic } from "./shim.mjs";

const { safeHref } = eosLinkRules();
const EOS = {
  vaultPath: "",
  normPath: (p) => String(p || "").replace(/\\/g, "/"),
  escPath(p) { return this.normPath(p).replace(/'/g, "\\'"); },
  fileName: (p) => String(p || "").split("/").pop().replace(/\.md$/, ""),
  safeHref,
};
EOS.escPath = EOS.escPath.bind(EOS);

const EOS_UI = loadStatic("emptyos/web/static/eos-components.js", { EOS }).EOS_UI;
const render = (md) => EOS_UI.renderMarkdown(md);

// Every <a> the renderer drew, with its href and whether it opens a new tab.
function anchors(html) {
  return [...html.matchAll(/<a\b([^>]*)>([\s\S]*?)<\/a>/g)].map((m) => ({
    href: (m[1].match(/\shref="([^"]*)"/) || [])[1],
    blank: /\starget="_blank"/.test(m[1]),
    text: m[2],
  }));
}

test("the renderer and the shared rule both loaded", () => {
  assert.equal(typeof EOS_UI.renderMarkdown, "function");
  assert.equal(safeHref("https://example.com/"), "https://example.com/");
});

test("a web page written out as http(s) opens in a new tab", () => {
  for (const href of ["https://example.com/x.pdf", "http://example.com/"]) {
    const [a, ...rest] = anchors(render(`see [the page](${href}) here`));
    assert.equal(rest.length, 0);
    assert.equal(a.href, href);
    assert.equal(a.blank, true, href);
    assert.equal(a.text, "the page");
  }
});

test("an address on this site stays a link in the same tab", () => {
  for (const href of ["/nutrition/#f5d57d18", "#section", "docs/SPEC.md", "?q=1"]) {
    const [a] = anchors(render(`[here](${href})`));
    assert.ok(a, `no link for ${href}`);
    assert.equal(a.href, href);
    assert.equal(a.blank, false, href);
  }
});

test("mailto: and tel: stay links, without leaving an empty tab", () => {
  for (const href of ["mailto:a@example.com", "tel:+61200000000"]) {
    const [a] = anchors(render(`[contact](${href})`));
    assert.ok(a, `no link for ${href}`);
    assert.equal(a.href, href);
    assert.equal(a.blank, false, href);
  }
});

const REFUSED = [
  "computer:///mnt/user-data/outputs/report.md",
  "sandbox:/mnt/data/chart.png",
  "D:\\Main\\notes.md",
  "file:///C:/Users/x/a.pdf",
  "notes-app://open?vault=x",
  "evernote:///view/1/2",
  "blob:http://localhost/abc",
  "//evil.example/x",
  "javascript:alert(1)",
  "JaVaScRiPt:alert(1)",
  "data:text/html,hi",
  "vbscript:msgbox",
];

for (const href of REFUSED) {
  test(`${href.slice(0, 24)} shows its label as text`, () => {
    const html = render(`before [the label](${href}) after`);
    assert.deepEqual(anchors(html), [], html);
    assert.ok(html.includes("the label"), html);
    assert.ok(!html.includes("](" ), `raw markdown left in: ${html}`);
  });
}

test("a label is escaped when its address is refused", () => {
  const html = render("[<b>x</b>](computer://y)");
  assert.ok(!html.includes("<b>"), html);
  assert.ok(html.includes("&lt;b&gt;"), html);
});

test("with an eos.js that has no safeHref, every link fails closed to text", () => {
  const { EOS_UI: bare } = loadStatic("emptyos/web/static/eos-components.js", {
    EOS: { ...EOS, safeHref: undefined },
  });
  const html = bare.renderMarkdown("[page](https://example.com/)");
  assert.deepEqual(anchors(html), [], html);
  assert.ok(html.includes("page"), html);
});
