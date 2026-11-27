/* learner-driver — the manoeuvre step check over the driving simulator (pages/drive-steps.js).
 *
 * The autopilot performs the reverse parallel park and the three-point turn; a Watch fed by the simulator's own
 * events must see every step the simulator can observe, in order. Then one habit is removed (the indicator, the
 * head checks) and the check must name exactly that. `learner-driver` is a personal app: skips where absent.
 */
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { REPO_ROOT } from "./shim.mjs";

const DIR = "apps/personal/learner-driver/pages/";
const FILES = ["engine", "drive-world", "drive-sim", "drive-zones", "drive-auto", "drive-score", "procedures",
  "silverwater-route", "silverwater-core", "drill", "drive-steps"].map(f => DIR + f + ".js");
const SKIP = { skip: !FILES.every(f => fs.existsSync(path.join(REPO_ROOT, f))) && "apps/personal absent" };
// Same realm as the sim tests: a vm-context global makes a drive take minutes.
let H = null;
function host() {
  if (H) return H;
  globalThis.window = globalThis;
  for (const f of FILES) vm.runInThisContext(fs.readFileSync(path.join(REPO_ROOT, f), "utf8"), { filename: f });
  return (H = globalThis);
}
// One practice run of the manoeuvre zone, as the page starts it, with a Watch on the simulator's events.
function manoeuvre(man, fault = {}) {
  const W = host(), D = W.DRVWORLD, Z = W.DRVZONES;
  D.signals.N4.force = null; D.signals.N4.off = 0; D.signals.N6.force = null; D.signals.N6.off = 20; D.batState = "SLOW";
  const sim = new W.DRVSIM.Sim({ seed: 3 });
  sim.zones = new Z.Course(sim, { manoeuvre: man, fromZone: 15 });
  const ps = Z.startPose(sim, 15);
  Object.assign(sim.p, { x: ps.x, z: ps.z, h: ps.h, gear: ps.gear, belt: true });
  sim.routeS = ps.routeS; sim.routeI = D.geo.pathProject(sim.route.P, ps.x, ps.z).i;
  sim.scorer = new W.DRVSCORE.Scorer(sim, { practice: true });
  const watch = new W.DRVSTEPS.Watch(W.DRVSTEPS.forSim(man)), events = [];
  sim.on(ev => { events.push(ev.type + (ev.phase ? ":" + ev.phase : "")); watch.feed(ev, sim); });
  const auto = new W.DRVAUTO.Auto(sim, { fault });
  for (let i = 0; i < 60 * 400 && !sim.ended && !watch.ended; i++) { auto.update(1 / 60); sim.step(1 / 60); }
  return { W, sim, watch, report: watch.end(), events };
}
const plain = x => JSON.parse(JSON.stringify(x));

test("the steps the simulator can observe are the procedure's own, minus mirror checks and judgement", SKIP, () => {
  const W = host(), S = W.DRVSTEPS;
  const ids = kind => plain(S.visible(S.forSim(kind)).steps.map(st => st.id));
  assert.deepEqual(ids("park"), ["signalL", "gearR", "headB", "reverse", "park", "secure", "cancel"]);
  assert.deepEqual(ids("3pt"), ["signalR", "five", "headR", "out", "gearR", "headL2", "headR2", "back", "gearD", "headL3", "headR3", "move", "cancel"]);
  assert.equal(S.forSim("angle"), null);
  assert.equal(S.forSim(undefined), null, "a practice with no manoeuvre has no procedure, not the first one without a sim");
  assert.equal(S.forSim(""), null);
  // A constraint naming a step the simulator cannot see is dropped with it.
  const cutToy = S.visible({ steps: [{ id: "mirror", detect: "say" }, { id: "signalL", detect: "signal:L" }, { id: "reverse", detect: "say" }],
    before: [["mirror", "reverse"], ["signalL", "reverse"]], after: ["mirror", "reverse"] });
  assert.deepEqual(plain(cutToy.before), [["signalL", "reverse"]]); assert.deepEqual(plain(cutToy.after), ["reverse"]);
  const park = S.forSim("park"), cut = S.visible(park);
  assert.equal(park.steps.length, 11, "the procedure itself is not changed");
  assert.deepEqual(plain(cut.after), ["park", "secure", "cancel"]);
  const rows = new S.Watch(park).rows();
  assert.deepEqual(plain(rows.filter(r => !r.seen).map(r => r.id)), ["mirror", "slow", "beside", "scan"]);
  assert.ok(rows.every(r => !r.done && !r.now), "nothing is done or awaited before the officer's instruction");
});

