/* learner-driver — the mock driving test's scorer, proven in both directions.
 *
 * The autopilot drives the whole 25-zone course; a careful run must score 109/109 (25 zones x 4 columns + 9
 * hazard zones) with no fail item. Then one bad habit is injected per case, and that habit's own fail item
 * (Transport for NSW "A Guide to the Driving Test", pp.31-35; Testing Officers Manual, Part D) must appear.
 * A detector that never fires would leave every clean run green, so the faulty cases are what make the clean
 * case evidence; the paired parking runs pin a threshold from both sides.
 *
 * Runs the SHIPPED page files (pages/*.js are browser globals with no DOM at load time). `learner-driver` is a
 * PERSONAL app (apps/personal/ is gitignored), so every case skips where it is absent — see
 * tests/test_unit_js_suite.py.
 */

import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { REPO_ROOT } from "./shim.mjs";

const DIR = "apps/personal/learner-driver/pages/";
const FILES = ["engine", "drive-world", "drive-sim", "drive-zones", "drive-auto", "drive-score"].map(f => DIR + f + ".js");
const PRESENT = FILES.every(f => fs.existsSync(path.join(REPO_ROOT, f)));
const SKIP = { skip: !PRESENT && "apps/personal absent" };
const HAZARD_ZONES = 9;   // door, stop-sign car, ball, zebra, bend, cyclist, ambulance, driveway car, give-way car

// The drives run in THIS realm, not the shim sandbox: a vm-context global object turns every `Math.*` lookup into
// an interceptor call, which made one 4 s drive take minutes. The files only touch `window` (aliased below) and are
// pure at load, so the shim's DOM-free rule still holds; `node --test` gives each file its own process, so nothing
// leaks into other test files. The world module keeps traffic-signal and controller state between drives; reset it.
let H = null;
function host() {
  if (H) return H;
  globalThis.window = globalThis;
  for (const f of FILES) vm.runInThisContext(fs.readFileSync(path.join(REPO_ROOT, f), "utf8"), { filename: f });
  return (H = globalThis);
}
function drive({ man = "3pt", seed = 3, fault = {}, until = null, each = null, tmax = 900 } = {}) {
  const W = host(), D = W.DRVWORLD;
  D.signals.N4.force = null; D.signals.N4.off = 0; D.signals.N6.force = null; D.signals.N6.off = 20; D.batState = "SLOW";
  const { Sim } = W.DRVSIM, Z = W.DRVZONES;
  const sim = new Sim({ seed });
  sim.zones = new Z.Course(sim, { manoeuvre: man });
  const ps = Z.startPose(sim, 0);
  Object.assign(sim.p, { x: ps.x, z: ps.z, h: ps.h, gear: ps.gear });
  sim.routeS = ps.routeS;
  sim.scorer = new W.DRVSCORE.Scorer(sim);
  const auto = new W.DRVAUTO.Auto(sim, { fault });
  const dt = 1 / 60;
  while (!sim.ended && sim.t < tmax) {
    auto.update(dt); sim.step(dt); if (each) each(sim);
    if (until && Math.floor(sim.t * 60) % 30 === 0 && until(sim.scorer.fails)) break;
  }
  return { sim, res: sim.scorer.result(), W };
}
const whys = (res, n) => (res.fails[n] || []).map(x => x.why).join(" | ");

test("the page modules under test are actually loaded", SKIP, () => {
  const W = host();
  assert.equal(typeof W.DRVSIM.Sim, "function");
  assert.equal(typeof W.DRVSCORE.Scorer, "function");
  assert.equal(typeof W.DRVAUTO.Auto, "function");
  assert.equal(W.DRVWORLD.ZB.length, 25, "the course has 25 zones");
  assert.equal(W.DRVSCORE.FAIL_ITEMS.length - 1, 19, "19 fail items");
  assert.equal(W.DRVSCORE.OFFICIAL.headwayFail, 1, "fail item 18 is under 1 s (Manual D22)");
});

