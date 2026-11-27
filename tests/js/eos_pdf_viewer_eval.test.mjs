/* EOS_PDF must never open a PDF with a PDF.js that has CVE-2024-4367.
 *
 * PDF.js before 4.2.67 has CVE-2024-4367: a crafted font in a PDF makes the
 * font renderer build code with `new Function`, so opening the file runs the
 * attacker's script on the EmptyOS origin. learn and library open PDFs through
 * this helper, so a vault PDF from anywhere reaches it.
 *
 * What is pinned here:
 *   - the viewer imports the self-hosted copy under /static/vendor/ and points
 *     the worker at the vendored worker, and those files exist and are a fixed
 *     version;
 *   - it refuses an imported module older than 4.2.67;
 *   - it reuses a pdfjsLib already on the page only when that copy is fixed,
 *     and otherwise imports its own;
 *   - a failed import is retried by the next open();
 *   - getDocument still gets isEvalSupported:false.
 *
 * The viewer loads its module through `EOS_PDF._import(url)`; each test
 * replaces it with a stub, so it sees the URL asked for and what the viewer
 * did with the result. Not covered here: `_import`'s own one-line body (a
 * real `import()`), which node's sandbox cannot run, and whether a browser
 * loads the vendored file. The UI walk covers both.
 */

import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";
import { loadStatic, REPO_ROOT } from "./shim.mjs";

const VIEWER = "emptyos/web/static/eos-pdf-viewer.js";
const STATIC_ROOT = path.join(REPO_ROOT, "emptyos/web/static");

function el() {
  return {
    style: {}, dataset: {}, value: "", textContent: "", innerHTML: "",
    classList: { add() {}, remove() {}, contains: () => false },
    appendChild() {}, addEventListener() {},
  };
}

/* A stub PDF.js. Calls to getDocument are recorded on `calls`. */
function stubLib(version) {
  const lib = {
    version,
    GlobalWorkerOptions: {},
    calls: [],
    getDocument(args) {
      lib.calls.push(args);
      return { promise: new Promise(() => {}) };  // stop here; rendering is not under test
    },
  };
  return lib;
}

/* Load the viewer. `global` is a pdfjsLib already on the page (or none);
 * `modules` answers successive import() calls: a stub lib, or an Error to
 * make that import fail. */
function setup({ global = null, modules = [] } = {}) {
  const byId = new Map();
  const document = {
    head: el(), body: el(),
    createElement: el,
    addEventListener() {},
    getElementById: (id) => {
      if (!byId.has(id)) byId.set(id, el());
      return byId.get(id);
    },
  };
  const imports = [];
  const queue = [...modules];
  const ctx = loadStatic(VIEWER, {
    document,
    ...(global ? { pdfjsLib: global } : {}),
    fetch: async () => ({ ok: true, status: 200, arrayBuffer: async () => new ArrayBuffer(4) }),
  });
  assert.equal(typeof ctx.EOS_PDF._import, "function", "the viewer loads its module through _import");
  ctx.EOS_PDF._import = (specifier) => {
    imports.push(specifier);
    const next = queue.shift();
    if (!next) return Promise.reject(new Error("test gave no module for import #" + imports.length));
    if (next instanceof Error) return Promise.reject(next);
    return Promise.resolve(next);
  };
  const status = () => (byId.get("eos-pdf-body") || {}).innerHTML || "";
  return { ctx, imports, status };
}

/* Open a PDF and wait until `done()` holds; fail by name if it never does. */
async function openUntil(env, done, what) {
  env.ctx.EOS_PDF.open({ path: "papers/x.pdf", serveBase: "/library/api/pdf" });
  const deadline = Date.now() + 2000;
  while (!done()) {
    if (Date.now() > deadline) {
      throw new Error(`timed out waiting for ${what}; status: ${env.status()}; imports: ${env.imports}`);
    }
    await new Promise((r) => setTimeout(r, 5));
  }
}

const failed = (env) => () => /Failed to load/.test(env.status());