for (const man of ["park", "3pt"]) {
  test(`a careful ${man} by the autopilot: every observable step is seen, in order`, SKIP, () => {
    const { watch, report, events } = manoeuvre(man);
    assert.equal(watch.started, true, events.join(" "));
    assert.deepEqual(plain(report.missing), [], "missing");
    assert.deepEqual(plain(report.order), [], "order");
    assert.deepEqual(plain(report.timing), [], "timing");
    assert.equal(report.grade, "good");
    const rows = watch.rows();
    assert.ok(rows.filter(r => r.seen).every(r => r.done));
    assert.ok(rows.filter(r => !r.seen).every(r => !r.done), "a step the simulator cannot see is never ticked");
  });
}

test("a park with no indicator: the check names the indicator and nothing else", SKIP, () => {
  const { W, report } = manoeuvre("park", { noSignal: true });
  const L = W.DRVPROC.LABELS;
  // With no indicator ever on there is nothing left to cancel, so only the signal itself is named.
  assert.deepEqual(plain(report.missing), [L.signalL]);
  assert.deepEqual(plain(report.order), []);
  assert.equal(report.grade, "ok");
  // The same for a learner at the keyboard, who cannot produce the autopilot's "indicator off" event.
  const S = W.DRVSTEPS, w = new S.Watch(S.forSim("park")), sim = { t: 0, p: { ind: null, gear: "D", parkingBrake: false, v: 0 } };
  const feed = ev => { sim.t += 1; w.feed(ev, sim); };
  feed({ type: "manoeuvre", phase: "start", kind: "park" }); feed({ type: "gear", gear: "R" }); feed({ type: "head", side: "B" });
  feed({ type: "move", dir: -1, n: 1, kind: "park" });
  sim.p.gear = "P"; sim.p.parkingBrake = true; feed({ type: "manoeuvre", phase: "parked", kind: "park" });
  assert.equal(w.ended, "done");
  assert.deepEqual(plain(w.end().missing), [L.signalL]);
});

test("a three-point turn with no head checks: every head check is named", SKIP, () => {
  const { W, report, watch } = manoeuvre("3pt", { noHead: true });
  const L = W.DRVPROC.LABELS;
  for (const id of ["headR", "headL2", "headR2", "headL3", "headR3"]) assert.ok(plain(report.missing).includes(L[id]), id);
  assert.ok(watch.rows().find(r => r.id === "out").done, "the movements themselves were still seen");
});

