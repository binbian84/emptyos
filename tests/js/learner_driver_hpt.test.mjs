/* learner-driver — the six HPT items added 2026-11: when each is safe or due, and what the learner can see.
 *
 * Gap items are scored against the intervals in which `check` says the manoeuvre is safe, sampled every 0.05 s
 * exactly as pages/app.js `safeIntervals` does. The multi-direction items are safe only when EVERY direction clears
 * its own minimum gap from the Hazard Perception Handbook: crossing needs 3 s to the right and 4 s to the left
 * (p.46-47); a right turn from a side street 4 s to the right and 6 s to the left (p.40); a right turn at a cross
 * intersection adds 4 s to the front (p.41). In every clip the RIGHT figure is pinned from both sides: a moment
 * just short of it is refused and a moment just past it accepted, the other directions clear. The left and front
 * figures are pinned from below only (a moment short of the figure is refused with everything else clear); no
 * clip has a car arriving just past those figures while the rest is clear, so a check that asked slightly too
 * much on the left or the front would pass here.
 *
 * A clip is only fair if the learner can see what decides the answer, and the camera turns on a fixed schedule.
 * So the tests also follow the camera: whenever a touch would be refused, a vehicle it is refused for must have
 * been on screen in the last 1.5 s. A slow item's window is tied to its cue: for the hidden-hazard items, the
 * moment the hazard comes into view; for the sign item, a distance from the sign taken from an item already in
 * the pool. Window lengths are this simulator's own model.
 *
 * Runs the SHIPPED engine.js + scenarios.js (browser globals, pure at load). `learner-driver` is a personal app
 * (apps/personal/ is gitignored), so every case skips where it is absent.
 */

import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { REPO_ROOT } from "./shim.mjs";

const DIR = "apps/personal/learner-driver/pages/";
const FILES = ["engine", "scenarios"].map(f => DIR + f + ".js");
const PRESENT = FILES.every(f => fs.existsSync(path.join(REPO_ROOT, f)));
const SKIP = { skip: !PRESENT && "apps/personal absent" };

let H = null;
function host() {
  if (H) return H;
  globalThis.window = globalThis;
  for (const f of FILES) vm.runInThisContext(fs.readFileSync(path.join(REPO_ROOT, f), "utf8"), { filename: f });
  return (H = globalThis);
}
const item = id => {
  const sc = host().HPTSCN.list.find(s => s.id === id);
  assert.ok(sc, `scenario ${id} is in the pool`);
  return sc;
};
const state = (e, t) => host().HPTENG.entState(e, t);
const r2 = v => Math.round(v * 100) / 100;
function safeIntervals(sc, B) {
  const iv = [];
  let cur = null;
  for (let t = sc.gapFrom || 0; t <= sc.dur + 1e-9; t += 0.05) {
    const ok = sc.check(t, B.W, B.ego).safe;
    if (ok && !cur) cur = [t, t];
    if (ok) cur[1] = t;
    if (!ok && cur) { iv.push(cur); cur = null; }
  }
  if (cur) iv.push(cur);
  return iv.map(([a, b]) => [r2(a), r2(b)]);
}
// what a check reports at time t, keyed by vehicle id: { secs, need }
function labels(sc, t) {
  const B = sc.build(), r = sc.check(t, B.W, B.ego), out = { safe: r.safe };
  for (const l of r.lab) out[l.e.id] = { secs: l.secs, need: l.need };
  return out;
}
// Is the vehicle inside the picture at time t? Same camera as pages/app.js `draw`: at the driver's seat, turned by
// the item's yaw schedule, with the item's field of view. A 0.03 rad margin keeps a car on the very edge out.
function inView(B, e, t) {
  const g = B.ego, yaw = host().HPTENG.keyLerp(g.yaw, t), s = state(e, t);
  const dx = s.x - (g.x + g.cam), dz = s.z - (g.z + g.P.s(t));
  let a = Math.atan2(dx, dz) - yaw;
  a = Math.atan2(Math.sin(a), Math.cos(a));
  return Math.abs(a) < g.fov * Math.PI / 360 - 0.03 && Math.hypot(dx, dz) < 450;
}
const seenWithin = (B, e, t, back) => { for (let u = t; u >= Math.max(0, t - back) - 1e-9; u -= 0.05) if (inView(B, e, u)) return true; return false; };

