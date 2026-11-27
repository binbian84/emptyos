/* Offline write queue allowlist — eos.js `EOS.offlineWrites`.
 *
 * The queue saves a POST made offline and replays it later with nobody
 * watching. So what may enter it is an explicit list of routes, and a route
 * that is not listed is not queued. Until 2026-11-12 four apps were matched by
 * prefix, which made every POST under them eligible: AI routes (journal
 * ai-reflect), routes that address a task by line number, and writes that
 * replace a value.
 *
 * Pure / load-time surface only — see shim.mjs.
 */

import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { loadStatic, REPO_ROOT } from "./shim.mjs";

function makeEnv({ enabled = true } = {}) {
  const calls = [];
  const ctx = loadStatic("emptyos/web/static/eos.js", {
    localStorage: {
      getItem: (k) => (k === "eos.offlineWrites.enabled" && enabled ? "1" : null),
      setItem: () => {},
      removeItem: () => {},
    },
    fetch: (input, init) => {
      calls.push({ input, init });
      return Promise.resolve({
        ok: true,
        status: 200,
        // No `value: true`, so the load-time settings refresh would turn the
        // flag off; each test sets `enabled` itself after load.
        json: async () => ({}),
        headers: { get: () => null },
      });
    },
    Headers: globalThis.Headers,
    Request: globalThis.Request,
    setTimeout: () => 0,
    setInterval: () => 0,
  });
  return { ctx, calls };
}

async function settled(ctx, enabled) {
  // Let the load-time settings fetch resolve, then pin the flag.
  await new Promise((r) => setImmediate(r));
  ctx.EOS.offlineWrites.enabled = enabled;
}

function queueHeader(call) {
  const h = call.init && call.init.headers;
  return h ? new Headers(h).get("X-EOS-Offline-Queue") : null;
}

test("eos.js exposes the offline-write surface", () => {
  const { ctx } = makeEnv();
  assert.equal(typeof ctx.EOS.offlineWrites.matches, "function");
  assert.equal(typeof ctx.EOS.offlineWrites.routes, "function");
  assert.equal(typeof ctx.EOS.apiFetch, "function");
});

// The whole list, on purpose. Adding a route means editing this test too, and
// reading the rule above it: only a write that ADDS one thing may be queued.
const EXPECTED_ROUTES = [
  "/task/api/add",
  "/journal/api/entry",
  "/journal/api/activity",
  "/projects/api/create",
  "/projects/api/projects/{id}/worklog",
  "/projects/api/projects/{id}/tasks/add",
  "/projects/api/projects/{id}/features",
  "/projects/api/projects/{id}/sprints",
  "/projects/api/projects/{id}/milestones",
  "/projects/api/projects/{id}/releases",
  "/projects/api/projects/{id}/docs/create",
  "/people/api/people",
  "/worklog/api/log",
];

test("the route list is exactly the reviewed set", () => {
  const { ctx } = makeEnv();
  assert.deepEqual(Array.from(ctx.EOS.offlineWrites.routes()), EXPECTED_ROUTES);
});

test("writes that replace, toggle or self-date are never queued", () => {
  const { ctx } = makeEnv();
  for (const p of [
    "/journal/api/pin", // toggle
    "/journal/api/milestone", // section overwrite
    "/journal/api/three-things",
    "/worklog/api/plan",
    "/worklog/api/update",
    "/worklog/api/status", // value set
    "/projects/api/projects/p1/status",
    "/projects/api/projects/p1/stage",
    "/projects/api/projects/p1/set-field",
    "/projects/api/projects/p1/meta",
    "/projects/api/projects/p1/sprints/2/close",
    "/people/api/edit/p1",
    "/people/api/people/p1/log", // stamps the replay day
  ]) {
    assert.equal(ctx.EOS.offlineWrites.matches(p), false, p);
  }
});