test("a park: a look before reverse is selected is not the check before reversing; rolling forward is not reversing", SKIP, () => {
  const W = host(), S = W.DRVSTEPS, w = new S.Watch(S.forSim("park"));
  const sim = { t: 0, p: { ind: null, gear: "D", parkingBrake: false } };
  const feed = (ev, dt = 1) => { sim.t += dt; w.feed(ev, sim); };
  feed({ type: "head", side: "B" });
  assert.equal(w.started, false);
  feed({ type: "manoeuvre", phase: "start", kind: "park" });
  sim.p.ind = "L"; feed({ type: "ind", side: "L" }); feed({ type: "head", side: "B" });
  assert.deepEqual(plain(w.session.seq), ["signalL"], "not yet in reverse");
  feed({ type: "head", side: "L" });
  assert.deepEqual(plain(w.session.seq), ["signalL"], "nor is a side glance");
  feed({ type: "gear", gear: "R" }); feed({ type: "head", side: "L" }); feed({ type: "move", dir: 1, n: 1, kind: "park" });
  assert.deepEqual(plain(w.session.seq), ["signalL", "gearR", "headB"], "rolling forward is not reversing in");
  feed({ type: "move", dir: -1, n: 2, kind: "park" });
  sim.p.gear = "P"; feed({ type: "gear", gear: "P" });
  assert.ok(!w.session.seq.includes("secure"), "P before the car is parked is not securing it");
  sim.p.parkingBrake = false; feed({ type: "manoeuvre", phase: "parked", kind: "park" });
  assert.ok(w.session.seq.includes("park") && !w.session.seq.includes("secure"), "P without the parking brake");
  sim.p.parkingBrake = true; feed({ type: "parkingBrake", on: true });
  assert.equal(w.ended, null, "the left indicator is still on");
  // Switching straight to the right indicator to move away takes the left one off: no separate "off" exists.
  sim.p.ind = "R"; feed({ type: "ind", side: "R" });
  assert.equal(w.ended, "done");
  assert.equal(w.end().grade, "good");
  // An order fault reaches the report: the look came after the car was already reversing.
  const late = new S.Watch(S.forSim("park")), sm = { t: 0, p: { ind: "L", gear: "D", parkingBrake: false, v: 0 } };
  for (const ev of [{ type: "manoeuvre", phase: "start", kind: "park" }, { type: "gear", gear: "R" }, { type: "move", dir: -1, n: 1, kind: "park" }, { type: "head", side: "B" }]) { sm.t += 1; late.feed(ev, sm); }
  sm.p.gear = "P"; sm.p.parkingBrake = true; sm.p.ind = null; sm.t += 1; late.feed({ type: "manoeuvre", phase: "parked", kind: "park" }, sm);
  const rep = late.end(), L = W.DRVPROC.LABELS;
  assert.deepEqual(plain(rep.missing), []); assert.equal(rep.order.length, 1);
  assert.ok(rep.order[0].includes(L.headB) && rep.order[0].includes(L.reverse), rep.order[0]);
  const html = S.reportHtml(late);
  assert.ok(html.includes("模拟器没有看到、或顺序不对的：") && html.includes(rep.order[0]) && !html.includes("顺序正确"));
});

test("a three-point turn: the signal already on at the instruction counts from then, and a short one is timed", SKIP, () => {
  const W = host(), S = W.DRVSTEPS;
  const run = held => {
    const w = new S.Watch(S.forSim("3pt")), sim = { t: 100, p: { ind: "R", gear: "D", parkingBrake: false } };
    w.feed({ type: "ind", side: "R" }, sim);                      // before the instruction: not recorded
    assert.equal(w.session.seq.length, 0);
    w.feed({ type: "kerbTask", phase: "stopped", man: true }, sim);
    sim.t += held; w.feed({ type: "head", side: "R" }, sim); w.feed({ type: "move", dir: 1, n: 1, kind: "3pt" }, sim);
    return w;
  };
  assert.ok(run(5.1).session.seq.includes("five"));
  const short = run(4.9);
  assert.ok(!short.session.seq.includes("five"));
  assert.match(short.end().timing.join(" "), /4\.9 秒/);
  const other = new S.Watch(S.forSim("3pt")), sim = { t: 0, p: { ind: null, gear: "D", parkingBrake: false } };
  other.feed({ type: "kerbTask", phase: "stopped", man: true }, sim);
  other.feed({ type: "move", dir: 1, n: 1, kind: "park" }, sim);
  assert.equal(other.session.seq.length, 0, "another manoeuvre's movement is not this one's");
  other.feed({ type: "manoeuvre", phase: "abandoned", kind: "3pt" }, sim);
  assert.equal(other.ended, "abandoned");
  // A turn abandoned before the learner even pulled over still ends the check, and says so.
  const never = new S.Watch(S.forSim("3pt"));
  never.feed({ type: "manoeuvre", phase: "abandoned", kind: "3pt" }, sim);
  assert.equal(never.ended, "abandoned"); assert.equal(never.started, false);
  assert.match(S.reportHtml(never), /没有按考官的指令开始动作/);
  never.feed({ type: "kerbTask", phase: "stopped", man: true }, sim); never.feed({ type: "ind", side: "R" }, sim);
  assert.equal(never.started, false, "an ended check records nothing more"); assert.equal(never.session.seq.length, 0);
});