for (const man of ["3pt", "park", "angle"]) {
  test(`a careful drive (${man}) scores every tick with no fail item`, SKIP, () => {
    const { sim, res } = drive({ man });
    assert.equal(sim.endReason, "done", "the drive reached the final stop");
    assert.equal(res.reached, 25);
    assert.equal(res.hazards, HAZARD_ZONES, "every hazard scene ran");
    assert.deepEqual(Array.from(res.failN), []);
    assert.equal(res.ticks, res.possible, res.log.map(e => e.why).join(" | "));
    assert.equal(res.possible, 25 * 4 + HAZARD_ZONES);
    assert.equal(res.pass, true);
  });
}

// [name, manoeuvre, fault, the fail item it must trip]. These stop at the first occurrence of the item.
const FAULTS = [
  ["runs red lights", "3pt", { runRed: true }, 1],
  ["turns without giving way", "3pt", { noYield: true }, 2],
  ["drives without a seat belt", "3pt", { noBelt: true }, 4],
  ["speeds on clear road", "3pt", { over: 8 }, 5],
  ["drives into the car ahead", "3pt", { ram: true }, 6],
  ["passes the traffic controller's STOP bat", "3pt", { ignoreBat: true }, 11],
  ["never signals", "3pt", { noSignal: true }, 12],
  ["follows at about half a second", "3pt", { tail: 0.5 }, 18],
  ["never head-checks", "3pt", { noHead: true }, 19],
];
for (const [name, man, fault, item] of FAULTS) {
  test(`fail item ${item}: ${name}`, SKIP, () => {
    const { res } = drive({ man, fault, until: f => !!f[item] });
    assert.ok(res.fails[item], `expected fail item ${item}, got [${Array.from(res.failN)}]`);
  });
}

test("fail item 1: going through a yellow it could have stopped for (Guide p.24)", SKIP, () => {
  // Approach N4 from the bend (zone 20) with the zone's own yellow scene skipped; the light turns yellow ~45 m out
  // and stays yellow, so a car that ignores it crosses on yellow, not red.
  const W = host(), D = W.DRVWORLD, Z = W.DRVZONES, g = D.geo;
  D.signals.N4.force = null; D.signals.N6.force = null; D.batState = "SLOW";
  const sim = new W.DRVSIM.Sim({ seed: 3 });
  sim.zones = new Z.Course(sim, { manoeuvre: "3pt", fromZone: 20 });
  const ps = Z.startPose(sim, 19);
  Object.assign(sim.p, { x: ps.x, z: ps.z, h: ps.h, gear: "D", belt: true });
  sim.routeS = ps.routeS; sim.routeI = g.pathProject(sim.route.P, ps.x, ps.z).i;
  sim.scorer = new W.DRVSCORE.Scorer(sim, { practice: true });
  const auto = new W.DRVAUTO.Auto(sim, { fault: { runRed: true } });
  const line = sim.route.segs.find(s => s.kind === "conn" && s.node === "N4" && s.s0 > sim.routeS).s0;
  let yellowFrom = null;
  for (let i = 0; i < 60 * 60 && !sim.scorer.fails[1]; i++) {
    if (yellowFrom == null && line - sim.routeS - sim.p.L / 2 < 45) {
      yellowFrom = sim.t; D.signals.N4.force = (t, ax) => (ax === "ns" ? "Y" : "R");
    }
    auto.update(1 / 60); sim.step(1 / 60);
  }
  D.signals.N4.force = null;
  assert.ok(yellowFrom != null, "the approach reached the 45 m point");
  assert.match(whys(sim.scorer.result(), 1), /黄灯/);
});

test("fail item 17 is pinned either side of the 1 m kerb line (Manual D21)", SKIP, () => {
  const near = drive({ man: "park", fault: { parkFar: 0.92 } }).res;
  assert.ok(!near.fails[17], `0.9 m out is a P circle, not a fail: ${whys(near, 17)}`);
  assert.ok(near.log.some(e => e.kind === "circle" && /离路缘 0\.9/.test(e.why)), "0.9 m out circles P");
  const far = drive({ man: "park", fault: { parkFar: 1.12 } }).res;
  assert.ok(far.fails[17], "1.1 m out fails");
  // a complete, high-scoring drive still fails on the fail item alone (Guide p.7)
  assert.equal(far.finished, true);
  assert.ok(far.pct >= 90, `score ${far.pct.toFixed(1)} %`);
  assert.equal(far.pass, false);
});