function loadServiceWorker() {
  const src = fs.readFileSync(path.join(REPO_ROOT, "emptyos/web/static/sw.js"), "utf8");
  const sandbox = {
    self: {
      addEventListener: () => {},
      location: { origin: "http://x" },
      registration: {},
      clients: { matchAll: async () => [] },
    },
    caches: {},
    indexedDB: {},
    Response: globalThis.Response,
    URL: globalThis.URL,
  };
  vm.createContext(sandbox);
  vm.runInContext(src, sandbox);
  return sandbox;
}

test("sw.js replays each queued write once when two flushes overlap", async () => {
  const sw = loadServiceWorker();
  const posted = [];
  let rows = [{ id: "a", url: "/task/api/add", method: "POST", headers: [], body: "{}", created_at: "1" }];
  sw.listOfflineWrites = () => Promise.resolve(rows.slice());
  sw.deleteOfflineWrite = (id) => {
    rows = rows.filter((r) => r.id !== id);
    return Promise.resolve();
  };
  sw.fetch = (url) => {
    posted.push(url);
    return new Promise((r) => setImmediate(() => r({ ok: true, status: 200 })));
  };
  // A page load asks twice; `online` and `sync` can ask again.
  await Promise.all([sw.flushOfflineWrites(), sw.flushOfflineWrites(), sw.flushOfflineWrites()]);
  assert.deepEqual(posted, ["/task/api/add"], "a queued write was replayed more than once");

  // The guard releases: a later flush still runs.
  rows = [{ id: "b", url: "/worklog/api/log", method: "POST", headers: [], body: "{}", created_at: "2" }];
  await sw.flushOfflineWrites();
  assert.deepEqual(posted, ["/task/api/add", "/worklog/api/log"]);
});

test("sw.js does not store a provider key header with a queued write", async () => {
  const sw = loadServiceWorker();
  let stored = null;
  sw.writeTransaction = (mode, action) => {
    action({ put: (row) => { stored = row; } });
    return Promise.resolve();
  };
  const headers = new Headers({
    "Content-Type": "application/json",
    "X-EOS-Offline-Write-ID": "w1",
    "X-User-OpenAI-Key": "sk-secret",
    "X-User-Anthropic-Key": "sk-ant-secret",
  });
  await sw.queueOfflineWrite({
    url: "http://x/task/api/add",
    method: "POST",
    headers,
    clone() { return { text: async () => "{}" }; },
  });
  assert.ok(stored, "the write was not stored");
  // Array.from: the row was built inside the vm context (shim.mjs note).
  const names = Array.from(stored.headers, (h) => h[0].toLowerCase());
  assert.ok(names.includes("content-type"), "ordinary headers were dropped too");
  assert.deepEqual(names.filter((n) => n.includes("key")), [], "a provider key was stored");
  assert.ok(!JSON.stringify(stored).includes("secret"));
});

test("every listed route matches itself with real path segments", () => {
  const { ctx } = makeEnv();
  for (const route of Array.from(ctx.EOS.offlineWrites.routes())) {
    const concrete = route.replace(/\{[^}]+\}/g, "my-project.v2");
    assert.equal(ctx.EOS.offlineWrites.matches(concrete), true, concrete);
    assert.equal(ctx.EOS.offlineWrites.matches(concrete + "?x=1"), true, concrete + "?x=1");
  }
});

test("AI, tool and stream routes are never queued", () => {
  const { ctx } = makeEnv();
  for (const p of [
    "/journal/api/ai-reflect",
    "/projects/api/projects/p1/ask",
    "/projects/api/projects/p1/ask-stream",
    "/projects/api/projects/p1/visualize-scene",
    "/projects/api/projects/p1/run-tool",
    "/projects/api/projects/p1/cascade/apply",
    "/people/api/ai-suggest",
    "/people/api/people/p1/chat",
    "/people/api/compose",
    "/people/api/simulate",
    "/worklog/api/smart-parse",
    "/worklog/api/update/draft",
    "/worklog/api/import",
  ]) {
    assert.equal(ctx.EOS.offlineWrites.matches(p), false, p);
  }
});