test("the scenario pool is loaded and every id is unique", SKIP, () => {
  const list = host().HPTSCN.list, ids = list.map(s => s.id);
  assert.equal(new Set(ids).size, ids.length);
  assert.equal(list.filter(s => s.practice).length, 2);
  for (const id of ["g-cross", "g-rt-tee", "g-rt-cross", "s-truck", "s-siren", "s-bend"]) assert.ok(ids.includes(id), id);
});

test("an exam can still be drawn: at least 6 gap and 6 slow items outside the practice pair", SKIP, () => {
  const pool = host().HPTSCN.list.filter(s => !s.practice);
  assert.ok(pool.length >= 15);
  assert.ok(pool.filter(s => s.type === "gap").length >= 6);
  assert.ok(pool.filter(s => s.type === "slow").length >= 6);
});

// ---------- the two-direction gap items ----------

test("two-direction items: 'right' traffic is on the driver's right in the near lane, 'left' in the far lane", SKIP, () => {
  // Traffic keeps left; the learner waits south of the main road looking along +z, so the driver's right is +x.
  for (const id of ["g-cross", "g-rt-tee"]) {
    const B = item(id).build(), ents = B.W.ents.filter(e => /^[we]\d$/.test(e.id || ""));
    assert.ok(ents.length >= 6, id);
    assert.ok(B.ego.z < -3.5, `${id}: the learner is south of the road`);
    for (const e of ents) {
      const fromRight = e.id[0] === "w";
      assert.equal(e.x > 0, fromRight, `${id} ${e.id} starts on the ${fromRight ? "right" : "left"}`);
      assert.equal(Math.sign(Math.sin(e.h)), fromRight ? -1 : 1, `${id} ${e.id} travels toward the junction`);
      assert.equal(e.z, fromRight ? -1.75 : 1.75, `${id} ${e.id} is in its keep-left lane`);
    }
  }
});

test("g-cross is safe once: after the last early car has gone, until the next car from the right is 3 s away", SKIP, () => {
  const sc = item("g-cross"), iv = safeIntervals(sc, sc.build());
  assert.equal(iv.length, 1, JSON.stringify(iv));
  assert.ok(iv[0][0] > 11.0 && iv[0][0] < 11.6, `opens at ${iv[0][0]}`);
  assert.ok(iv[0][1] - iv[0][0] >= 0.9, "long enough for app.js to count it as a gap the learner could take");
  assert.ok(iv[0][1] < sc.dur - 1, `closes again before the end, at ${iv[0][1]}`);
});

test("g-cross: 3.7 s to the left is refused although the right is clear (left needs 4 s)", SKIP, () => {
  const l = labels(item("g-cross"), 6.3);
  assert.equal(l.safe, false);
  assert.equal(l.e1, undefined, "the second car from the left has already gone");
  assert.ok(l.e2.secs > 3.6 && l.e2.secs < 4, `left car at ${l.e2.secs}`);
  assert.equal(l.e2.need, 4);
  assert.ok(l.w2.secs >= 3, `right car at ${l.w2.secs}`);
  assert.equal(l.w2.need, 3);
});

test("g-cross: the right figure is 3 s: 3.2 s is accepted and 2.8 s refused, the left clear both times", SKIP, () => {
  const ok = labels(item("g-cross"), 13.2), no = labels(item("g-cross"), 13.6);
  assert.equal(ok.safe, true);
  assert.ok(ok.w3.secs > 3 && ok.w3.secs < 3.3, `right car at ${ok.w3.secs}`);
  assert.equal(no.safe, false);
  assert.ok(no.w3.secs > 2.7 && no.w3.secs < 3, `right car at ${no.w3.secs}`);
  for (const l of [ok, no]) assert.ok(l.e3.secs >= 4 && l.e2 === undefined, `left clear, next at ${l.e3.secs}`);
});

test("g-cross: a car arriving from the right is refused although the left is clear", SKIP, () => {
  const l = labels(item("g-cross"), 10.7);
  assert.equal(l.safe, false);
  assert.ok(l.w2.secs < 3, `right car at ${l.w2.secs}`);
  assert.ok(l.e3.secs >= 4, `left car at ${l.e3.secs}`);
  assert.equal(l.e2, undefined, "the third car from the left has already gone");
});