test("the panel text: live rows mark the next observable step, the check says seen / not seen / your own", SKIP, () => {
  const W = host(), S = W.DRVSTEPS, w = new S.Watch(S.forSim("park")), sim = { t: 0, p: { ind: null, gear: "D", parkingBrake: false } };
  assert.match(S.liveHtml(w), /等考官下指令后开始记录/);
  w.feed({ type: "manoeuvre", phase: "start", kind: "park" }, sim);
  const live = S.liveHtml(w);
  assert.match(live, /下一步 · 打左灯/); assert.match(live, /看左镜<\/b>（自己核对）/); assert.match(live, /教练的参照点：<\/b>还没记录/);
  assert.equal((live.match(/下一步/g) || []).length, 1);
  w.feed({ type: "ind", side: "L" }, sim);
  assert.match(S.liveHtml(w), /已做 · 打左灯/); assert.match(S.liveHtml(w), /下一步 · 挂倒挡/);
  w.feed({ type: "manoeuvre", phase: "abandoned", kind: "park" }, sim);
  const rep = S.reportHtml(w);
  assert.match(rep, /中途放弃/); assert.match(rep, /看到了 · 打左灯/); assert.match(rep, /没看到 · 挂倒挡/); assert.match(rep, /自己核对 · 看左镜/);
  assert.match(S.reportHtml(new S.Watch(S.forSim("park"))), /没有可检查的步骤/);
});

// A three-point turn fed by hand: moves = [[dir, n], …]; looks(stage, rolling) says when the learner looks.
function turn(S, { moves = [[1, 1], [-1, 2], [1, 3]], lookRolling = false, indAtEnd = null, end = "done" } = {}) {
  const w = new S.Watch(S.forSim("3pt")), sim = { t: 0, p: { ind: null, gear: "D", parkingBrake: false, v: 0 } };
  const feed = ev => { sim.t += 1; w.feed(ev, sim); };
  feed({ type: "kerbTask", phase: "stopped", man: true });
  sim.p.ind = "R"; feed({ type: "ind", side: "R" }); sim.t += 6;
  for (const [dir, n] of moves) {
    if (n === 2) feed({ type: "gear", gear: "R" });
    if (n === 3) feed({ type: "gear", gear: "D" });
    if (!lookRolling) { feed({ type: "head", side: "L" }); feed({ type: "head", side: "R" }); }
    sim.p.v = dir; feed({ type: "move", dir, n, kind: "3pt" });
    if (lookRolling) { feed({ type: "head", side: "L" }); feed({ type: "head", side: "R" }); }
    sim.p.v = 0;
  }
  const mid = { ended: w.ended, seq: w.session.seq.slice() };
  sim.p.ind = indAtEnd; if (end) feed({ type: "manoeuvre", phase: end, kind: "3pt" });
  return { w, sim, feed, mid };
}