test("a crash the learner causes is fail item 3 and an immediate fail (Manual D4-D5)", SKIP, () => {
  const W = host(), D = W.DRVWORLD, g = D.geo;
  const sim = new W.DRVSIM.Sim({ seed: 1 });
  sim.scorer = new W.DRVSCORE.Scorer(sim);
  const q = g.pathAt(D.lane("eA1", 1, 0), 60);
  Object.assign(sim.p, { x: q.x, z: q.z, h: q.h, v: 12, gear: "D", belt: true });
  sim.addParked(q.x + Math.sin(q.h) * 8.5, q.z + Math.cos(q.h) * 8.5, q.h); // 4 m ahead at 43 km/h: too close even for the officer's brake
  sim.ctrl = { thr: 1, brk: 0, steer: 0 };
  for (let i = 0; i < 180 && !sim.ended; i++) sim.step(1 / 60);
  const res = sim.scorer.result();
  assert.ok(res.immediate, "the test was stopped");
  assert.equal(sim.endReason, "immediate");
  assert.ok(res.fails[3], "a collision is fail item 3");
});

test("finishing with more than 3 zones missed is a termination, not a pass (Manual D4 termination 4)", SKIP, () => {
  const W = host();
  const mk = reached => {
    const sim = new W.DRVSIM.Sim({ seed: 1 });
    const sc = new W.DRVSCORE.Scorer(sim);
    sc.rows.forEach((r, i) => { r.reached = i < reached; });   // every reached zone fully ticked
    sim.endReason = "done";
    return sc.result();
  };
  const four = mk(21);
  assert.equal(four.missed, 4);
  assert.equal(four.pct, 100);
  assert.ok(four.terminated, "4 missed zones terminates");
  assert.equal(four.pass, false);
  const three = mk(22);
  assert.ok(!three.terminated, "3 missed zones is still a test");
  assert.equal(three.pass, true);
});

// ---- per-drive variation (drive-zones.js variant()): what happens on the course changes with the seed ----

const cleanOf = res => res.pass && res.ticks === res.possible && !Array.from(res.failN).length;
const failsOf = res => res.log.filter(e => e.kind !== "tick").map(e => `${e.kind} ${e.col || ""} ${e.why}`).join(" | ");

// A sweep, plus the seeds that each exposed one defect when the variation went in: the zebra bound reaching the far
// footpath (10), a lane change into a ~2 s gap (6, 3), a stale head check under the old fixed 2 s rear-gap rule (41),
// the yellow decision re-judged every tick (22, 62), the final pull-in indicator circle (36). One fixed seed proves
// one trajectory (.claude/rules/audits.md).
const SWEEP = [[1, "3pt"], [2, "park"], [4, "angle"], [5, "3pt"], [7, "park"], [8, "angle"],
  [10, "3pt"], [6, "angle"], [3, "3pt"], [41, "angle"], [22, "park"], [62, "angle"], [36, "3pt"],
  [80, "3pt"], [80, "park"], [80, "angle"], [3, "park"], [59, "3pt"], [33, "3pt"]];
for (const [seed, man] of SWEEP) {
  test(`a careful drive stays clean on seed ${seed} (${man})`, SKIP, () => {
    const { sim, res } = drive({ man, seed });
    assert.equal(sim.endReason, "done", `${JSON.stringify(res.log.filter(e => e.kind !== 'tick'))}; events ${JSON.stringify(sim.events.filter(e => e.type === 'collision'))}`);
    assert.ok(cleanOf(res), `${res.ticks}/${res.possible}, fails [${Array.from(res.failN)}]: ${JSON.stringify(res.log.filter(e => e.kind !== 'tick'))}`);
  });
}

if (process.env.LEARNER_DRIVER_SWEEP === "1") {
  test("120 seeds stay clean for every manoeuvre", SKIP, () => {
    const first = Number(process.env.LEARNER_DRIVER_SWEEP_FROM || 1);
    const last = Number(process.env.LEARNER_DRIVER_SWEEP_TO || 120);
    for (let seed = first; seed <= last; seed++) for (const man of ["3pt", "park", "angle"]) {
      const { sim, res } = drive({ seed, man });
      assert.equal(sim.endReason, "done", `seed ${seed} ${man}: ${sim.endReason}`);
      assert.ok(cleanOf(res), `seed ${seed} ${man}: ${res.ticks}/${res.possible}, ${failsOf(res)}`);
    }
  });
}