test("line-addressed and whole-document writes are never queued", () => {
  const { ctx } = makeEnv();
  for (const p of [
    "/task/api/toggle",
    "/task/api/snooze",
    "/task/api/set-field",
    "/task/api/archive",
    "/task/api/archive-batch",
    "/projects/api/projects/p1/tasks/toggle",
    "/projects/api/projects/p1/tasks/bulk",
    "/projects/api/projects/p1/tasks/12/meta",
    "/projects/api/projects/p1/tasks/12/assign",
    "/projects/api/projects/p1/doc",
  ]) {
    assert.equal(ctx.EOS.offlineWrites.matches(p), false, p);
  }
});

test("a listed route does not match by prefix, suffix or extra segment", () => {
  const { ctx } = makeEnv();
  for (const p of [
    "/task/api/add/extra",
    "/x/task/api/add",
    "/task/api/address",
    "/projects/api/projects/a/b/status",
    "/projects/api/projects//status",
    "/taskXapi/add",
    "/task/api/",
    "",
  ]) {
    assert.equal(ctx.EOS.offlineWrites.matches(p), false, JSON.stringify(p));
  }
});

test("only a listed POST carries the queue header, and only when enabled", async () => {
  const { ctx, calls } = makeEnv();
  await settled(ctx, true);

  calls.length = 0;
  await ctx.EOS.post("/task/api/add", { text: "x" });
  assert.equal(queueHeader(calls[0]), "1", "listed POST was not stamped");

  calls.length = 0;
  await ctx.EOS.post("/journal/api/ai-reflect", {});
  assert.equal(queueHeader(calls[0]), null, "an AI POST was stamped for the queue");

  calls.length = 0;
  await ctx.EOS.api("/task/api/add");
  assert.equal(queueHeader(calls[0]), null, "a GET was stamped for the queue");

  ctx.EOS.offlineWrites.enabled = false;
  calls.length = 0;
  await ctx.EOS.post("/task/api/add", { text: "x" });
  assert.equal(queueHeader(calls[0]), null, "stamped while the flag is off");
});

test("EOS.apiFetch stamps the same header and returns the raw response", async () => {
  const { ctx, calls } = makeEnv();
  await settled(ctx, true);
  calls.length = 0;
  const resp = await ctx.EOS.apiFetch("/worklog/api/log", { method: "POST", body: "{}" });
  assert.equal(resp.status, 200);
  assert.equal(queueHeader(calls[0]), "1");
});

test("worklog's post() sends through EOS.apiFetch", async () => {
  // worklog.js is a page script and cannot be loaded whole; run only its two
  // request helpers.
  const src = fs.readFileSync(
    path.join(REPO_ROOT, "apps/public/standard/worklog/pages/worklog.js"), "utf8");
  const start = src.indexOf("function _readBody(r){");
  const end = src.indexOf("// Render a failed load");
  assert.ok(start > 0 && end > start, "worklog.js request helpers not found");
  const seen = [];
  const rawFetch = [];
  const sandbox = {
    API: "/worklog/api",
    EOS: {
      apiFetch: (p, o) => {
        seen.push({ p, o });
        return Promise.resolve({ ok: true, status: 202, text: async () => '{"queued":true}' });
      },
    },
    fetch: (p) => {
      rawFetch.push(p);
      return Promise.resolve({ ok: true, status: 200, text: async () => "{}" });
    },
  };
  sandbox.window = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(src.slice(start, end), sandbox);
  const out = await sandbox.post("/log", { text: "a" });
  assert.equal(seen.length, 1, "post() did not use EOS.apiFetch");
  assert.equal(seen[0].p, "/worklog/api/log");
  assert.equal(seen[0].o.method, "POST");
  assert.equal(out.queued, true);
  assert.deepEqual(rawFetch, [], "post() also used a raw fetch");
});
