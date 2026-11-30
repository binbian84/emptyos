/* renderMarkdown's `![alt](url)` media must not let the URL escape its attribute.
 *
 * The URL is percent-decoded before it is written into `src="…"` / `href="…"`,
 * so `%22` became a real double quote, closed the attribute, and the rest of
 * the URL became live markup: `![x](https://a/%22onerror=%22alert(1)%22.png)`
 * rendered an <img> with a working onerror handler on the daemon origin. Any
 * surface that paints model output or fetched text through renderMarkdown was
 * a sink. Found by the Learn lesson Q&A adversarial review, 2026-11-13.
 */

import { test } from "node:test";
import assert from "node:assert/strict";
import { eosLinkRules, loadStatic } from "./shim.mjs";

// The real link rule: renderMarkdown asks EOS.safeHref and fails closed
// without it, which would let every link test below pass vacuously.
const EOS = {
  safeHref: eosLinkRules().safeHref,
  vaultPath: "",
  normPath: (p) => String(p || "").replace(/\\/g, "/"),
  escPath(p) { return this.normPath(p).replace(/'/g, "\\'"); },
  fileName: (p) => String(p || "").split("/").pop().replace(/\.md$/, ""),
};
EOS.escPath = EOS.escPath.bind(EOS);

const EOS_UI = loadStatic("emptyos/web/static/eos-components.js", { EOS }).EOS_UI;

// Attribute names on every tag, as an HTML parser would read them.
function attrNames(html) {
  const names = [];
  for (const tag of html.matchAll(/<[a-zA-Z][^>]*>/g)) {
    const inner = tag[0].replace(/"[^"]*"/g, '""');
    for (const m of inner.matchAll(/\s([a-zA-Z-]+)=/g)) names.push(m[1].toLowerCase());
  }
  return names;
}

test("the surface under test actually loaded", () => {
  assert.equal(typeof EOS_UI.renderMarkdown, "function");
  assert.equal(typeof EOS_UI.escAttr, "function");
});

const PAYLOADS = [
  ["image", "![x](https://a/%22onerror=%22alert%281%29%22.png)"],
  ["audio", "![x](https://a/%22onerror=%22alert%281%29%22.mp3)"],
  ["video", "![x](https://a/%22onerror=%22alert%281%29%22.mp4)"],
  ["pdf link", "![x](https://a/%22onmouseover=%22alert%281%29%22.pdf)"],
  ["other link", "![x](https://a/%22onmouseover=%22alert%281%29%22.zip)"],
];

for (const [kind, md] of PAYLOADS) {
  test(`a quote in a ${kind} URL stays inside the attribute`, () => {
    const html = EOS_UI.renderMarkdown(md);
    const handlers = attrNames(html).filter((n) => n.startsWith("on"));
    assert.deepEqual(handlers, [], html);
    assert.ok(html.includes("&quot;"), "the quote is kept, escaped: " + html);
  });
}

// A browser strips control characters from a URL before reading its scheme,
// so each of these is a javascript: link once clicked. LINK_RE already
// excludes whitespace, so tab and newline cannot appear inside the URL.
const SCRIPT_LINKS = [
  ["plain", "[go](javascript:alert(1))"],
  ["upper case", "[go](JaVaScRiPt:alert(1))"],
  ["leading U+0001", "[go](\x01javascript:alert(1))"],
  ["leading U+001F", "[go](\x1fjavascript:alert(1))"],
  ["control inside the scheme", "[go](java\x02script:alert(1))"],
  ["vbscript", "[go](\x01vbscript:msgbox(1))"],
  ["data", "[go](\x08data:text/html,x)"],
];

for (const [kind, md] of SCRIPT_LINKS) {
  test(`a script link is dropped to its label: ${kind}`, () => {
    const html = EOS_UI.renderMarkdown(md);
    assert.equal(/<a\b/.test(html), false, html);
    assert.ok(html.includes("go"), html);
  });
}

test("an ordinary link is still a link", () => {
  const html = EOS_UI.renderMarkdown("[docs](https://example.org/javascript-guide)");
  assert.ok(html.includes('href="https://example.org/javascript-guide"'), html);
});

test("an ordinary image URL is unchanged", () => {
  const html = EOS_UI.renderMarkdown("![a cat](https://example.org/cat.png)");
  assert.ok(html.includes('src="https://example.org/cat.png"'), html);
  assert.ok(html.includes('alt="a cat"'), html);
});

test("a vault-relative image still goes through the vault file route", () => {
  const html = EOS_UI.renderMarkdown("![d](assets/fig 1.png)".replace(" ", "%20"));
  assert.ok(html.includes('src="/api/vault/file?path=assets%2Ffig%201.png"'), html);
});