test("g-rt-tee is safe once: after the late car from the right has gone, until the next one is 4 s away", SKIP, () => {
  const sc = item("g-rt-tee"), iv = safeIntervals(sc, sc.build());
  assert.equal(iv.length, 1, JSON.stringify(iv));
  assert.ok(iv[0][0] > 15.2 && iv[0][0] < 15.8, `opens at ${iv[0][0]}`);
  assert.ok(iv[0][1] - iv[0][0] >= 0.9, "long enough for app.js to count it as a gap the learner could take");
  assert.ok(iv[0][1] < sc.dur - 1, `closes again before the end, at ${iv[0][1]}`);
});

test("g-rt-tee: 5 s to the left is refused although the right is clear (left needs 6 s, not 4)", SKIP, () => {
  const l = labels(item("g-rt-tee"), 9.0);
  assert.equal(l.safe, false);
  assert.equal(l.e1, undefined, "the second car from the left has already gone");
  assert.ok(l.e2.secs > 4 && l.e2.secs < 6, `left car at ${l.e2.secs}`);
  assert.equal(l.e2.need, 6);
  assert.ok(l.w1.secs >= 4, `right car at ${l.w1.secs}`);
  assert.equal(l.w1.need, 4);
});

test("g-rt-tee: the right figure is 4 s: 4.2 s is accepted and 3.8 s refused, the left clear both times", SKIP, () => {
  const ok = labels(item("g-rt-tee"), 17.2), no = labels(item("g-rt-tee"), 17.6);
  assert.equal(ok.safe, true);
  assert.ok(ok.w2.secs > 4 && ok.w2.secs < 4.3, `right car at ${ok.w2.secs}`);
  assert.equal(no.safe, false);
  assert.ok(no.w2.secs > 3.7 && no.w2.secs < 4, `right car at ${no.w2.secs}`);
  for (const l of [ok, no]) assert.ok(l.e3.secs >= 6 && l.e2 === undefined, `left clear, next at ${l.e3.secs}`);
});

test("g-rt-tee: the late car from the right is refused although the left is clear", SKIP, () => {
  const l = labels(item("g-rt-tee"), 14.7);
  assert.equal(l.safe, false);
  assert.ok(l.w1.secs < 4, `right car at ${l.w1.secs}`);
  assert.ok(l.e3.secs >= 6, `left car at ${l.e3.secs}`);
});

// ---------- g-rt-cross: a right turn at a cross intersection, 4 s right / 6 s left / 4 s front (p.41-42) ----------

test("g-rt-cross: traffic comes from the right, from the left, and from the road opposite, each in its keep-left lane", SKIP, () => {
  const B = item("g-rt-cross").build(), by = B.W.byId;
  for (const id of ["w0", "w1"]) assert.ok(by[id].x > 0 && by[id].z === -1.75 && Math.sin(by[id].h) < -0.9, `${id} comes from the right in the near lane`);
  for (const id of ["e0", "e1"]) assert.ok(by[id].x < 0 && by[id].z === 1.75 && Math.sin(by[id].h) > 0.9, `${id} comes from the left in the far lane`);
  // the road opposite: north of the junction, heading south, on ITS left, which is the learner's right-hand side
  for (const id of ["n0", "n1"]) assert.ok(by[id].z > 10 && by[id].x === 1.75 && Math.cos(by[id].h) < -0.9, `${id} comes from the road opposite`);
  assert.ok(B.ego.x < 0 && B.ego.z < -3.5 && B.ego.ind === "R");
});

test("g-rt-cross is safe once: after the car from the left has gone, until the next car from the right is 4 s away", SKIP, () => {
  const sc = item("g-rt-cross"), iv = safeIntervals(sc, sc.build());
  assert.equal(iv.length, 1, JSON.stringify(iv));
  assert.ok(iv[0][0] > 12.2 && iv[0][0] < 12.9, `opens at ${iv[0][0]}`);
  assert.ok(iv[0][1] - iv[0][0] >= 0.9, "long enough for app.js to count it as a gap the learner could take");
  assert.ok(iv[0][1] < sc.dur - 1, `closes again before the end, at ${iv[0][1]}`);
});