test("a three-point turn by hand: clean when checked before each movement, and nothing ends before the simulator ends it", SKIP, () => {
  const W = host(), S = W.DRVSTEPS, L = W.DRVPROC.LABELS;
  const good = turn(S);
  assert.equal(good.mid.ended, null, "the third movement beginning is not the end of the turn");
  assert.ok(!good.mid.seq.includes("cancel"));
  assert.equal(good.w.ended, "done"); assert.equal(good.w.end().grade, "good");
  assert.ok(S.reportHtml(good.w).includes("模拟器能看到的步骤都做了，顺序正确。"));
  // Looks made while the car is rolling are not the checks before the next movement.
  const rolling = turn(S, { lookRolling: true }).w.end();
  for (const id of ["headR", "headL2", "headR2", "headL3", "headR3"]) assert.ok(plain(rolling.missing).includes(L[id]), id);
  // Five movements, then abandoned: the check says so and is not frozen at the third.
  const five = turn(S, { moves: [[1, 1], [-1, 2], [1, 3], [-1, 4], [1, 5]], end: "abandoned" });
  assert.equal(five.w.ended, "abandoned"); assert.match(S.reportHtml(five.w), /中途放弃/);
  // A first movement backwards is not "the first step", and gets no five-second credit.
  const wrong = turn(S, { moves: [[-1, 1], [1, 2], [-1, 3]] }).w;
  assert.ok(!wrong.session.seq.includes("out") && !wrong.session.seq.includes("back") && !wrong.session.seq.includes("move") && !wrong.session.seq.includes("five"));
  // Forward twice is not "forward, back"; and a third movement backwards does not complete the turn.
  assert.ok(!turn(S, { moves: [[1, 1], [1, 2]] }).w.session.seq.includes("back"));
  assert.ok(!turn(S, { moves: [[1, 1], [-1, 2], [-1, 3]] }).w.session.seq.includes("move"));
  // A late forward movement completes the turn only after a real second movement.
  const late = turn(S, { moves: [[1, 1], [-1, 2], [-1, 3], [1, 4]] }).w;
  assert.ok(late.session.seq.includes("move"));
});

test("a three-point turn: the indicator still on at the end is waited for, then judged", SKIP, () => {
  const W = host(), S = W.DRVSTEPS, L = W.DRVPROC.LABELS;
  const on = turn(S, { indAtEnd: "R" });
  assert.equal(on.w.ended, null, "still signalling right: not over yet");
  assert.equal(S.liveHtml(on.w).includes("下一步 · 回正关灯"), true);
  on.sim.p.ind = null; on.feed({ type: "ind", side: null });
  assert.equal(on.w.ended, "done"); assert.equal(on.w.end().grade, "good");
  // Switching it off during the third movement is fine, and still does not end the check early.
  const early = turn(S, { indAtEnd: "R", end: null });
  early.sim.p.ind = null; early.feed({ type: "ind", side: null });
  assert.equal(early.w.ended, null, "the car is still turning");
  early.feed({ type: "manoeuvre", phase: "done", kind: "3pt" });
  assert.equal(early.w.ended, "done"); assert.equal(early.w.end().grade, "good");
  const left = turn(S, { indAtEnd: "R" });
  left.feed({ type: "zone", zone: 16, prev: 15 });  // drove on with it still flashing
  assert.equal(left.w.ended, "done");
  assert.deepEqual(plain(left.w.end().missing), [L.cancel]);
  // Nothing is recorded once the check has ended.
  const n = left.w.session.seq.length; left.feed({ type: "head", side: "L" }); left.feed({ type: "ind", side: null });
  assert.equal(left.w.session.seq.length, n);
});

test("the next-step marker moves past a skipped step", SKIP, () => {
  const W = host(), S = W.DRVSTEPS, w = new S.Watch(S.forSim("park")), sim = { t: 0, p: { ind: null, gear: "D", parkingBrake: false, v: 0 } };
  w.feed({ type: "manoeuvre", phase: "start", kind: "park" }, sim);
  w.feed({ type: "gear", gear: "R" }, sim);     // no indicator: the marker must not stay on it
  const now = w.rows().filter(r => r.now).map(r => r.id);
  assert.deepEqual(plain(now), ["headB"]);
  assert.ok(!w.rows().find(r => r.id === "signalL").done);
});