test("a lane-change follower does not need hard braking", SKIP, () => {
  const W = host();
  for (const man of ["3pt", "park"]) {
    let minAcc = 0, seen = false, started = false, worst = null;
    const { sim } = drive({ seed: 3, man, each: s => {
      if (s.scorer.st.lcT != null && !started) {
        started = true;
        assert.equal(s.scorer.st.mergeT, s.scorer.st.lcT, "the merge window starts as the car leaves its lane");
      }
      if (s.scorer.st.lcT == null && !(s.scorer.st.mergeT && s.t - s.scorer.st.mergeT < 5)) return;
      if (W.DRVZONES.legPos(s).leg !== 3) return;
      for (const a of s.ai) if (a.leadIsPlayer && a.live.acc < 0) { seen = true; if (a.live.acc < minAcc) { minAcc = a.live.acc; worst = { t: s.t, x: a.live.x, px: s.p.x, av: a.live.v, pv: s.p.v }; } }
    } });
    assert.equal(sim.endReason, "done");
    assert.ok(started, `${man}: the lane change started`);
    assert.ok(seen, `${man}: the follower was observed after the lane change began`);
    assert.ok(minAcc > -3.5, `${man}: the follower braked at ${minAcc.toFixed(2)} m/s²: ${JSON.stringify(worst)}`);
  }
});

test("not yielding to the zebra pedestrian fails from either side", SKIP, () => {
  const W = host();
  for (const side of ["W", "E"]) {
    let seed = 1;
    while (new W.DRVZONES.Course(new W.DRVSIM.Sim({ seed }), { manoeuvre: "3pt" }).v.zebraSide !== side) seed++;
    const { res } = drive({ seed, fault: { noZebra: true }, until: fails => !!fails[2] });
    assert.match(whys(res, 2), /斑马线/, `${side} side, seed ${seed}: ${failsOf(res)}`);
  }
});

test("the variation is deterministic per seed and really varies across seeds", SKIP, () => {
  const W = host(), Z = W.DRVZONES;
  const of = seed => { const sim = new W.DRVSIM.Sim({ seed }); const c = new Z.Course(sim, {}); return { man: c.manoeuvreKind, v: c.v }; };
  assert.deepEqual(of(9), of(9), "the same seed builds the same drive");
  const pinned = new Z.Course(new W.DRVSIM.Sim({ seed: 9 }), { manoeuvre: "angle" });
  assert.deepEqual(pinned.v, of(9).v, "pinning the manoeuvre does not reshuffle the traffic");
  const all = Array.from({ length: 24 }, (_, i) => of(i + 1));
  const distinct = k => new Set(all.map(a => JSON.stringify(a.v[k]))).size;
  assert.equal(new Set(all.map(a => a.man)).size, 3, "all three manoeuvres are drawn");
  assert.equal(distinct("headOn"), 2, "some drives have the head-on drift and some do not");
  assert.equal(distinct("zebraSide"), 2, "the pedestrian comes from either side");
  for (const k of ["doorU", "zebraD", "bikeV", "ambBack", "lights"]) assert.ok(distinct(k) >= 12, `${k} varies (${distinct(k)} values)`);
});

test("the head-on car in the blind bend really crosses into the learner's lane", SKIP, () => {
  const W = host(), Z = W.DRVZONES;
  let seed = 1; while (!new Z.Course(new W.DRVSIM.Sim({ seed }), { manoeuvre: "3pt" }).v.headOn) seed++;
  let maxLat = 0, markedWrongSide = false;
  const { sim, res } = drive({ seed, each: s => { const st = s.zones.scene.bend; if (st && st.car) { maxLat = Math.max(maxLat, st.car.lat); if (st.car.lat > 1.5 && st.car.wrongSide) markedWrongSide = true; } } });
  const ev = sim.events.find(e => e.type === "hazard" && e.id === "bend");
  assert.ok(ev && ev.headOn, "the bend hazard ran and was flagged head-on");
  // its lane centre is 1.75 m from the centre line and the car is 1.8 m wide: lat 1.7 puts ~0.85 m of it in our lane
  assert.ok(maxLat >= 1.7, `drift reached lat ${maxLat.toFixed(2)} m`);
  assert.ok(markedWrongSide, "the drifting car is marked as being on the wrong side");
  assert.ok(cleanOf(res), `keeping left avoids it: ${failsOf(res)}`);
});