test("g-rt-cross: 3.8 s to the front is refused although both sides are clear (front needs 4 s)", SKIP, () => {
  const l = labels(item("g-rt-cross"), 2.5);
  assert.equal(l.safe, false);
  assert.equal(l.w0, undefined, "the first car from the right has already gone");
  assert.ok(l.n0.secs > 3.6 && l.n0.secs < 4, `front car at ${l.n0.secs}`);
  assert.equal(l.n0.need, 4);
  assert.ok(l.w1.secs >= 4 && l.e0.secs >= 6, "right and left are clear");
});

test("g-rt-cross: 5 s to the left is refused although the right and the front are clear (left needs 6 s, not 4)", SKIP, () => {
  const l = labels(item("g-rt-cross"), 7.1);
  assert.equal(l.safe, false);
  assert.equal(l.n0, undefined, "the car from the front has already gone");
  assert.ok(l.e0.secs > 4 && l.e0.secs < 6, `left car at ${l.e0.secs}`);
  assert.equal(l.e0.need, 6);
  assert.ok(l.w1.secs >= 4 && l.n1.secs >= 4, "right and front are clear");
});

test("g-rt-cross: the right figure is 4 s: 4.1 s is accepted and 3.8 s refused, left and front clear both times", SKIP, () => {
  const ok = labels(item("g-rt-cross"), 14.1), no = labels(item("g-rt-cross"), 14.4);
  assert.equal(ok.safe, true);
  assert.ok(ok.w1.secs > 4 && ok.w1.secs < 4.2, `right car at ${ok.w1.secs}`);
  assert.equal(no.safe, false);
  assert.ok(no.w1.secs > 3.7 && no.w1.secs < 4, `right car at ${no.w1.secs}`);
  for (const l of [ok, no]) assert.ok(l.e1.secs >= 6 && l.n1.secs >= 4 && l.e0 === undefined, "left and front clear");
});

test("g-rt-cross: every car runs at the zone's 60 km/h, so the handbook's 70 m and 100 m hold on screen", SKIP, () => {
  const sc = item("g-rt-cross"), B = sc.build();
  assert.equal(sc.zone, 60);
  for (const id of ["w0", "w1", "e0", "e1", "n0", "n1"]) assert.ok(Math.abs(B.W.byId[id].P.v(0) * 3.6 - 60) < 0.5, `${id} at ${B.W.byId[id].P.v(0) * 3.6} km/h`);
});

test("g-rt-cross: the road opposite stays out of the answer while the gap is open", SKIP, () => {
  // The camera is on the right-hand road for the whole gap, so nothing from the front may be near enough to matter.
  const sc = item("g-rt-cross"), B = sc.build(), open = safeIntervals(sc, B)[0];
  for (let t = open[0]; t <= open[1] + 1e-9; t += 0.1) {
    const l = sc.check(t, B.W, B.ego).lab.find(x => x.e.id === "n1");
    assert.ok(!l || l.secs >= 10, `the next car opposite is ${l && l.secs.toFixed(1)} s away at t=${t.toFixed(1)}`);
  }
});

for (const id of ["g-cross", "g-rt-tee", "g-rt-cross"]) {
  test(`${id}: a touch is never refused for a car the learner has not been shown`, SKIP, () => {
    const sc = item(id), B = sc.build(), open = safeIntervals(sc, B)[0];
    for (let t = 0.5; t <= sc.dur + 1e-9; t += 0.1) {
      const r = sc.check(t, B.W, B.ego);
      if (r.safe) continue;
      const short = r.lab.filter(l => l.secs < l.need);
      assert.ok(short.length > 0, `refused at ${t.toFixed(1)} with a reason`);
      assert.ok(short.some(l => seenWithin(B, l.e, t, 1.5)),
        `at t=${t.toFixed(1)} the refusal is for ${short.map(l => l.e.id)} and none was on screen in the last 1.5 s`);
    }
    // and the car that ends the safe interval is on screen for the whole of it
    const closer = sc.check(open[1] + 0.1, B.W, B.ego).lab.filter(l => l.secs < l.need).map(l => l.e);
    assert.equal(closer.length, 1, "one car closes the gap");
    for (let t = open[0]; t <= open[1]; t += 0.1) assert.ok(inView(B, closer[0], t), `${closer[0].id} in view at t=${t.toFixed(1)}`);
  });

  test(`${id}: the camera looks right, then left, then right again, and the Give Way sign is out of the left view`, SKIP, () => {
    const B = item(id).build(), yaw = t => host().HPTENG.keyLerp(B.ego.yaw, t), open = safeIntervals(item(id), B)[0];
    assert.ok(yaw(0) > 0.5, "starts looking right");
    assert.ok(yaw(open[0] - 6) < -0.5, "is looking left well before the gap");
    assert.ok(yaw(open[0]) > 0.5, "is looking right when the gap opens");
    const sign = B.W.statics.find(s => s.t === "giveway");
    assert.ok(sign && sign.z < B.ego.z - 2, "the sign stands behind the driver's shoulder");
  });
}