test("with no PDF.js on the page, the vendored module is imported and used with eval off", async () => {
  const lib = stubLib("4.10.38");
  const env = setup({ modules: [lib] });
  await openUntil(env, () => lib.calls.length > 0, "getDocument on the imported module");
  assert.equal(env.imports.length, 1);
  assert.match(env.imports[0], /^\/static\/vendor\/pdfjs-\d+\.\d+\.\d+\/pdf\.min\.mjs$/);
  const dir = env.imports[0].replace(/pdf\.min\.mjs$/, "");
  assert.equal(lib.GlobalWorkerOptions.workerSrc, dir + "pdf.worker.min.mjs",
    "the worker comes from the same vendored directory");
  assert.ok(lib.calls[0].data, "getDocument received the fetched bytes");
  assert.equal(lib.calls[0].isEvalSupported, false);
});

test("the files the viewer imports are vendored, readable and a fixed version", async () => {
  const lib = stubLib("4.10.38");
  const env = setup({ modules: [lib] });
  await openUntil(env, () => lib.calls.length > 0, "the import");
  const moduleFile = path.join(STATIC_ROOT, env.imports[0].replace(/^\/static\//, ""));
  const workerFile = path.join(STATIC_ROOT, lib.GlobalWorkerOptions.workerSrc.replace(/^\/static\//, ""));
  for (const f of [moduleFile, workerFile, path.join(path.dirname(moduleFile), "LICENSE")]) {
    assert.ok(fs.existsSync(f), `${path.relative(REPO_ROOT, f)} is vendored`);
  }
  const real = await import(pathToFileURL(moduleFile).href);
  const dirVersion = /pdfjs-([^/]+)\/pdf\.min\.mjs$/.exec(env.imports[0])[1];
  assert.equal(real.version, dirVersion, "the vendored file is the version its directory names");
  assert.equal(typeof real.getDocument, "function");
  const [a, b, c] = real.version.split(".").map(Number);
  assert.ok(a > 4 || (a === 4 && (b > 2 || (b === 2 && c >= 67))), `${real.version} is >= 4.2.67`);
});

for (const version of ["3.11.174", "4.2.66", "4.2.67-beta"]) {
  test(`an imported module reporting ${version} is refused`, async () => {
    const lib = stubLib(version);
    const env = setup({ modules: [lib] });
    await openUntil(env, failed(env), "the load to fail");
    assert.equal(lib.calls.length, 0, "the vulnerable module's getDocument ran");
    assert.match(env.status(), /older than 4\.2\.67/);
  });
}

for (const version of ["4.10.38", "4.2.67"]) {
  test(`a PDF.js ${version} already on the page is reused, not re-imported`, async () => {
    const global = stubLib(version);
    const env = setup({ global });
    await openUntil(env, () => global.calls.length > 0, "getDocument on the page copy");
    assert.equal(env.imports.length, 0);
    assert.equal(global.calls[0].isEvalSupported, false);
  });
}

for (const version of ["3.11.174", "4.2.66", "4.2.67-beta", "v4.10.38", "", undefined, "garbage"]) {
  test(`a PDF.js reporting ${JSON.stringify(version)} on the page is ignored for the vendored one`, async () => {
    const global = stubLib(version);
    const vendored = stubLib("4.10.38");
    const env = setup({ global, modules: [vendored] });
    await openUntil(env, () => vendored.calls.length > 0, "getDocument on the vendored module");
    assert.equal(global.calls.length, 0, "the vulnerable page copy's getDocument ran");
    assert.equal(env.imports.length, 1);
  });
}

test("a failed import is tried again on the next open()", async () => {
  const lib = stubLib("4.10.38");
  const env = setup({ modules: [new Error("network down"), lib] });
  await openUntil(env, failed(env), "the first load to fail");
  assert.match(env.status(), /network down/);
  await openUntil(env, () => lib.calls.length > 0, "the second open to import again");
  assert.equal(env.imports.length, 2);
});