test("a wrong-side oncoming collision is attributed to the other driver", SKIP, () => {
  const W = host(), D = W.DRVWORLD, g = D.geo;
  const collision = (wrongSide, learnerWrongSide = false) => {
    const sim = new W.DRVSIM.Sim({ seed: 1 });
    const q = g.pathAt(D.EDGES.eA2.P, 200), lat = learnerWrongSide ? 1.75 : -1.75;
    Object.assign(sim.p, { x: q.x + Math.cos(q.h) * lat, z: q.z - Math.sin(q.h) * lat, h: q.h, v: 5 });
    sim.ai.push({ id: "oncoming", kind: "car", L: 4.5, W: 1.8, v0: 5, wrongSide,
      live: { x: sim.p.x + 2 * Math.sin(q.h), z: sim.p.z + 2 * Math.cos(q.h), h: g.wrap(q.h + Math.PI), v: 5 } });
    sim.collide();
    return sim.events.find(e => e.type === "collision");
  };
  assert.equal(collision(true).atFault, false);
  assert.equal(collision(false).atFault, true);
  assert.equal(collision(true, true).atFault, true, "a learner who crosses the centre line causes the crash");
});

test("zebra yielding is judged until the learner fully clears the crossing", SKIP, () => {
  const W = host(), D = W.DRVWORLD;
  const sim = new W.DRVSIM.Sim({ seed: 1 }), sc = new W.DRVSCORE.Scorer(sim);
  const zc = 240 + D.EDGES.eB2.zebra, w = D.EDGES.eB2.hw;
  const ped = { id: "late-ped", d: 3, P: { L: 12 }, live: { x: 240 - w - 1, z: zc } };
  sim.peds.push(ped); sc.st.haz.zebra = { ev: { ped: ped.id, zebraZ: zc } };
  Object.assign(sim.p, { z: zc - 0.5, h: 0, v: 2 });
  sc.zebraAndBat();
  assert.ok(!sc.fails[2], "the pedestrian is still on the footpath");
  ped.live.x = 240 - w + 1; sim.p.z = zc + 0.8;
  sc.zebraAndBat();
  assert.match(sc.fails[2]?.[0].why || "", /斑马线/, "the pedestrian entered while the learner still occupied the crossing");
});