test("g-rt-cross: the camera faces the road opposite while the car from it decides the answer", SKIP, () => {
  const sc = item("g-rt-cross"), B = sc.build(), n0 = B.W.byId.n0;
  for (let t = 2.7; t <= 6.0; t += 0.1) {
    assert.ok(Math.abs(host().HPTENG.keyLerp(B.ego.yaw, t)) < 0.05, `looking straight ahead at t=${t.toFixed(1)}`);
    assert.ok(inView(B, n0, t), `the car opposite is on screen at t=${t.toFixed(1)}`);
  }
});

// ---------- s-bend: slow before a curve (p.26) ----------

test("s-bend: the curve sign and its advisory speed stand before the bend, and the window opens while the sign is ahead", SKIP, () => {
  const sc = item("s-bend"), B = sc.build(), w = sc.win, z = t => B.ego.z + B.ego.P.s(t);
  const sign = B.W.statics.find(s => s.t === "warn" && /CURVE/.test(s.txt));
  const plate = B.W.statics.find(s => s.t === "rect" && String(s.txt).startsWith(sc.advisory + "\n"));
  assert.ok(sign && plate && plate.z === sign.z && plate.x === sign.x, "a curve warning sign with an advisory speed plate on the same post");
  assert.ok(plate.ht < sign.ht - 1, "the plate hangs below the diamond");
  assert.ok(sign.x < B.ego.x, "on the learner's side of the road (traffic keeps left)");
  assert.ok(B.W.bendZ - sign.z >= 100, `the sign stands ${B.W.bendZ - sign.z} m before the bend`);
  // s-roo, the warning-sign item already in the pool, opens with its sign 112 m ahead; this one opens alike
  const roo = item("s-roo"), Br = roo.build(), rooSign = Br.W.statics.find(s => s.t === "warn");
  const rooAhead = rooSign.z - (Br.ego.z + Br.ego.P.s(roo.win.on)), ahead = sign.z - z(w.on);
  assert.ok(Math.abs(ahead - rooAhead) <= 5, `the sign is ${Math.round(ahead)} m ahead when the window opens, s-roo's ${Math.round(rooAhead)} m`);
  // "good" ends a car-length or two short of the sign, "late" at the sign
  assert.ok(sign.z - z(w.good) >= 10 && sign.z - z(w.good) <= 30, `good ends ${Math.round(sign.z - z(w.good))} m before the sign`);
  assert.ok(Math.abs(z(w.late) - sign.z) <= 5, `late ends ${Math.round(z(w.late) - sign.z)} m past the sign`);
  assert.ok(0 < w.on && w.on < w.good && w.good < w.late && w.late < sc.dur);
});

test("s-bend: the arc joins the straight, and the chevrons stand outside it", SKIP, () => {
  const W = item("s-bend").build().W, cx = W.bendR, cz = W.bendZ, rad = p => Math.hypot(p[0] - cx, p[1] - cz);
  const arc = W.ground.filter(g => g.pts.every(p => p[1] >= cz - 1e-6) && g.pts.some(p => p[1] > cz + 1));
  assert.ok(arc.some(g => g.pts.some(p => Math.abs(p[1] - cz) < 1e-6 && Math.abs(p[0]) <= 5.6)), "an arc piece starts on the end of the straight");
  for (const g of arc) for (const p of g.pts) assert.ok(Math.abs(rad(p) - cx) <= 5.6, "every arc piece keeps to the road's width about the same centre");
  const chev = W.statics.filter(s => s.t === "rect" && s.txt === ">>");
  assert.equal(chev.length, 3);
  for (const s of chev) assert.ok(rad([s.x, s.z]) > cx + 5.5 && s.z > cz, "a chevron stands outside the bend, beyond the shoulder");
});

