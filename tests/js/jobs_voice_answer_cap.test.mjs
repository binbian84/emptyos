// jobs voice answers — the longest-answer cap and the elapsed/target readout.
//
// Drives the shipped recorders (manual `toggleVoiceAnswer`, hands-free
// `_recordWithVAD`) with fake media objects and a fake clock, so the test fails
// if a recorder stops honouring the cap, not only if the setter changes.
// Personal app (gitignored) — skips when absent.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { loadStatic } from "./shim.mjs";

const REL = "apps/personal/jobs/pages/jobs-voice.js";
const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..");
const present = fs.existsSync(path.join(ROOT, REL));

function fakeStorage(init = {}) {
  const m = new Map(Object.entries(init));
  return { getItem: (k) => (m.has(k) ? m.get(k) : null), setItem: (k, v) => m.set(k, String(v)), _m: m };
}

class FakeRecorder {
  constructor() { this.state = "inactive"; this.mimeType = "audio/webm"; this.stops = 0; FakeRecorder.last = this; }
  static isTypeSupported() { return false; }
  start() { this.state = "recording"; }
  stop() { this.stops++; this.state = "inactive"; if (this.onstop) this.onstop(); }
}

function media() {
  const stream = { getTracks: () => [{ stop() {} }] };
  return { mediaDevices: { getUserMedia: () => Promise.resolve(stream) }, userAgent: "node", language: "en" };
}

function load(storage, extra = {}) {
  return loadStatic(REL, {
    localStorage: storage,
    MediaRecorder: FakeRecorder,
    navigator: media(),
    Blob: globalThis.Blob,
    FormData: globalThis.FormData,
    API: "/jobs/api",
    EOS_UI: { toast() {} },
    ...extra,
  });
}

test("cap defaults to 4 min and rejects out-of-range stored values", { skip: !present }, () => {
  assert.equal(load(fakeStorage())._viMaxAnswerS, 240);
  for (const bad of ["30", "9999", "junk"]) {
    assert.equal(load(fakeStorage({ "jobs-vi-max-answer-s": bad }))._viMaxAnswerS, 240, bad);
  }
  assert.equal(load(fakeStorage({ "jobs-vi-max-answer-s": "300" }))._viMaxAnswerS, 300);
});

test("setter persists in range and ignores out of range", { skip: !present }, () => {
  const st = fakeStorage();
  const w = load(st);
  w._viSetMaxAnswer("180");
  assert.equal(w._viMaxAnswerS, 180);
  assert.equal(st._m.get("jobs-vi-max-answer-s"), "180");
  w._viSetMaxAnswer("20");
  assert.equal(w._viMaxAnswerS, 180);
  assert.equal(st._m.get("jobs-vi-max-answer-s"), "180", "a rejected value is never stored");
});

test("elapsed readout shows m:ss against the 2–3 min target", { skip: !present }, () => {
  const w = load(fakeStorage());
  assert.equal(w._viElapsed(102000), "1:42 / target 2:00–3:00");
  assert.equal(w._viElapsed(5000), "0:05 / target 2:00–3:00");
});

for (const cap of [150, 300]) {
  test(`manual recorder follows the stored cap (${cap} s)`, { skip: !present }, async () => {
    let tick = null;
    const statuses = [];
    const statusEl = { set textContent(v) { statuses.push(v); } };
    const w = load(fakeStorage({ "jobs-vi-max-answer-s": String(cap) }), {
      setInterval: (fn) => { tick = fn; return 1; },
      clearInterval: () => {},
    });
    w.document.getElementById = (id) => (id === "micStatus" ? statusEl : null);
    await w.toggleVoiceAnswer();
    const rec = FakeRecorder.last;
    assert.ok(tick, "recorder started its timer");
    for (let i = 0; i < cap - 1; i++) tick();
    assert.equal(rec.stops, 0, `still recording one second before ${cap} s`);
    assert.ok(statuses.includes("recording · 2:00 / target 2:00–3:00"), "elapsed/target shown while recording");
    tick();
    assert.equal(rec.stops, 1, `stopped exactly at ${cap} s`);
  });
}

for (const cap of [180, 300]) {
  test(`hands-free recorder follows the stored cap (${cap} s), not 2 min`, { skip: !present }, async () => {
    const clock = { t: 1_000_000 };
    class FakeDate extends Date { static now() { return clock.t; } }
    let ticks = 0;
    const analyser = { fftSize: 512, getByteTimeDomainData(buf) { ticks++; buf.fill(128); } };
    function FakeAudioContext() {}
    FakeAudioContext.prototype.createMediaStreamSource = () => ({ connect() {} });
    FakeAudioContext.prototype.createAnalyser = () => analyser;
    FakeAudioContext.prototype.close = () => {};
    const w = load(fakeStorage({ "jobs-vi-max-answer-s": String(cap) }), { Date: FakeDate, AudioContext: FakeAudioContext });
    const done = w._recordWithVAD();
    await new Promise((r) => setTimeout(r, 30));
    const rec = FakeRecorder.last;
    async function advanceTo(sec) {
      clock.t = 1_000_000 + sec * 1000;
      const before = ticks;
      while (ticks === before) await new Promise((r) => setTimeout(r, 20));
      await new Promise((r) => setTimeout(r, 20));
    }
    await advanceTo(cap - 1);
    assert.equal(rec.stops, 0, `not cut off one second before ${cap} s`);
    await advanceTo(cap + 1);
    assert.equal(rec.stops, 1, "stopped once the cap is reached");
    const out = await done;
    assert.equal(out.duration_ms, (cap + 1) * 1000);
  });
}

test("hands-free fallback without AudioContext stops at the stored cap", { skip: !present }, async () => {
  const delays = [];
  const w = load(fakeStorage({ "jobs-vi-max-answer-s": "300" }), {
    AudioContext: undefined,
    webkitAudioContext: undefined,
    setTimeout: (fn, ms) => { delays.push(ms); return 1; },
  });
  w.window = w;
  w._recordWithVAD();
  await new Promise((r) => globalThis.setTimeout(r, 30));
  assert.ok(delays.includes(300_000), `fallback timer uses the cap: ${delays}`);
});