// ---- angle park (Manual C8 3.1-3.5, fail items 3 and 17) ----
test("angle park: the kerb distance is pinned either side of 0.5 m and 1 m (Manual C8 3.2, D21)", SKIP, () => {
  const near = drive({ man: "angle", fault: { angleGap: 0.7 } }).res;
  assert.ok(!near.fails[17], `0.7 m is a P circle, not a fail: ${failsOf(near)}`);
  assert.ok(near.log.some(e => e.kind === "circle" && e.col === "P" && /车头离路缘 0\.[67]/.test(e.why)), failsOf(near));
  const far = drive({ man: "angle", fault: { angleGap: 1.15 } }).res;
  assert.ok(far.fails[17], `1.15 m out fails item 17: ${failsOf(far)}`);
  assert.equal(far.pass, false);
});
test("angle park: a front tyre over the kerb is fail item 3; the bumper over it is not (Manual C8 3.2a, 3.5)", SKIP, () => {
  const ok = drive({ man: "angle" }).res; // the careful drive parks with the bumper 0.2 m over the kerb
  assert.ok(!ok.fails[3] && !ok.fails[17], failsOf(ok));
  const over = drive({ man: "angle", fault: { angleGap: -1.0 } }).res;
  assert.match(whys(over, 3), /斜角停车：前轮开上路缘/, `the parked position itself is judged: ${failsOf(over)}`);
});
test("angle park: off the bay centre line it scores P for the lines (Manual C8 3.4)", SKIP, () => {
  const res = drive({ man: "angle", fault: { angleSide: 0.6 } }).res;
  assert.ok(res.log.some(e => e.kind === "circle" && e.col === "P" && /车位线/.test(e.why)), failsOf(res));
  assert.ok(!res.fails[17]);
});
test("angle park: the angle and the bay are judged from the parked event (Manual C8 3.1)", SKIP, () => {
  const W = host(), SC = W.DRVSCORE;
  const sim = new W.DRVSIM.Sim({ seed: 1 });
  const sc = new SC.Scorer(sim);
  sim.emit({ type: "manoeuvre", phase: "start", kind: "angle" });
  sim.emit({ type: "manoeuvre", phase: "parked", kind: "angle", moves: 1, bay: 3, target: 2, angle: (SC.SELF.bayAngleDeg + 3) * Math.PI / 180, over: 0, bumper: 0.1, wheel: 0.5 });
  const why = sc.result().log.filter(e => e.kind === "circle").map(e => e.why).join(" | ");
  assert.match(why, /夹角/);
  assert.match(why, /指定的车位/);
  const sim2 = new W.DRVSIM.Sim({ seed: 1 }), sc2 = new SC.Scorer(sim2);
  sim2.emit({ type: "manoeuvre", phase: "parked", kind: "angle", moves: 1, bay: 2, target: 2, angle: (SC.SELF.bayAngleDeg - 3) * Math.PI / 180, over: 0, bumper: 0.1, wheel: 0.5 });
  assert.equal(sc2.result().log.filter(e => e.kind === "circle").length, 0, "inside every tolerance: no circle");
});
test("angle park: light tyre brushing is allowed, contact is a P circle, mounting fails", SKIP, () => {
  const W = host();
  const check = wheel => {
    const sim = new W.DRVSIM.Sim({ seed: 1 });
    const sc = new W.DRVSCORE.Scorer(sim);
    sim.emit({ type: "manoeuvre", phase: "parked", kind: "angle", moves: 1, bay: 2, target: 2, angle: 0, over: 0, bumper: 0.1, wheel });
    return sc.result();
  };
  assert.ok(!check(-0.04).log.some(e => /前轮碰到/.test(e.why)));
  assert.ok(check(-0.06).log.some(e => e.kind === "circle" && e.col === "P" && /前轮碰到/.test(e.why)));
  assert.ok(check(-0.35).fails[3]);
});
test("angle park starts only on a turn into the bays and can be abandoned", SKIP, () => {
  const W = host(), D = W.DRVWORLD, Z = W.DRVZONES;
  const sim = new W.DRVSIM.Sim({ seed: 1 }), course = new Z.Course(sim, { manoeuvre: "angle" });
  const scene = Z.SCENES.find(s => s.id === "man"), st = { kind: "angle", phase: "approach", moves: [], dir: 0 };
  Object.assign(sim.p, { x: D.BAYS.aisle, z: D.BAYS.z[2], h: Math.PI, v: 2 });
  scene.update(sim, course, st);
  assert.equal(st.phase, "approach", "driving south beside the bays is not a park");
  sim.p.h = D.BAYS.h;
  scene.update(sim, course, st);
  assert.equal(st.phase, "park", "turning into a bay starts the park");
  st.phaseT = sim.t - 3;
  Object.assign(sim.p, { x: D.BAYS.aisle - 0.8, h: Math.PI, v: 2 });
  assert.equal(scene.update(sim, course, st), true);
  assert.equal(st.phase, "done");
  assert.equal(sim.manoeuvre, false);
});
test("an incomplete manoeuvre is abandoned after six changes (Manual C25)", SKIP, () => {
  const W = host(), Z = W.DRVZONES;
  const scene = Z.SCENES.find(s => s.id === "man");
  for (const kind of ["angle", "park", "3pt"]) {
    const sim = new W.DRVSIM.Sim({ seed: 1 }), course = new Z.Course(sim, { manoeuvre: kind });
    const st = { kind, phase: kind === "3pt" ? "turn" : "park", moves: Array(7).fill({}), dir: 1 };
    sim.manoeuvre = true; sim.p.v = 1;
    assert.equal(scene.update(sim, course, st), true, `${kind}: officer refused a seventh attempt`);
    assert.equal(st.phase, "done");
    assert.ok(sim.events.some(e => e.type === "manoeuvre" && e.phase === "abandoned"));
  }
  const sim = new W.DRVSIM.Sim({ seed: 1 }), course = new Z.Course(sim, { manoeuvre: "3pt" });
  const st = { kind: "3pt", phase: "turn", moves: Array(6).fill({}), dir: 1 };
  Object.assign(sim.p, { h: Math.PI, v: 2, x: 240 });
  assert.equal(scene.update(sim, course, st), true, "completion on movement six is allowed");
  assert.ok(sim.events.some(e => e.type === "manoeuvre" && e.phase === "done"));
  assert.ok(!sim.events.some(e => e.type === "manoeuvre" && e.phase === "abandoned"));
  const stopped = new W.DRVSIM.Sim({ seed: 1 }), stoppedSt = { kind: "3pt", phase: "turn", moves: Array(6).fill({}), dir: 1 };
  assert.equal(scene.update(stopped, new Z.Course(stopped, { manoeuvre: "3pt" }), stoppedSt), true, "six stopped movements without completion are abandoned");
});
test("the three-point-turn court is clear and angle scenery cannot be mistaken for the white exercise car", SKIP, () => {
  const W = host(), D = W.DRVWORLD, Z = W.DRVZONES;
  const turn = new W.DRVSIM.Sim({ seed: 1 }); new Z.Course(turn, { manoeuvre: "3pt" });
  assert.ok(!turn.ai.some(a => a.parked && D.inBayArea(a.live.x, a.live.z)));
  const park = new W.DRVSIM.Sim({ seed: 1 }), course = new Z.Course(park, { manoeuvre: "angle" });
  const scenery = park.ai.filter(a => a.parked && D.inBayArea(a.live.x, a.live.z) && a !== course.bayCar);
  assert.ok(scenery.length > 0);
  assert.ok(scenery.every(a => !a.col || Math.min(...a.col) < 200));
});
test("a tyre over the kerb during a manoeuvre is fail item 3 (Guide p.22)", SKIP, () => {
  const W = host(), D = W.DRVWORLD;
  const sim = new W.DRVSIM.Sim({ seed: 1 });
  sim.scorer = new W.DRVSCORE.Scorer(sim);
  const q = D.geo.pathAt(D.lane("eB3", 1, 0), 40), e = D.EDGES.eB3;
  // across the court facing west, nose 1.5 m past the west kerb line: the front tyres (0.9 m behind the nose) are
  // 0.6 m past it, beyond the 0.3 m kerbMountM
  Object.assign(sim.p, { x: 240 - e.hw - 1.5 + 2.25, z: q.z, h: -Math.PI / 2, v: 0, gear: "D", belt: true });
  sim.manoeuvre = true; sim.scorer.st.departed = true;
  sim.step(1 / 60);
  assert.ok(sim.scorer.result().fails[3], "front tyres beyond the kerb");
});
test("the kerb is still judged after the car leaves the road locator", SKIP, () => {
  const W = host(), D = W.DRVWORLD;
  const sim = new W.DRVSIM.Sim({ seed: 1 }), sc = new W.DRVSCORE.Scorer(sim);
  const e = D.EDGES.eB3, q = D.geo.pathAt(e.P, 40);
  sim.lastEdge = e.id; sim.manoeuvre = true;
  Object.assign(sim.p, { x: q.x + Math.cos(q.h) * (e.hw + D.FOOT + 3), z: q.z - Math.sin(q.h) * (e.hw + D.FOOT + 3), h: q.h });
  assert.ok(!sim.loc()?.edge, "the car is beyond the road locator");
  sim.scorer = sc; sc.st.departed = true; sim.p.belt = true;
  sim.step(1 / 60);
  assert.ok(sc.fails[3], "the last known road still provides the kerb reference");
});

test("a crash the learner did not cause terminates the test (Guide p.37)", SKIP, () => {
  const W = host();
  const sim = new W.DRVSIM.Sim({ seed: 1 });
  sim.scorer = new W.DRVSCORE.Scorer(sim);
  sim.emit({ type: "collision", what: "car", atFault: false });
  const res = sim.scorer.result();
  assert.equal(sim.endReason, "terminated");
  assert.ok(res.terminated && !res.immediate);
  assert.ok(!res.fails[3], "no fail item for a crash someone else caused");
  assert.equal(res.pass, false);
});