test("s-bend: the learner is down to the advisory speed, and still on the straight, when the clip ends", SKIP, () => {
  const sc = item("s-bend"), B = sc.build();
  assert.equal(sc.zone, 80);
  assert.ok(Math.abs(B.ego.P.v(0) * 3.6 - sc.zone) < 0.5, "starts at the speed limit");
  assert.ok(B.ego.P.v(sc.dur) * 3.6 <= sc.advisory + 0.5, `ends at ${Math.round(B.ego.P.v(sc.dur) * 3.6)} km/h`);
  assert.ok(B.ego.z + B.ego.P.s(sc.dur) < B.W.bendZ - 50, "the clip ends before the bend, where this car could not follow the road");
  // the road really does leave the straight: some ground lies well to the right of the lane beyond the bend
  const beyond = B.W.ground.filter(g => g.pts.every(p => p[1] >= B.W.bendZ));
  assert.ok(beyond.length >= 10 && beyond.some(g => g.pts.every(p => p[0] > 20)), "the bend is drawn, curving to the right");
});

// ---------- the two slow items with a hidden hazard ----------

for (const id of ["s-truck", "s-siren"]) {
  test(`${id}: the window is ordered, inside the clip, and its good and late spans are of ordinary length`, SKIP, () => {
    const sc = item(id), w = sc.win;
    assert.ok(0 < w.on && w.on < w.good && w.good < w.late && w.late < sc.dur, JSON.stringify(w));
    assert.ok(w.good - w.on >= 1 && w.good - w.on <= 2.2, `good lasts ${r2(w.good - w.on)} s`);
    assert.ok(w.late - w.good >= 0.5 && w.late - w.good <= 1.5, `late lasts ${r2(w.late - w.good)} s`);
    const B = sc.build();
    assert.ok(sc.hz.length > 0);
    for (const h of sc.hz) assert.ok(B.W.byId[h], `hazard ${h} exists in the world`);
  });
}

// how much of the stopped car shows past the truck: the truck's rear face screens a wedge of road behind it, bounded
// by the sight lines from the driver's seat past its two rear corners
function truckScreen(B, t) {
  const tk = B.W.byId.tk, bd = B.W.byId.bd, s = state(tk, t), ez = B.ego.z + B.ego.P.s(t);
  const eye = B.ego.x + B.ego.cam, k = (bd.z - ez) / (s.z - tk.L / 2 - ez);
  const leftX = eye + (s.x - tk.W / 2 - eye) * k, rightX = eye + (s.x + tk.W / 2 - eye) * k;
  return { hidden: bd.x - bd.W / 2 > leftX && bd.x + bd.W / 2 < rightX };
}

test("s-truck: the learner starts a full 3 seconds behind the truck", SKIP, () => {
  const B = item("s-truck").build(), tk = B.W.byId.tk;
  const secs = ((tk.z - tk.L / 2) - (B.ego.z + 2.25)) / B.ego.P.v(0);
  // 3 s is the handbook's minimum in good conditions (p.23, p.29): a learner keeping to it has no reason to slow
  // before the truck brakes, so an earlier touch is rightly scored "too early".
  assert.ok(secs >= 3 && secs < 3.5, `following at ${secs.toFixed(2)} s`);
});

test("s-truck: the window opens with the truck's brake lights and indicator", SKIP, () => {
  const sc = item("s-truck"), B = sc.build(), tk = B.W.byId.tk;
  let cue = null;
  for (let t = 0; t <= sc.dur && cue === null; t += 0.05) if (state(tk, t).acc < -0.6) cue = t;   // engine.js lights the brake lamps below -0.6 m/s2
  assert.ok(cue !== null, "the truck brakes");
  assert.ok(Math.abs(sc.win.on - cue) <= 0.15, `brake lights at ${r2(cue)}, window opens at ${sc.win.on}`);
  assert.equal(tk.ind, "R");
  assert.ok(Math.abs(tk.indFrom - cue) <= 0.15, `indicator from ${tk.indFrom}`);
});

