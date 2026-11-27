import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import path from 'node:path';
import { REPO_ROOT } from './shim.mjs';

const file = path.join(REPO_ROOT, 'apps/personal/learner-driver/pages/drive-camera.js');
const opts = { skip: !fs.existsSync(file) && 'apps/personal absent' };
const ctx = vm.createContext({});
if (fs.existsSync(file)) vm.runInContext(fs.readFileSync(file, 'utf8'), ctx);
const hands = (leftY = 0.5, rightY = 0.5) => [[{ x: 0.8, y: leftY }], [{ x: 0.2, y: rightY }]];
function wheel() { return new ctx.DRVCAMERA.Wheel(); }
function turn(w, left, right, aspect = 1) { for (let t = 50; t <= 1000; t += 50) w.observe(hands(left, right), t, aspect); }

test('calibration requires two separated wrists and a fresh observation', opts, () => {
  const w = wheel();
  assert.equal(w.calibrate(0), false);
  w.observe(hands().slice(0, 1), 0); assert.equal(w.calibrate(0), false);
  w.observe([[{ x: 0.5, y: 0.5 }], [{ x: 0.51, y: 0.5 }]], 0);
  assert.equal(w.calibrate(0), false);
  w.observe(hands(), 0); assert.equal(w.calibrate(1000), false);
  w.observe(hands(), 1000); assert.equal(w.ready(1000), false);
  assert.equal(w.calibrate(1000), true); assert.equal(w.angle, 0);
});
test('mirrored right turn steers right and mirrored left turn steers left regardless of hand order', opts, () => {
  for (const [left, right, sign] of [[0.3, 0.7, 1], [0.7, 0.3, -1]]) {
    const w = wheel(); w.observe(hands(), 0); w.calibrate(0);
    for (let t = 50; t <= 1000; t += 50) w.observe(hands(left, right).reverse(), t);
    assert.ok(w.angle * sign > 0.5 && w.angle * sign < 0.6, String(w.angle));
  }
});
test('pixel aspect ratio determines steering and tiny neutral jitter is ignored', opts, () => {
  const w = wheel(); w.observe(hands(), 0); w.calibrate(0); turn(w, 0.3, 0.7, 0.75);
  assert.ok(w.angle > 0.43 && w.angle < 0.45, String(w.angle));
  turn(w, 0.499, 0.501); assert.ok(Math.abs(w.angle) < 0.001);
});
test('no hands, stalled frames and prolonged single hand stop readiness without changing last steering', opts, () => {
  const w = wheel(); w.observe(hands(), 0); w.calibrate(0); turn(w, 0.3, 0.7);
  const a = w.angle; assert.equal(w.ready(1000), true);
  w.observe([], 1100); assert.equal(w.ready(1701), false); assert.equal(w.angle, a);
  w.observe(hands(), 1800); assert.equal(w.ready(1800), true);
  for (let t = 1850; t <= 3850; t += 50) w.observe(hands().slice(0, 1), t);
  assert.equal(w.ready(3850), false);
  w.observe(hands(), 3900); assert.equal(w.ready(3900), true);
  assert.equal(w.ready(4501), false, 'camera frame stall must be treated like losing both hands');
});
test('reset removes calibration and invalid landmarks cannot become a ready controller', opts, () => {
  const w = wheel(); w.observe(hands(), 0); w.calibrate(0); w.reset();
  assert.equal(w.zero, null);
  assert.equal(w.ready(0), false);
  w.observe([[{ x: NaN, y: 0.5 }], [{ x: 0.2, y: 0.5 }]], 10);
  assert.equal(w.calibrate(10), false);
});
