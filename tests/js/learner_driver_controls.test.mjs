/* Ordinary automatic on level ground, with no Auto Hold. Run the shipped physics, not a pedal mock. */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { REPO_ROOT } from './shim.mjs';

const files = ['drive-world', 'drive-sim', 'drive-zones', 'drive-score'].map(f => path.join(REPO_ROOT, 'apps/personal/learner-driver/pages', f + '.js'));
const opts = { skip: !files.every(f => fs.existsSync(f)) && 'apps/personal absent' };
let loaded = false;
function car() {
  if (!loaded) {
    globalThis.window = globalThis;
    for (const f of files) vm.runInThisContext(fs.readFileSync(f, 'utf8'), { filename: f });
    loaded = true;
  }
  assert.equal(typeof DRVSIM.Sim, 'function');
  return new DRVSIM.Sim({ seed: 3 });
}
function pedal(sim, seconds, input) {
  Object.assign(sim.input, { up: 0, down: 0 }, input);
  for (let i = 0; i < Math.round(seconds * 60); i++) sim.stepPlayer(1 / 60);
}

for (const [gear, sign] of [['D', 1], ['R', -1]]) {
  test(`${gear}: release brake after first selection creeps without ever using throttle`, opts, () => {
    const s = car(); s.input.down = 1; s.action('gear' + gear);
    assert.equal(s.p.gear, gear);
    const z = s.p.z;
    pedal(s, 1, { down: 1 });
    assert.equal(Math.abs(s.p.v), 0); assert.equal(s.p.z, z);
    pedal(s, 2, {});
    assert.ok(s.p.v * sign > 0.3, 'first departure must not require an accelerator tap');
    assert.ok((s.p.z - z) * sign > 0.3);
    assert.equal(s.p.thr, 0);
  });

  test(`${gear}: held brake stops and holds; release resumes creep`, opts, () => {
    const s = car(); s.p.gear = gear; s.p.v = sign * 30 / 3.6;
    pedal(s, 3, { down: 1 });
    assert.equal(Math.abs(s.p.v), 0);
    const stopped = { x: s.p.x, z: s.p.z };
    pedal(s, 2, { down: 1 });
    assert.equal(Math.abs(s.p.v), 0);
    assert.equal(s.p.x, stopped.x); assert.equal(s.p.z, stopped.z);
    pedal(s, 2, {});
    assert.ok(s.p.v * sign > 0.3, 'there is no implicit Auto Hold');
  });
}

test('every gear selector refuses an unbraked change and a moving change without changing speed', opts, () => {
  for (const [from, action, target] of [['P', 'gearD', 'D'], ['P', 'gearR', 'R'], ['D', 'gearR', 'R'],
    ['R', 'gearD', 'D'], ['D', 'gearP', 'P'], ['D', 'gearN', 'N'], ['N', 'gearD', 'D'],
    ['P', 'gear', 'D'], ['D', 'gear', 'R'], ['R', 'gear', 'P']]) {
    const s = car(); s.p.gear = from;
    s.action(action);
    assert.equal(s.p.gear, from, `${from}: ${action} requires a held brake`);
    assert.equal(s.gearLog.length, 0);
    assert.equal(s.events.at(-1).type, 'gearRefused');
    s.input.down = 1; s.p.v = from === 'R' ? -0.2 : 0.2;
    const v = s.p.v;
    s.action(action);
    assert.equal(s.p.gear, from); assert.equal(s.p.v, v, 'a gear key must not stop a rolling car');
    s.p.v = 0;
    s.action(action);
    assert.equal(s.p.gear, target, 'stopped with brake held permits the change');
    assert.equal(s.gearLog.length, 1);
  }
});

test('released brake and accelerator held cannot satisfy the shift lock', opts, () => {
  const s = car(); s.p.brk = 1;
  s.action('gearD');
  assert.equal(s.p.gear, 'P', 'residual pedal animation is not a held brake');
  s.input.down = s.input.up = 1;
  s.action('gearD');
  assert.equal(s.p.gear, 'P', 'release the accelerator before shifting');
});

test('keyboard braking releases throttle even when up is still held', opts, () => {
  const s = car(); s.p.gear = 'D';
  pedal(s, 2, { up: 1 });
  assert.ok(s.p.v > 0.5); assert.ok(s.p.thr > 0.5);
  pedal(s, 1 / 60, { up: 1, down: 1 });
  assert.equal(s.p.thr, 0, 'keyboard brake takes priority over the accelerator');
  pedal(s, 3, { up: 1, down: 1 });
  assert.equal(Math.abs(s.p.v), 0);
});

test('a brief brake press slows a moving car without latching or reversing it', opts, () => {
  const s = car(); s.p.gear = 'D'; s.p.v = 30 / 3.6;
  const v = s.p.v;
  pedal(s, 0.1, { down: 1 });
  assert.ok(s.p.v > 0 && s.p.v < v);
  pedal(s, 0.5, {});
  assert.equal(s.p.brk, 0);
  assert.ok(s.p.v > 0);
});