test("s-truck: the broken-down car stays hidden until the window has opened, and shows before it is too late", SKIP, () => {
  const sc = item("s-truck"), B = sc.build();
  for (let t = 0; t <= sc.win.on + 1e-9; t += 0.25) assert.ok(truckScreen(B, t).hidden, `hidden at t=${t}`);
  assert.ok(!truckScreen(B, sc.win.late).hidden, "in view by the time a touch counts as late");
});

// first moment any part of the ambulance shows past the lorry's near side, from the driver's seat
function ambulanceShowsAt(sc, B) {
  const amb = B.W.byId.amb, lorry = B.W.byId.lorry, eye = B.ego.x + B.ego.cam;
  for (let t = 0; t <= sc.dur; t += 0.05) {
    const l = state(lorry, t), a = state(amb, t), ez = B.ego.z + B.ego.P.s(t);
    const sightX = eye + (l.x - lorry.W / 2 - eye) * (a.z - amb.L / 2 - ez) / (l.z + lorry.L / 2 - ez);
    if (!(a.x - amb.W / 2 > sightX)) return t;
  }
  return null;
}

test("s-siren: the window opens as the ambulance comes into view from behind the lorry", SKIP, () => {
  const sc = item("s-siren"), B = sc.build(), amb = B.W.byId.amb, lorry = B.W.byId.lorry;
  assert.equal(amb.kind, "ambulance");
  // engine.js draws the lorry's cab, the part facing the learner, 3.0 m tall; the roof lights must sit below it
  assert.ok(amb.H + 0.1 < 3.0);
  const shows = ambulanceShowsAt(sc, B);
  assert.ok(shows !== null && shows > 2, `hidden for the first two seconds, shows at ${shows}`);
  // app.js accepts a touch from 0.3 s before `on`, so `on` may trail the first sliver of ambulance by that much
  assert.ok(sc.win.on >= shows - 0.1 && sc.win.on <= shows + 0.3, `ambulance shows at ${r2(shows)}, window opens at ${sc.win.on}`);
  let aside = null;
  for (let t = 0; t <= sc.dur && aside === null; t += 0.05) if (Math.abs(state(lorry, t).x - lorry.x) > 0.02) aside = t;
  assert.ok(aside !== null && aside <= sc.win.on && aside >= sc.win.on - 0.6, `the lorry starts to pull aside at ${r2(aside)}`);
});

test("s-siren: the ambulance then straddles the centre line, clear of the learner and of the lorry", SKIP, () => {
  const sc = item("s-siren"), B = sc.build(), amb = B.W.byId.amb, lorry = B.W.byId.lorry;
  const after = state(amb, sc.win.good);
  assert.ok(after.x - amb.W / 2 < 0, "its near side is over the centre line, on the learner's side");
  assert.ok(after.x - amb.W / 2 > B.ego.x + 0.9, "but clear of the learner's car");
  assert.ok(after.x + amb.W / 2 < state(lorry, sc.win.good).x - lorry.W / 2, "and clear of the lorry it is passing");
});

test("the new items: nothing that moves ever overlaps anything else in the world", SKIP, () => {
  // footprint on the vehicle's own heading: length along its travel axis, width across it
  const box = (name, x, z, h, L, Wd, moves) => {
    const alongX = Math.abs(Math.sin(h)) > 0.7;
    return { name, x, z, moves, dx: (alongX ? L : Wd) / 2, dz: (alongX ? Wd : L) / 2 };
  };
  for (const id of ["g-cross", "g-rt-tee", "g-rt-cross", "s-truck", "s-siren", "s-bend"]) {
    const sc = item(id), B = sc.build();
    for (let t = 0; t <= sc.dur; t += 0.1) {
      const all = B.W.ents.map((e, i) => { const s = state(e, t); return box(e.id || "parked#" + i, s.x, s.z, e.h, e.L, e.W, !!e.id); });
      all.push(box("ego", B.ego.x, B.ego.z + B.ego.P.s(t), 0, 4.5, 1.8, true));
      for (const a of all.filter(b => b.moves)) for (const b of all) {
        if (a === b) continue;
        const hit = Math.abs(a.x - b.x) < a.dx + b.dx && Math.abs(a.z - b.z) < a.dz + b.dz;
        assert.ok(!hit, `${id}: ${a.name} overlaps ${b.name} at t=${t.toFixed(1)}`);
      }
    }
  }
});