test('P stays stationary without pedal input', opts, () => {
  const s = car(); const z = s.p.z;
  pedal(s, 3, {});
  assert.equal(Math.abs(s.p.v), 0); assert.equal(s.p.z, z);
});

test('complete engine start and secure parking sequence requires the brake', opts, () => {
  const s = car(); s.p.engineOn = false; s.p.parkingBrake = true;
  s.action('engine');
  assert.equal(s.p.engineOn, false, 'starting requires a held brake');
  s.input.down = 1; s.action('gearD');
  assert.equal(s.p.gear, 'P', 'start the vehicle before selecting drive');
  s.action('engine'); assert.equal(s.p.engineOn, true);
  s.action('gearD'); assert.equal(s.p.gear, 'D');
  pedal(s, 1, { up: 1 });
  assert.equal(s.p.v, 0, 'parking brake holds even with accelerator input');
  s.action('parkingBrake'); assert.equal(s.p.parkingBrake, true, 'release requires foot brake');
  pedal(s, 0.5, { down: 1 });
  s.action('parkingBrake'); assert.equal(s.p.parkingBrake, false);
  pedal(s, 1, {}); assert.ok(s.p.v > 0.3);
  s.action('engine'); s.action('parkingBrake');
  assert.equal(s.p.engineOn, true, 'engine button must not stop a moving car');
  assert.equal(s.p.parkingBrake, false, 'normal parking control must not lock a moving car');
  pedal(s, 2, { down: 1 });
  s.action('engine'); assert.equal(s.p.engineOn, true, 'park securely before switching off');
  s.action('parkingBrake'); s.action('gearP'); s.action('engine');
  assert.equal(s.p.engineOn, false); assert.equal(s.p.parkingBrake, true); assert.equal(s.p.gear, 'P');
  const z = s.p.z; pedal(s, 2, {}); assert.equal(s.p.z, z);
});

test('N and a stopped engine do not drive or creep, but still allow braking', opts, () => {
  for (const [gear, engineOn] of [['N', true], ['D', false], ['R', false]]) {
    const s = car(); Object.assign(s.p, { gear, engineOn });
    pedal(s, 2, { up: 1 }); assert.equal(Math.abs(s.p.v), 0, `${gear} ${engineOn}: no drive torque`);
    pedal(s, 2, {}); assert.equal(Math.abs(s.p.v), 0, 'no creep');
    s.p.v = gear === 'R' ? -4 : 4;
    pedal(s, 0.1, {}); assert.ok(Math.abs(s.p.v) > 3, 'neutral does not lock the wheels');
    pedal(s, 2, { down: 1 }); assert.equal(Math.abs(s.p.v), 0, 'foot brake still stops the car');
  }
});

test('replay frames retain pedal, engine and parking brake state without shifting older fields', opts, () => {
  const s = car(); Object.assign(s.p, { brk: 0.8, thr: 0.2, engineOn: false, parkingBrake: true });
  s.record();
  const p = s.log.at(-1).p;
  assert.equal(p[7], 'P'); assert.equal(p[9], false);
  assert.deepEqual(Array.from(p.slice(10)), [0.8, 0.2, false, true]);
});

test('final stop remains interactive until the vehicle is securely parked and switched off', opts, () => {
  const s = car(), c = new DRVZONES.Course(s, { manoeuvre: '3pt' });
  const final = DRVZONES.SCENES.find(x => x.id === 'final'), st = { still: 2 };
  assert.equal(typeof final.update, 'function');
  Object.assign(s.p, { x: c.finalCar.live.x, z: c.finalCar.live.z + 8, h: Math.PI, gear: 'D', v: 0 });
  final.update(s, c, st);
  assert.equal(s.ended, false, 'holding the foot brake alone must not end the training');
  s.input.down = 1; s.action('parkingBrake'); s.action('gearP');
  final.update(s, c, st);
  assert.equal(s.ended, false, 'allow time to switch off after securing P and parking brake');
  s.action('engine'); final.update(s, c, st);
  assert.equal(s.endReason, 'done');
  assert.equal(s.events.filter(x => x.type === 'kerbTask' && x.final && x.phase === 'stopped').length, 1);
});

test('driving past the final parking location terminates instead of completing successfully', opts, () => {
  const s = car(), c = new DRVZONES.Course(s, { manoeuvre: '3pt' });
  s.scorer = new DRVSCORE.Scorer(s);
  Object.assign(s.p, { gear: 'D', v: 3, z: c.finalCar.live.z - 11 });
  DRVZONES.SCENES.find(x => x.id === 'final').update(s, c, {});
  assert.equal(s.endReason, 'terminated');
  const result = s.scorer.result();
  assert.equal(result.pass, false);
  assert.match(result.terminated.why, /未在指定位置完成最终驻车/);
});
