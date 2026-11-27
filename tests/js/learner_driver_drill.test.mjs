// Procedure drill (apps/personal/learner-driver): step data, self-test grading, head tracker, spoken cues.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { REPO_ROOT } from './shim.mjs';
const base = path.join(REPO_ROOT, 'apps/personal/learner-driver/pages');
const opts = { skip: !fs.existsSync(path.join(base, 'drill.js')) && 'personal app absent' };
const ctx = vm.createContext({});
if (!opts.skip) for (const name of ['drive-world.js', 'drive-sim.js', 'drive-score.js', 'procedures.js', 'silverwater-route.js', 'silverwater-core.js', 'drill.js', 'drill-voice.js', 'drill-pano.js'])
  vm.runInContext(fs.readFileSync(path.join(base, name), 'utf8'), ctx, { filename: name });
const P = ctx.DRVPROC, D = ctx.DRVDRILL, V = ctx.DRILLVOICE;
const say = id => ({ type: 'say', id }), head = side => ({ type: 'head', side }), sig = side => ({ type: 'signal', side });
// A number advances the clock; an event takes half a second.
function run(id, events, { blocked = false, mode = 2 } = {}) {
  const s = new D.Session(P.byId(id), { mode, blocked }); let t = 0;
  for (const e of events) { if (typeof e === 'number') t += e; else { t += 0.5; s.event(e, t); } s.tick(t); }
  // `ended`: whether the round ended itself, read before finish() forces the end.
  return { s, ended: s.done, report: s.finish(), t };
}
const eventFor = st => st.detect === 'say' ? say(st.id) : st.detect.startsWith('head:') ? head(st.detect === 'head:any' ? 'B' : st.detect.slice(5)) : sig(st.detect === 'signal:off' ? null : st.detect.slice(7));
const perfect = proc => proc.steps.map(st => st.detect === 'timer' ? 5 : eventFor(st));
// The kerb start in its own order: indicator first, the car made ready while it runs, observations last.
const READY = [say('belt'), sig('R'), say('gearD')], LOOK = [say('scan'), say('mirror'), head('R')];
const KERB = [...READY, 5, ...LOOK, say('gap'), say('move'), sig(null)];
const plain = x => JSON.parse(JSON.stringify(x));

test('every procedure is well formed and its own step order passes the self-test', opts, () => {
  assert.equal(P.PROCS.length, 10);
  for (const proc of P.PROCS) {
    const ids = proc.steps.map(st => st.id);
    assert.equal(new Set(ids).size, ids.length, proc.id + ': step ids repeat');
    for (const id of ids) assert.ok(P.LABELS[id], `${proc.id}: ${id} has no label`);
    assert.ok(ids.includes(proc.action) && ids.includes(proc.hazard.on), proc.id);
    for (const key of proc.sources) assert.ok(P.SOURCES[key], proc.id + ': unknown source ' + key);
    for (const st of proc.steps) if (st.detect === 'say') assert.ok(P.vocab(proc)[st.id].length, `${proc.id}: ${st.id} cannot be spoken`);
    const { report, ended } = run(proc.id, perfect(proc));
    assert.equal(report.grade, 'good', proc.id + ' ' + JSON.stringify([report.missing, report.order, report.risks]));
    assert.equal(ended, true, proc.id + ': a complete self-test must end itself');
  }
});
test('the home prompt cards are built from the same steps and keep their conditions', opts, () => {
  const cards = plain(P.cards());
  assert.deepEqual(cards.map(c => c[0]), ['路边起步', '靠边停车', '转弯', '变道']);
  assert.deepEqual(cards[0][1], plain(P.byId('kerb-start').steps.map(st => st.detail)));
});
test('every procedure is shown as a few named parts; the steps and what a self-test grades are unchanged', opts, () => {
  const shape = proc => plain(P.parts(proc).map(pt => [pt.title, pt.from, pt.steps.map(st => st.id)]));
  const want = {
    'kerb-start': [['上车准备', 0, ['belt']], ['打灯 · 备车', 1, ['signalR', 'gearD', 'five']], ['观察', 4, ['scan', 'mirror', 'headR', 'gap']], ['动作', 8, ['move', 'cancel']]],
    'kerb-stop': [['选位置 · 打灯', 0, ['scan', 'signalL']], ['减速 · 观察', 2, ['slow', 'mirror', 'headL']], ['靠边', 5, ['toKerb', 'park']], ['停稳以后', 7, ['secure', 'cancel']]],
    'turn-left': [['打灯', 0, ['signalL']], ['减速 · 位置', 1, ['slow', 'left']], ['观察', 3, ['scan', 'mirror', 'headL', 'gap']], ['动作', 7, ['move', 'cancel']]],
    'turn-right': [['打灯', 0, ['signalR']], ['减速 · 位置', 1, ['slow', 'right']], ['观察', 3, ['scan', 'mirror', 'headR', 'gap']], ['动作', 7, ['move', 'cancel']]],
    'roundabout-left': [['打灯', 0, ['signalL']], ['减速 · 位置', 1, ['mirror', 'left', 'slow']], ['观察', 4, ['scan', 'gap']], ['动作', 6, ['enter', 'leave', 'cancel']]],
    roundabout: [['减速 · 位置', 0, ['mirror', 'slow']], ['观察', 2, ['scan', 'gap']], ['动作', 4, ['enter', 'exitL', 'leave', 'cancel']]],
    'roundabout-right': [['打灯', 0, ['signalR']], ['减速 · 位置', 1, ['mirror', 'slow']], ['观察', 3, ['scan', 'gap']], ['动作', 5, ['enter', 'exitL', 'leave', 'cancel']]],
    'lane-change': [['打灯', 0, ['signalR']], ['观察', 1, ['mirror', 'headR', 'gap']], ['动作', 4, ['move', 'cancel']]],
    'reverse-park': [['打灯', 0, ['signalL']], ['减速 · 位置', 1, ['mirror', 'slow', 'beside']], ['挂倒挡 · 观察', 4, ['gearR', 'scan', 'headB']], ['倒入', 7, ['reverse', 'park']], ['停稳以后', 9, ['secure', 'cancel']]],
    'three-point': [['打灯', 0, ['signalR', 'five']], ['观察', 2, ['mirror', 'headR', 'gap']], ['驶向对面', 5, ['out']], ['倒车', 6, ['gearR', 'headL2', 'headR2', 'back']], ['前进', 10, ['gearD', 'headL3', 'headR3', 'move', 'cancel']]]
  };
  assert.deepEqual(plain(P.PROCS.map(p => p.id)), Object.keys(want));
  for (const proc of P.PROCS) assert.deepEqual(shape(proc), want[proc.id], proc.id);
  // A procedure with no part named is one untitled part.
  assert.deepEqual(shape({ steps: [{ id: 'a' }, { id: 'b' }] }), [['', 0, ['a', 'b']]]);
  // Parts are display only: what a self-test requires and in what order is what it was.
  const kerb = P.byId('kerb-start'), scene = D.scene(kerb, false);
  assert.deepEqual(plain(scene.required), ['belt', 'signalR', 'gearD', 'five', 'scan', 'mirror', 'headR', 'gap', 'move', 'cancel']);
  assert.deepEqual(plain(scene.before), [['signalR', 'five'], ['five', 'move'], ['belt', 'move'], ['signalR', 'move'], ['gearD', 'move'], ['five', 'move'], ['scan', 'move'], ['mirror', 'move'], ['headR', 'move'], ['gap', 'move']]);
  // The steps shared between procedures open no part of their own.
  for (const proc of P.PROCS) for (const st of proc.steps) if (st.id === 'five' || (st.id === 'cancel' && st.cue === '回正关灯' && proc.id !== 'turn-left' && proc.id !== 'turn-right')) assert.equal(st.part, undefined, proc.id);
});
test('the look table names each direction once, belongs to a part the procedure has, and escapes what it shows', opts, () => {
  const tabled = P.PROCS.filter(p => P.look(p)).map(p => p.id);
  assert.deepEqual(plain(tabled), ['kerb-start', 'kerb-stop', 'turn-left', 'turn-right', 'roundabout-left', 'roundabout', 'roundabout-right', 'lane-change']);
  for (const proc of P.PROCS) {
    const lk = P.look(proc);
    if (!lk) { assert.equal(P.lookHtml(proc, String), '', proc.id); continue; }
    assert.ok(P.parts(proc).some(pt => pt.title === lk.part), proc.id + ': no part called ' + lk.part);
    const sides = lk.rows.map(r => r[0]);
    assert.equal(new Set(sides).size, sides.length, proc.id);
    for (const r of lk.rows) { assert.equal(r.length, 4, proc.id); assert.ok(r[0] && r[1], proc.id); assert.equal(!!r[2], !!r[3], proc.id + ': a gap and its page come together'); }
    if (lk.rows.some(r => r[2])) assert.ok(proc.sources.includes('hpt'), proc.id + ' cites the handbook');
  }
  assert.deepEqual(plain(P.look(P.byId('turn-right')).rows.map(r => r[0])), ['对向', '右侧', '左侧', '要转入的路', '右后']);
  assert.deepEqual(plain(P.look(P.byId('turn-left')).rows.map(r => r[0])), ['右侧', '要转入的路', '左后']);
  // A left turn names no oncoming traffic, as its look step does not.
  assert.equal(JSON.stringify(P.look(P.byId('turn-left'))).includes('对向'), false);
  const esc = t => String(t).replace(/</g, '&lt;');
  const html = P.lookHtml(P.byId('turn-right'), esc);
  assert.ok(html.includes('<th scope="row">对向</th><td>直行和左转的车，都要给它们让路<b class="lk-gap">十字路口、红绿灯：至少 4 秒 ≈ 70 米<span class="lk-cite">p.41–42</span></b></td>'));
  assert.ok(html.includes('<th scope="row">要转入的路</th><td>正在横过的行人，要给他们让路</td>'), 'a row with no gap shows none');
  assert.ok(html.includes('看什么，空隙至少多大') && html.includes('60 km/h 路段的最少值，不是死规定'));
  assert.ok(P.lookHtml(P.byId('kerb-stop'), esc).includes('<th>看什么</th>'), 'no gap anywhere: the heading does not promise one');
  assert.ok(P.lookHtml({ id: 'turn-right' }, () => 'X').includes('<th scope="row">X</th><td>X<b class="lk-gap">X<span class="lk-cite">X</span></b></td>'), 'every shown value goes through the escaper');
  assert.equal(P.lookHtml({ id: 'turn-right' }, () => 'X').split('<p class="lk-note">X</p>').length, 4, 'the three notes too');
  // The turns' table keeps what their look step also says (signs, the sign rule, motorcycles and bicycles); the
  // handbook's definition of a safe gap is quoted where it applies, which is not leaving the kerb.
  for (const id of ['turn-left', 'turn-right']) {
    const notes = P.look(P.byId(id)).notes.join('');
    for (const part of ['标志和地面箭头', '有停车或让行标志时：给所有在路口内、正在进入或驶近路口的车让路', '摩托车和转弯的自行车', '别人都不需要减速或变道（HPT 手册 p.35）', '不够就等（p.36）', '（p.38、p.42）']) assert.ok(notes.includes(part), id + ' ' + part);
  }
  assert.ok(P.look(P.byId('lane-change')).notes.join('').includes('p.35'));
  assert.deepEqual(plain(P.look(P.byId('kerb-start'))), { part: '观察', rows: [['前方和四周', '交通情况；前方没有人或障碍', '', ''], ['右后', '镜子和盲点：车、摩托车、自行车', '', '']], notes: [] });
  assert.equal(P.byId('kerb-start').sources.includes('hpt'), false);
  // The roundabouts share one table, in the user's order of looking, and it uses no cue word of theirs.
  const round = P.look(P.byId('roundabout'));
  assert.equal(P.look(P.byId('roundabout-left')), round); assert.deepEqual(plain(round.rows.map(r => r[0])), ['对向', '右侧', '出口']);
  for (const id of ['roundabout-left', 'roundabout', 'roundabout-right']) assert.deepEqual(plain(V.match(round.rows.flat().concat(round.notes).join('。'), Object.assign(P.vocab(P.byId(id)), D.generic(P.byId(id))))), [], id);
  assert.equal(P.SOURCES.hpt.url, 'https://www.nsw.gov.au/sites/default/files/2021-08/hazard-perception-handbook.pdf');
});
test('kerb start: the indicator goes on before the car is made ready, and the observations come last before moving', opts, () => {
  const proc = P.byId('kerb-start');
  assert.deepEqual(plain(proc.steps.map(st => st.id)), ['belt', 'signalR', 'gearD', 'five', 'scan', 'mirror', 'headR', 'gap', 'move', 'cancel']);
  // A guided round follows that order: with the indicator already on for five seconds the timer step passes by itself.
  const s = new D.Session(proc, { mode: 1 });
  s.event(say('belt'), 1); s.event(sig('R'), 2); s.tick(8); assert.equal(s.current().id, 'gearD');
  s.event(say('gearD'), 9); s.tick(9); assert.equal(s.current().id, 'scan');
  // The spoken cue for the new step is heard as that step in this procedure, and the three-point turn keeps its own.
  for (const heard of ['挂挡', '挂档', '挂d', 'D挡', '前进挡', '前进档', '松手刹', '放手刹']) assert.deepEqual(plain(V.match(heard, P.vocab(proc))), ['gearD'], heard);
  // The whole cue said back names the step twice (挂 D, 松手刹): one step, counted once per utterance by the page.
  assert.deepEqual([...new Set(V.match('踩刹车，挂 D，松手刹', P.vocab(proc)))], ['gearD']);
  assert.deepEqual(plain(V.match('踩刹车', P.vocab(proc))), [], 'the brake alone is not the step');
  for (const heard of ['安全了', '没车', '让行']) assert.deepEqual(plain(V.match(heard, P.vocab(proc))), ['gap'], heard);
  for (const heard of ['看右镜', '右侧镜', '看镜']) assert.deepEqual(plain(V.match(heard, P.vocab(proc))), ['mirror'], heard);
  for (const heard of ['看左镜', '左镜', '左侧镜']) assert.deepEqual(plain(V.match(heard, P.vocab(P.byId('kerb-stop')))), ['mirror'], heard);
  // The gear is graded: a self-test done the old way, without it, is no longer a clean round, and its report
  // does not credit the gear under the seat-belt step.
  const old = run('kerb-start', [say('belt'), say('mirror'), say('scan'), sig('R'), 5, head('R'), say('gap'), say('move'), sig(null)]).report;
  assert.deepEqual(plain(old.missing), [P.LABELS.gearD]); assert.equal(old.grade, 'ok');
  assert.equal(P.LABELS.belt, '调好座椅，系好安全带');
  assert.deepEqual(plain(P.vocab(P.byId('three-point')).gearD), ['前进挡']);
});
test('roundabout left turn: left indicator before entering, no second signal at the exit, give way before entering', opts, () => {
  const proc = P.byId('roundabout-left'), ids = proc.steps.map(st => st.id), L = P.LABELS;
  assert.deepEqual(plain(ids), ['signalL', 'mirror', 'left', 'slow', 'scan', 'gap', 'enter', 'leave', 'cancel']);
  const ev = perfect(proc), at = id => ev[ids.indexOf(id)], without = (...drop) => ev.filter((e, i) => !drop.includes(ids[i]));
  // Every approach step, the indicator included, comes before entering: done after it, each is an order error by name.
  for (const id of ['mirror', 'signalL', 'left', 'slow', 'scan', 'gap']) {
    const late = run('roundabout-left', [...without(id, 'leave', 'cancel'), at(id), at('leave'), at('cancel')]).report;
    assert.ok(late.order.includes(`${L[id]} 应在 ${L.enter} 之前`), id + ' ' + JSON.stringify(late.order));
  }
  // The hazard is met at the look into the roundabout, and entering (not leaving) is what commits to it.
  const met = new D.Session(proc, { mode: 2, blocked: true }); let t = 0;
  for (const id of ['mirror', 'signalL', 'left', 'slow']) { met.event(at(id), ++t); assert.equal(met.hazard, 'none', id); }
  met.event(at('scan'), ++t); assert.equal(met.hazard, 'shown');
  met.event(at('gap'), ++t); met.event(at('enter'), ++t); assert.equal(met.seq.includes('force'), true, 'entering is the commitment');
  const noSignal = run('roundabout-left', ev.filter((e, i) => ids[i] !== 'signalL' && ids[i] !== 'cancel')).report;
  assert.ok(noSignal.missing.includes(P.LABELS.signalL), JSON.stringify(noSignal.missing));
  // Switching the indicator off inside the roundabout is not the closing step: the round goes on until it is off after the exit.
  const i = ids.indexOf('enter');
  const early = run('roundabout-left', [...ev.slice(0, i + 1), sig(null), ev[i + 1]]);
  assert.equal(early.s.seq.includes('cancel'), false); assert.deepEqual(plain(early.report.missing), [P.LABELS.cancel]);
  assert.deepEqual(plain(run('roundabout-left', ev, { blocked: true }).report.risks), [P.LABELS.force]);
  // Its view is borrowed from the straight-ahead approach, and the place name says so.
  assert.ok(ctx.DRILLPANO.spot('roundabout-left').title.includes('这一项练左转'));
  assert.equal(ctx.DRILLPANO.spot('roundabout').title.includes('练左转'), false);
});
test('the three roundabout procedures share one look step and one note: the rule, then opposite before right, then look again', opts, () => {
  const ids = ['roundabout-left', 'roundabout', 'roundabout-right'];
  const looks = ids.map(id => P.byId(id).steps.find(st => st.id === 'scan').detail), notes = ids.map(id => P.byId(id).notes.at(-1));
  assert.equal(new Set(looks).size, 1); assert.equal(new Set(notes).size, 1);
  const look = looks[0], note = notes[0];
  // Each clause is there, in this order: a look text missing one of them, or with the two directions swapped, fails.
  const clauses = ['让所有已在环岛内的车，从哪个方向进来的都算', '自己的看法顺序', '先看对向', '亮着右边的转向灯、或没亮灯又朝你这边来',
    '等到确认它不经过你面前', '亮着左边的转向灯，也要看它真的出去', '对向清了再看右', '有车会经过你面前就等', '等过以后两边重新看一遍', '没有车会经过面前才走'];
  const at = clauses.map(c => look.indexOf(c));
  assert.ok(at.every((x, i) => x >= 0 && (i === 0 || x > at[i - 1])), JSON.stringify(at));
  for (const part of ['自己总结', '等过以后两边重新看', '没亮灯的车不能当它直行', '也要看它真的出去', '自行车和摩托车也算车', '（NSW 环岛页面）', '页面没有逐条写'])
    assert.ok(note.includes(part), part);
  // Nothing in either text tells the learner a vehicle can be disregarded.
  for (const text of [look, note]) assert.equal(/不管|不用|不必|直接走/.test(text), false, text);
  // Read aloud with the microphone on, neither text claims a step of these procedures.
  // … the generic words (打灯, 挂挡) included, which the page adds to each procedure's own cues.
  for (const id of ids) for (const text of [look, note]) assert.deepEqual(plain(V.match(text, Object.assign(P.vocab(P.byId(id)), D.generic(P.byId(id))))), [], id);
  assert.deepEqual(plain(V.match('它往右打灯', Object.assign(P.vocab(P.byId('roundabout')), D.generic(P.byId('roundabout'))))), ['*signal'], 'the wording this text must avoid');
});
test('the indicator step comes before the mirror step in every procedure that has both before its manoeuvre', opts, () => {
  const seen = [];
  for (const p of P.PROCS) {
    const ids = p.steps.map(st => st.id), gate = ids.indexOf(p.gate || p.steps.find(st => st.ends)?.id || p.action);
    const sig = ids.findIndex((id, i) => i < gate && (id === 'signalL' || id === 'signalR')), mirror = ids.indexOf('mirror');
    if (sig < 0 || mirror < 0) continue;
    seen.push(p.id);
    assert.ok(sig < mirror, `${p.id}: ${ids.join(' ')}`);
  }
  assert.deepEqual(plain(seen), ['kerb-start', 'kerb-stop', 'turn-left', 'turn-right', 'roundabout-left', 'roundabout-right', 'lane-change', 'reverse-park', 'three-point']);
  // The both-direction turn card says the same.
  const first = plain(P.cards())[2][1][0];
  assert.ok(first.indexOf('方向灯') >= 0 && first.indexOf('方向灯') < first.indexOf('看镜'), first);
});
test('kerb stop: indicator, slow, left mirror, left blind spot, then toward the kerb, straighten and stop, parking brake and P', opts, () => {
  const proc = P.byId('kerb-stop'), ids = proc.steps.map(st => st.id), L = P.LABELS;
  assert.deepEqual(plain(ids), ['scan', 'signalL', 'slow', 'mirror', 'headL', 'toKerb', 'park', 'secure', 'cancel']);
  const ev = perfect(proc), at = id => ev[ids.indexOf(id)], without = (...drop) => ev.filter((e, i) => !drop.includes(ids[i]));
  // Every approach step comes before steering toward the kerb; done after it, each is an order error by name.
  for (const id of ['signalL', 'slow', 'mirror', 'headL']) {
    const late = run('kerb-stop', [...without(id, 'park', 'secure', 'cancel'), at(id), at('park'), at('secure'), at('cancel')]).report;
    assert.ok(late.order.includes(`${L[id]} 应在 ${L.toKerb} 之前`), id + ' ' + JSON.stringify(late.order));
  }
  // Securing the car before it has stopped is an order error too.
  const early = run('kerb-stop', [...without('park', 'secure', 'cancel'), at('secure'), at('park'), at('cancel')]).report;
  assert.ok(early.order.includes(`${L.park} 应在 ${L.secure} 之前`), JSON.stringify(early.order));
  // With a cyclist coming up on the left, steering toward the kerb is what commits to it.
  const met = new D.Session(proc, { mode: 2, blocked: true }); let t = 0;
  for (const id of ['scan', 'signalL', 'slow', 'mirror', 'headL']) met.event(at(id), ++t);
  assert.equal(met.hazard, 'shown'); met.event(at('toKerb'), ++t); assert.equal(met.seq.includes('force'), true);
  // The words for the two new steps, and the parking brake before P in the text the learner reads.
  const vocab = P.vocab(proc);
  for (const heard of ['驶向路边', '向路边靠']) assert.deepEqual(plain(V.match(heard, vocab)), ['toKerb'], heard);
  assert.deepEqual(plain(V.match('靠边停车', vocab)), [], 'naming the manoeuvre is not steering toward the kerb');
  for (const heard of ['回正', '停稳', '慢慢滑行']) assert.deepEqual(plain(V.match(heard, vocab)), ['park'], heard);
  const secure = proc.steps.find(st => st.id === 'secure').detail;
  assert.ok(secure.indexOf('手刹') >= 0 && secure.indexOf('手刹') < secure.indexOf('P 挡'), secure);
});
test('left and right turn: indicator, slow, position, look, then mirror and blind spot together just before the turn', opts, () => {
  const ids = id => plain(P.byId(id).steps.map(st => st.id));
  assert.deepEqual(ids('turn-left'), ['signalL', 'slow', 'left', 'scan', 'mirror', 'headL', 'gap', 'move', 'cancel']);
  assert.deepEqual(ids('turn-right'), ['signalR', 'slow', 'right', 'scan', 'mirror', 'headR', 'gap', 'move', 'cancel']);
  // A guided left turn walks that order: the mirror is not accepted until the look ahead is done.
  const s = new D.Session(P.byId('turn-left'), { mode: 1 });
  s.event(sig('L'), 1); assert.equal(s.event(say('mirror'), 2), null);
  for (const id of ['slow', 'left', 'scan']) assert.ok(s.event(say(id), 3), id);
  assert.ok(s.event(say('mirror'), 4)); assert.equal(s.current().id, 'headL');
});
test('the blind-spot step follows the mirror step at once wherever a procedure has both', opts, () => {
  const seen = [];
  for (const p of P.PROCS) {
    const ids = p.steps.map(st => st.id), m = ids.indexOf('mirror'), h = ids.findIndex(id => id === 'headL' || id === 'headR');
    if (m < 0 || h < 0) continue;
    seen.push(p.id); assert.equal(h, m + 1, `${p.id}: ${ids.join(' ')}`);
  }
  assert.deepEqual(plain(seen), ['kerb-start', 'kerb-stop', 'turn-left', 'turn-right', 'lane-change', 'three-point']);
  // In the three-point turn the five seconds are waited out first, so the looks are fresh when the car moves.
  assert.deepEqual(plain(P.byId('three-point').steps.slice(0, 6).map(st => st.id)), ['signalR', 'five', 'mirror', 'headR', 'gap', 'out']);
});
test('the turns say what to look at and who to give way to, and a left turn names no oncoming traffic', opts, () => {
  const look = id => P.byId(id).steps.find(st => st.id === 'scan').detail;
  const both = ['标志和地面箭头', '右侧来车（要让）', '让所有在路口内、正在进入或驶近路口的车', '正在横过你要转入那条路的行人（要让）', '留意摩托车和转弯的自行车'];
  for (const part of both) assert.ok(look('turn-left').includes(part), part);
  for (const part of [...both, '对向直行的车和对向左转的车（都要让）']) assert.ok(look('turn-right').includes(part), part);
  // Traffic lights are not in the pages this text cites, so it does not speak for them.
  for (const id of ['turn-left', 'turn-right']) assert.equal(look(id).includes('信号灯'), false);
  assert.equal(look('turn-left').includes('对向'), false, 'a left turn does not cross the oncoming lane');
  for (const id of ['turn-left', 'turn-right']) assert.ok(P.byId(id).sources.includes('intersections') && P.SOURCES.intersections.url.endsWith('/intersections'));
});
test('dashboard: a kerb start begins parked, every other procedure on the move, and each control step moves its own tell-tale', opts, () => {
  const kerb = P.byId('kerb-start');
  assert.deepEqual(plain(D.dash(kerb, [])), { belt: false, park: true, gear: 'P' });
  assert.deepEqual(plain(D.dash(kerb, ['belt'])), { belt: true, park: true, gear: 'P' });
  assert.deepEqual(plain(D.dash(kerb, ['belt', 'signalR'])), { belt: true, park: true, gear: 'P' });
  assert.deepEqual(plain(D.dash(kerb, ['belt', 'signalR', 'gearD'])), { belt: true, park: false, gear: 'D' });
  // A step that was skipped leaves its light alone: the car shows what was done.
  assert.deepEqual(plain(D.dash(kerb, ['signalR', 'gearD', 'move'])), { belt: false, park: false, gear: 'D' });
  for (const p of P.PROCS) if (p.id !== 'kerb-start') assert.deepEqual(plain(D.dash(p, [])), { belt: true, park: false, gear: 'D' }, p.id);
  const park = P.byId('reverse-park');
  assert.deepEqual(plain(D.dash(park, ['gearR'])), { belt: true, park: false, gear: 'R' });
  assert.deepEqual(plain(D.dash(park, ['gearR', 'reverse', 'park', 'secure'])), { belt: true, park: true, gear: 'P' });
  assert.deepEqual(plain(D.dash(P.byId('three-point'), ['out', 'gearR', 'back', 'gearD'])), { belt: true, park: false, gear: 'D' });
  // Only the kerb start is marked as beginning parked, and it is the one procedure with a seat-belt step.
  assert.deepEqual(plain(P.PROCS.filter(p => p.parked).map(p => p.id)), ['kerb-start']);
  assert.deepEqual(plain(P.PROCS.filter(p => p.steps.some(st => st.id === 'belt')).map(p => p.id)), ['kerb-start']);
});
test('spoken cues: another written form of the same word is the same cue; a different word is not', opts, () => {
  const kerb = P.vocab(P.byId('kerb-start')), turn = P.vocab(P.byId('three-point'));
  for (const heard of ['前进档', '前进檔', '前进擋', '前进挡']) assert.deepEqual(plain(V.match(heard, turn)), ['gearD'], heard);
  for (const heard of ['挂Ｄ', '挂 d']) assert.deepEqual(plain(V.match(heard, kerb)), ['gearD'], heard);
  assert.deepEqual(plain(V.match('看见', kerb)), [], 'a word that only sounds alike is for a taught alias');
  // An alias is stored in the folded form, so teaching 挂档 where 挂挡 is already a cue changes nothing.
  const mem = new Map(), storage = { getItem: k => mem.get(k) ?? null, setItem: (k, v) => mem.set(k, v) };
  assert.equal(V.addAlias(storage, kerb, 'gearD', '挂档'), null); assert.deepEqual(plain(V.loadAliases(storage)), {});
  // A cue that begins with a negation character (没车) negates nothing after it; a real negation still does.
  for (const [heard, proc, want] of [['没车起步', 'kerb-start', ['gap', 'move']], ['安全了没车起步', 'kerb-start', ['gap', 'gap', 'move']], ['没车转弯', 'turn-left', ['gap', 'move']], ['没车变道', 'lane-change', ['gap', 'move']]])
    assert.deepEqual(plain(V.match(heard, P.vocab(P.byId(proc)))), want, heard);
  for (const heard of ['不要起步', '还没起步', '没有空隙']) assert.deepEqual(plain(V.match(heard, kerb)), [], heard);
  // A phrase with a pause in it could never be heard as one alias, so it is refused; and a generic word
  // (打灯, 挂挡) cannot be taught as one step's alias where the procedure uses it generically.
  assert.ok(V.addAlias(storage, kerb, 'belt', '安全，袋')); assert.deepEqual(plain(V.loadAliases(storage)), {});
  const park = P.byId('reverse-park'), withGeneric = Object.assign(P.vocab(park), D.generic(park));
  assert.ok(V.addAlias(storage, withGeneric, 'gearR', '挂挡')); assert.ok(V.addAlias(storage, withGeneric, 'signalL', '打灯'));
  assert.deepEqual(plain(V.loadAliases(storage)), {});
});
test('spoken cues: of several readings the first that holds a cue is taken; with none, the best reading is reported unmatched', opts, () => {
  const kerb = P.vocab(P.byId('kerb-start'));
  assert.deepEqual(plain(V.best(['今天天气不错', '看右镜', '打右灯'], kerb)), { text: '看右镜', ids: ['mirror'] });
  assert.deepEqual(plain(V.best(['打右灯', '看右镜'], kerb)), { text: '打右灯', ids: ['signalR'] });
  assert.deepEqual(plain(V.best(['今天天气不错', '明天也是'], kerb)), { text: '今天天气不错', ids: [] });
  assert.deepEqual(plain(V.best(['没看镜', '看镜'], kerb)), { text: '看镜', ids: ['mirror'] });
  assert.deepEqual(plain(V.best('看镜', kerb)), { text: '看镜', ids: ['mirror'] });
  assert.deepEqual(plain(V.best([], kerb)), { text: '', ids: [] });
  // A guided round waits for one step: the reading that holds that step's cue is preferred to an earlier one that holds another.
  assert.deepEqual(plain(V.best(['安全带了', '看右镜'], kerb, 'mirror')), { text: '看右镜', ids: ['mirror'] });
  assert.deepEqual(plain(V.best(['安全带了', '看右镜'], kerb, 'gap')), { text: '安全带了', ids: ['belt'] });
});
test('a word for a kind of step is read from where the learner is: 打灯 is the next indicator step, 挂挡 the next gear step', opts, () => {
  const vocabOf = id => Object.assign(P.vocab(P.byId(id)), D.generic(P.byId(id)));
  const hear = (s, text, t) => Array.from(V.match(text, vocabOf(s.proc.id))).map(id => s.resolve(id)).filter(Boolean).map(id => s.event(eventOf(s.proc, id), t));
  const eventOf = (proc, id) => { const st = proc.steps.find(x => x.id === id); return st.detect.startsWith('signal:') ? sig(st.detect === 'signal:off' ? null : st.detect.slice(7)) : say(id); };
  // Kerb start: 打灯 is the right indicator; 挂挡 is its own cue there.
  const kerb = new D.Session(P.byId('kerb-start'), { mode: 2 });
  assert.deepEqual(hear(kerb, '安全带，打灯', 1), ['belt', 'signalR']); assert.equal(kerb.signal.side, 'R');
  assert.deepEqual(hear(kerb, '挂挡', 2), ['gearD']);
  assert.deepEqual(hear(kerb, '打灯', 3), [], 'no indicator step is left, so the word claims nothing and the five seconds keep running');
  assert.equal(kerb.signal.since, 1);
  // Three-point turn: 挂挡 is reverse first, then drive.
  const turn = new D.Session(P.byId('three-point'), { mode: 2 });
  turn.event(say('out'), 1); assert.deepEqual(hear(turn, '挂挡', 2), ['gearR']);
  turn.event(say('back'), 3); assert.deepEqual(hear(turn, '换挡', 4), ['gearD']); assert.deepEqual(hear(turn, '挂挡', 5), []);
  // A gear the learner never named in its own stage does not swallow the word later: in the third stage 挂挡 is drive.
  const late = new D.Session(P.byId('three-point'), { mode: 2 });
  late.event(say('out'), 1); late.event(say('back'), 2); assert.deepEqual(hear(late, '挂挡', 3), ['gearD']);
  const early = new D.Session(P.byId('three-point'), { mode: 2 }); assert.deepEqual(hear(early, '挂挡', 1), [], 'no gear step in the first stage');
  // Roundabout right: 打灯 is the right indicator on approach, and the left one at the exit.
  const round = new D.Session(P.byId('roundabout-right'), { mode: 2 });
  assert.deepEqual(hear(round, '打灯', 1), ['signalR']); assert.deepEqual(hear(round, '打转向灯', 2), ['exitL']);
  // A guided round reads it as the current step only.
  const guided = new D.Session(P.byId('kerb-start'), { mode: 1 });
  assert.equal(guided.resolve('*signal'), null); guided.event(say('belt'), 1); assert.equal(guided.resolve('*signal'), 'signalR');
  assert.equal(guided.resolve('*gear'), null); assert.equal(guided.resolve('mirror'), 'mirror');
  // Switching the indicator off is never heard as switching one on, and a procedure gets only the kinds it has.
  for (const text of ['取消转向灯', '关灯', '转向灯']) assert.deepEqual(plain(V.match(text, vocabOf('kerb-stop')).filter(id => id.startsWith('*'))), [], text);
  assert.deepEqual(Object.keys(D.generic(P.byId('roundabout'))), ['*signal']); assert.deepEqual(Object.keys(D.generic(P.byId('kerb-start'))), ['*signal', '*gear']);
  // The step's own cue wins over the generic word: in the kerb start 挂挡 is heard once, as its step.
  assert.deepEqual(plain(V.match('挂挡', vocabOf('kerb-start'))), ['gearD']);
});
test('recogniser: asks for several readings and interim results, and passes each result on with one key per utterance', opts, () => {
  const made = [];
  ctx.SpeechRecognition = class { constructor() { made.push(this); } start() { if (this.onstart) this.onstart(); } abort() {} };
  const heard = [], voice = V.create({ onHeard: (alts, final, key) => heard.push([plain(alts), final, key]), onStatus() {} });
  voice.start();
  const r = made[0], result = (final, ...texts) => Object.assign(texts.map(transcript => ({ transcript })), { isFinal: final });
  assert.equal(r.maxAlternatives, V.ALTERNATIVES); assert.ok(V.ALTERNATIVES > 1); assert.equal(r.interimResults, true); assert.equal(r.lang, 'zh-CN'); assert.equal(r.continuous, true);
  r.onresult({ resultIndex: 0, results: [result(false, '安全')] });
  r.onresult({ resultIndex: 0, results: [result(true, '安全带', '安全袋')] });
  r.onresult({ resultIndex: 1, results: [result(true, '安全带', '安全袋'), result(true, '打右灯')] });
  assert.deepEqual(heard.map(h => h.slice(0, 2)), [[['安全'], false], [['安全带', '安全袋'], true], [['打右灯'], true]]);
  assert.equal(heard[0][2], heard[1][2], 'interim and final of one utterance share a key');
  assert.notEqual(heard[1][2], heard[2][2]);
  // Two results delivered in one event are two utterances.
  const before = heard.length; r.onresult({ resultIndex: 5, results: Object.assign([], { 5: result(true, '看镜'), 6: result(true, '观察'), length: 7 }) });
  assert.equal(heard.length, before + 2); assert.notEqual(heard[before][2], heard[before + 1][2]); heard.length = before;
  // After the service ends and restarts, result indexes start again: the key must not repeat.
  r.onend(); made[1].onresult({ resultIndex: 0, results: [result(true, '看镜')] });
  assert.notEqual(heard[3][2], heard[0][2]);
  voice.dispose(); delete ctx.SpeechRecognition;
});
test('cues are the short forms: 打左灯 / 打右灯, 看左镜 / 看右镜 by the side moved to, 左盲点 / 右盲点', opts, () => {
  const cue = (id, step) => P.byId(id).steps.find(st => st.id === step).cue;
  const mirrors = Object.fromEntries(P.PROCS.map(p => [p.id, cue(p.id, 'mirror')]));
  assert.deepEqual(plain(mirrors), { 'kerb-start': '看右镜', 'kerb-stop': '看左镜', 'turn-left': '看左镜', 'turn-right': '看右镜',
    'roundabout-left': '看左镜', roundabout: '看镜', 'roundabout-right': '看右镜', 'lane-change': '看右镜', 'reverse-park': '看左镜', 'three-point': '看右镜' });
  for (const p of P.PROCS) for (const st of p.steps) {
    if (st.id === 'signalL') assert.equal(st.cue, '打左灯', p.id);
    if (st.id === 'signalR') assert.equal(st.cue, '打右灯', p.id);
    if (st.id === 'headL') assert.equal(st.cue, '左盲点', p.id);
    if (st.id === 'headR') assert.equal(st.cue, '右盲点', p.id);
    assert.equal(/盲区|转向灯/.test(st.cue), false, `${p.id}: ${st.cue}`);
  }
  // A report names a step by the same short words.
  assert.deepEqual(plain([P.LABELS.signalL, P.LABELS.signalR, P.LABELS.headL, P.LABELS.headR]), ['打左灯', '打右灯', '左盲点', '右盲点']);
  const { report } = run('kerb-stop', perfect(P.byId('kerb-stop')).filter(e => e.type !== 'head'));
  assert.deepEqual(plain(report.missing), ['左盲点']);
});
test('parking and turning-around procedures state no invented reference point', opts, () => {
  for (const id of ['reverse-park', 'three-point']) assert.equal(P.byId(id).coachRef, '');
  for (const id of ['kerb-start', 'turn-left']) assert.equal(P.byId(id).coachRef, undefined);
});
test('self-test: a missing step is named and costs the clean round', opts, () => {
  const { report } = run('kerb-start', KERB.filter(e => !(e.type === 'head')));
  assert.deepEqual(plain(report.missing), [P.LABELS.headR]);
  assert.equal(report.grade, 'ok'); assert.equal(report.ok, false);
});
test('self-test: a step out of order is reported as an order error', opts, () => {
  const { report } = run('lane-change', [say('mirror'), sig('R'), say('gap'), say('move'), head('R'), sig(null)]);
  assert.deepEqual(plain(report.missing), []);
  assert.ok(report.order.some(line => line.startsWith(P.LABELS.headR)), JSON.stringify(report.order));
});
test('self-test: the kerb signal must have been on for five seconds, measured from both sides', opts, () => {
  const at = gap => run('kerb-start', [...READY, gap, ...LOOK, say('gap'), say('move'), sig(null)]).report;
  const short = at(1.9); // + six half-second events after the indicator = 4.9 s
  assert.deepEqual(plain(short.missing), [P.LABELS.five]); assert.match(short.timing[0], /4\.9 秒/);
  const enough = at(2);
  assert.equal(enough.grade, 'good'); assert.deepEqual(plain(enough.timing), []);
});
test('self-test: switching the indicator off and on again restarts the five seconds', opts, () => {
  const { report } = run('kerb-start', [...READY, 5, sig(null), sig('R'), ...LOOK, say('gap'), say('move'), sig(null)]);
  assert.deepEqual(plain(report.missing), [P.LABELS.five]);
});
test('self-test with a hazard: moving without waiting is a risk, however complete the steps', opts, () => {
  const { report, s } = run('kerb-start', KERB, { blocked: true });
  assert.equal(s.announce, P.byId('kerb-start').hazard.text);
  assert.deepEqual(plain(report.risks), [P.LABELS.force]); assert.equal(report.grade, 'bad');
});
test('self-test with a hazard: moving while still waiting is a risk; after it clears the checks must be redone', opts, () => {
  const upTo = [...READY, 5, ...LOOK, say('wait')];
  const early = run('kerb-start', [...upTo, 1, head('R'), say('gap'), say('move'), sig(null)], { blocked: true }).report;
  assert.deepEqual(plain(early.risks), [P.LABELS.force]);
  const noRecheck = run('kerb-start', [...upTo, 4, say('move'), sig(null)], { blocked: true }).report;
  assert.equal(noRecheck.risks.length, 0); assert.ok(noRecheck.order.length >= 1); assert.notEqual(noRecheck.grade, 'good');
  const good = run('kerb-start', [...upTo, 4, head('R'), say('gap'), say('move'), sig(null)], { blocked: true });
  assert.equal(good.report.grade, 'good'); assert.equal(good.s.hazard, 'clear');
});
test('self-test with a hazard hung on a step SWCORE does not re-check: looking back again is required', opts, () => {
  const proc = P.byId('reverse-park'), i = proc.steps.findIndex(st => st.id === 'headB');
  const pre = perfect(proc).slice(0, i + 1), post = perfect(proc).slice(i + 1);
  const skipped = run('reverse-park', [...pre, say('wait'), 4, ...post], { blocked: true }).report;
  assert.ok(skipped.order.some(line => line.includes(P.LABELS.headB)), JSON.stringify(skipped.order));
  const redone = run('reverse-park', [...pre, say('wait'), 4, head('B'), ...post], { blocked: true }).report;
  assert.equal(redone.grade, 'good', JSON.stringify([redone.missing, redone.order, redone.risks]));
});
test('three-point turn: head checks count for the move they precede', opts, () => {
  const proc = P.byId('three-point');
  // Looking right twice at the kerb must not be taken as the check before the second move.
  const events = perfect(proc); events.splice(events.findIndex(e => e.type === 'head') + 1, 0, head('R'));
  assert.equal(run('three-point', events).report.grade, 'good');
  const noSecond = perfect(proc).filter((e, i) => proc.steps[i].id !== 'headL2');
  assert.deepEqual(plain(run('three-point', noSecond).report.missing), [P.LABELS.headL2]);
});
test('guided mode advances only on the current step, the timer step waits for five seconds, a skip is not clean', opts, () => {
  const s = new D.Session(P.byId('kerb-start'), { mode: 1, blocked: true });
  assert.equal(s.blocked, false);
  assert.equal(s.event(say('mirror'), 1), null); assert.equal(s.index, 0);
  for (const [e, t] of [[say('belt'), 1], [sig('R'), 2], [say('gearD'), 3]]) assert.ok(s.event(e, t));
  assert.equal(s.current().id, 'five'); s.tick(6.9); assert.equal(s.current().id, 'five'); s.tick(7); assert.equal(s.current().id, 'scan');
  for (const [e, t] of [[say('scan'), 8], [say('mirror'), 9]]) assert.ok(s.event(e, t));
  assert.equal(s.event(head('L'), 10), null); assert.ok(s.event(head('R'), 10));
  s.skip(); for (const [e, t] of [[say('move'), 12], [sig(null), 13]]) assert.ok(s.event(e, t));
  assert.equal(s.done, true); assert.equal(s.report.grade, 'ok'); assert.equal(s.report.skipped, 1);
});
test('head tracker: calibrates front/left/right, fires once per held turn, in the learner\'s own left and right', opts, () => {
  for (const leftSign of [1, -1]) {
    const tr = new D.HeadTracker(), f = d => ({ head: 0.1 + d * leftSign, leftSign }); let t = 0;
    const hold = (d, ms) => { let out = null; for (let i = 0; i <= ms; i += 50) { out = tr.observe(f(d), t) || out; t += 50; } return out; };
    hold(0, 1100); assert.equal(tr.stage, 1);
    hold(-0.2, 800); assert.equal(tr.stage, 1, 'a right turn must not record the left pose');
    hold(0.2, 800); assert.equal(tr.stage, 2); hold(0, 200); hold(-0.2, 800); assert.equal(tr.ready(), true);
    hold(0, 200);
    assert.equal(hold(0.2, 400), 'L'); assert.equal(hold(0.2, 400), null, 'one event per turn');
    hold(0, 200); assert.equal(hold(-0.2, 400), 'R');
    hold(0, 200); assert.equal(hold(0.08, 400), null, 'a glance well short of the calibrated turn is not a head check');
    hold(0, 200); assert.equal(hold(0.2, 100), null, 'too brief');
    assert.equal(tr.observe(null, t), null);
  }
});
test('habit: stable needs clean self-tests on three different days and a clean latest round', opts, () => {
  const r = (g, day, mode = 2) => ({ item: D.item('kerb-start', mode), g, at: `2026-11-${day}T10:00:00` });
  assert.equal(D.habit([r('good', 21), r('good', 21), r('good', 21)], 'kerb-start').stable, false);
  assert.equal(D.habit([r('good', 21), r('good', 22), r('good', 23, 1)], 'kerb-start').stable, false);
  const ok = D.habit([r('good', 21), r('bad', 22), r('good', 22), r('good', 23)], 'kerb-start');
  assert.deepEqual(plain(ok), { n: 4, streak: 2, days: 3, stable: true });
  assert.equal(D.habit([r('good', 21), r('good', 22), r('good', 23), r('ok', 23)], 'kerb-start').stable, false);
  assert.equal(D.habit([r('good', 21)], 'kerb-stop').n, 0);
});
test('spoken cues: found inside a sentence, in order; longest phrase wins; a negated cue is not a claim', opts, () => {
  const kerb = P.vocab(P.byId('kerb-start')), park = P.vocab(P.byId('reverse-park'));
  assert.deepEqual(plain(V.match('先看镜，然后打右灯。', kerb)), ['mirror', 'signalR']);
  assert.deepEqual(plain(V.match('挂倒车挡，观察，倒车', park)), ['gearR', 'scan', 'reverse']);
  assert.deepEqual(plain(V.match('不要起步，我等', kerb)), ['wait']);
  assert.deepEqual(plain(V.match('没看镜', kerb)), []);
  assert.deepEqual(plain(V.match('今天天气不错', kerb)), []);
  assert.equal(kerb.headR, undefined, 'a head check cannot be claimed by saying it');
  assert.equal(kerb.five, undefined);
});
test('personal aliases: stored per cue, refused when empty, long, or heard as another cue', opts, () => {
  const mem = new Map(), storage = { getItem: k => mem.get(k) ?? null, setItem: (k, v) => mem.set(k, v) };
  const kerb = P.vocab(P.byId('kerb-start'));
  assert.equal(V.addAlias(storage, kerb, 'mirror', '看见。'), null);
  assert.ok(V.addAlias(storage, kerb, 'mirror', '   '));
  assert.ok(V.addAlias(storage, kerb, 'mirror', '我今天想说很多很多别的话'));
  assert.ok(V.addAlias(storage, kerb, 'mirror', '起步'));
  assert.equal(V.addAlias(storage, kerb, 'mirror', '看镜'), null);
  assert.deepEqual(plain(V.loadAliases(storage)), { mirror: ['看见'] });
  assert.deepEqual(plain(V.match('看见', V.withAliases(kerb, V.loadAliases(storage)))), ['mirror']);
  assert.deepEqual(plain(V.match('看见', kerb)), []);
  mem.set(V.KEY, '[1,2]'); assert.deepEqual(plain(V.loadAliases(storage)), {});
});

// ---- found by hostile review, 2026-11-21: each of these was graded wrong before ----
test('ending a self-test while still waiting is not a clean round: every step not done is missing', opts, () => {
  const { report } = run('kerb-start', [say('mirror'), say('scan'), head('R'), say('wait')], { blocked: true });
  assert.equal(report.grade, 'bad'); assert.equal(report.ok, false);
  for (const id of ['belt', 'signalR', 'gearD', 'five', 'gap', 'move', 'cancel']) assert.ok(report.missing.includes(P.LABELS[id]), id);
});
test('ending a guided round early is not a clean round', opts, () => {
  const s = new D.Session(P.byId('kerb-start'), { mode: 1 }); s.event(say('belt'), 1);
  const report = s.finish();
  assert.equal(report.grade, 'bad'); assert.equal(report.ok, false); assert.equal(report.left, 9);
});
test('three-point turn: looking left as well as right at the kerb costs nothing', opts, () => {
  const proc = P.byId('three-point'), events = perfect(proc);
  events.splice(events.findIndex(e => e.type === 'head'), 0, head('L'));
  const { report } = run('three-point', events);
  assert.equal(report.grade, 'good', JSON.stringify([report.missing, report.order]));
});
test('a negation governs a cue a few characters on, within its clause only', opts, () => {
  const kerb = P.vocab(P.byId('kerb-start'));
  for (const text of ['还不能起步', '现在不可以驶出', '不用等待', '没有空隙']) assert.deepEqual(plain(V.match(text, kerb)), [], text);
  assert.deepEqual(plain(V.match('没有空隙，我等', kerb)), ['wait']);
  assert.deepEqual(plain(V.match('不行。看镜，起步', kerb)), ['mirror', 'move']);
});
test('every cue the system reads out, said back, claims its own step and no other', opts, () => {
  for (const proc of P.PROCS) for (const st of proc.steps) {
    if (st.detect === 'timer' || st.detect.startsWith('head:')) continue;
    assert.deepEqual([...new Set(V.match(st.cue, P.vocab(proc)))], [st.id], `${proc.id}: ${st.cue}`);
    assert.deepEqual([...new Set(V.match(P.LABELS[st.id], P.vocab(proc)))].filter(id => id !== st.id), [], `${proc.id}: label of ${st.id}`);
  }
});
test('a self-test is not cut off by a pause after the manoeuvre', opts, () => {
  const proc = P.byId('reverse-park'), i = proc.steps.findIndex(st => st.id === 'reverse');
  const { report } = run('reverse-park', [...perfect(proc).slice(0, i + 1), 60, ...perfect(proc).slice(i + 1)]);
  assert.equal(report.grade, 'good', JSON.stringify(report.missing));
});
test('re-checking while the hazard is still there does not count; it must follow the all-clear', opts, () => {
  const upTo = [...READY, 5, ...LOOK, say('wait')];
  const { report } = run('kerb-start', [...upTo, head('R'), say('gap'), 4, say('move'), sig(null)], { blocked: true });
  assert.equal(report.risks.length, 0);
  assert.deepEqual(plain(report.order), [`危险过去后要重新做：${P.LABELS.gap}`, `危险过去后要重新做：${P.LABELS.headR}`]);
});
test('indicator switched off and on before moving, or wait said again, is not an error once done properly', opts, () => {
  const again = run('kerb-start', [...READY, 2, sig(null), sig('R'), 5, ...LOOK, say('gap'), say('move'), sig(null)]).report;
  assert.equal(again.grade, 'good', JSON.stringify(again.order));
  const upTo = [...READY, 5, ...LOOK, say('wait')];
  const twice = run('kerb-start', [...upTo, 4, head('R'), say('gap'), say('wait'), say('move'), sig(null)], { blocked: true }).report;
  assert.equal(twice.grade, 'good', JSON.stringify(twice.order));
  const idle = run('kerb-start', [say('wait'), ...KERB]);
  assert.equal(idle.report.grade, 'good'); assert.equal(idle.s.seq.includes('wait'), false);
});
test('reverse park: a glance back before selecting reverse does not meet the hazard', opts, () => {
  const s = new D.Session(P.byId('reverse-park'), { mode: 2, blocked: true });
  s.event(head('L'), 1); assert.equal(s.hazard, 'none');
  for (const id of ['mirror', 'slow', 'beside', 'gearR']) s.event(say(id), 2);
  s.event(head('B'), 3); assert.equal(s.hazard, 'shown');
});
test('head tracker: a dropped frame does not repeat a turn, a tiny calibrated turn sets no hair trigger, re-arming needs a return to front', opts, () => {
  const make = amp => {
    const tr = new D.HeadTracker(); let t = 0;
    const hold = (d, ms) => { const out = []; for (let i = 0; i <= ms; i += 50) { const r = tr.observe(d === null ? null : { head: d, leftSign: 1 }, t); if (r) out.push(r); t += 50; } return out; };
    hold(0, 1100); hold(amp, 800); hold(0, 200); hold(-amp, 800); hold(0, 200); assert.equal(tr.ready(), true);
    return hold;
  };
  let hold = make(0.2);
  assert.deepEqual([...hold(0.2, 300), ...hold(null, 50), ...hold(0.2, 300)], ['L']);
  hold(0, 200);
  assert.deepEqual([...hold(0.2, 300), ...hold(0.08, 300), ...hold(0.2, 300)], ['L'], 'easing off without returning to front is one turn');
  assert.deepEqual([...hold(0.02, 200), ...hold(0.2, 300)], ['L'], 'back to front re-arms');
  hold = make(0.045);
  assert.deepEqual(hold(0.03, 400), [], 'above 60% of a 0.045 calibration, below the calibration movement itself');
  assert.deepEqual(hold(0.045, 400), ['L']);
});
test('the turn home card covers both directions and keeps the waiting-wheel condition', opts, () => {
  const turn = plain(P.cards())[2][1].join('');
  assert.ok(turn.includes('相应方向灯') && turn.includes('前轮朝前') && turn.includes('相应盲点'));
  assert.equal(turn.includes('打右灯'), false);
});
test('distances and counts in the parking notes are the official figures the scorer uses', opts, () => {
  const O = ctx.DRVSCORE.OFFICIAL, park = P.byId('reverse-park').notes.join(''), stop = P.byId('kerb-stop').notes.join('');
  // The Guide's kerb and direction-change lines (05/2026, read 2026-11-22) repeat the same official figures.
  const turn = P.byId('three-point').notes.join('');
  assert.ok(stop.includes('停稳后离路缘超过 1 米或妨碍交通不及格（p.35）') && stop.includes('碰到路缘立面不算不及格（p.32）') && stop.includes('骑上路缘在考试中任何时候都不及格（p.22）') && stop.includes('轮子不能碰路缘（Guide p.20）'));
  assert.ok(turn.includes(`最多 ${O.movesNarrow3pt} 次方向变换；能三次完成就要三次完成（Guide p.21）`) && turn.includes('骑上路缘不及格（p.22）'));
  assert.ok(park.includes(`最多 ${O.movesMax} 次`) && park.includes(`${O.reverseMax} 米`) && park.includes(`${O.kerbNear} 米`) && park.includes(`${O.parkGapMin}–${O.parkGapMax} 米`), park);
  assert.ok(stop.includes(`${O.kerbNear} 米`));
  assert.equal(O.kerbSignalS, 5);
});
test('aliases: refused when one character, or already taught for another cue; a damaged store is tolerated', opts, () => {
  const mem = new Map(), storage = { getItem: k => mem.get(k) ?? null, setItem: (k, v) => mem.set(k, v) };
  const kerb = P.vocab(P.byId('kerb-start'));
  assert.ok(V.addAlias(storage, kerb, 'wait', '我'));
  assert.equal(V.addAlias(storage, kerb, 'mirror', '看见'), null);
  assert.ok(V.addAlias(storage, kerb, 'scan', '看见'));
  assert.deepEqual(plain(V.loadAliases(storage)), { mirror: ['看见'] });
  mem.set(V.KEY, JSON.stringify({ mirror: 'abc', scan: 7 }));
  assert.deepEqual(plain(V.match('看镜', V.withAliases(kerb, V.loadAliases(storage)))), ['mirror']);
  assert.equal(V.addAlias(storage, kerb, 'mirror', '看见'), null);
  assert.deepEqual(plain(V.loadAliases(storage)).mirror, ['看见']);
});
test('Silverwater grading is unchanged by the optional labels argument', opts, () => {
  const C = ctx.SWCORE, sc = { cp: { id: 'x', rules: ['kerb'] }, blocked: false, red: false, required: ['mirror', 'move'], before: [['mirror', 'move']], action: 'move' };
  assert.equal(C.evaluate(sc, ['mirror', 'move']).ok, true);
  assert.deepEqual(plain(C.evaluate(sc, ['move', 'secure']).missing), [C.A.mirror]);
});

test('street imagery: each observation procedure has a spot on the Silverwater loop, parking manoeuvres have none', opts, () => {
  const N = ctx.DRILLPANO, C = ctx.SWCORE;
  const withSpot = P.PROCS.filter(p => N.spot(p.id)).map(p => p.id);
  assert.deepEqual(plain(withSpot), ['kerb-start', 'kerb-stop', 'turn-left', 'turn-right', 'roundabout-left', 'roundabout', 'roundabout-right', 'lane-change']);
  const cps = C.build().checkpoints;
  for (const id of withSpot) {
    const s = N.spot(id), cp = cps.find(c => c.id === N.SPOTS[id]);
    assert.ok(s.lat > -33.84 && s.lat < -33.80 && s.lon > 151.04 && s.lon < 151.08, id + ': not in Silverwater');
    assert.equal(s.heading, cp.heading); assert.equal(s.lat, cp.pos.lat); assert.equal(s.lon, cp.pos.lon); assert.equal(s.link, C.street(cp));
  }
  // The manoeuvre matches the kind of checkpoint used for it.
  const kinds = Object.fromEntries(C.SPECS.map(x => [x.id, x.kind]));
  assert.deepEqual(plain(withSpot.map(id => kinds[N.SPOTS[id]])), ['start', 'kerb', 'turnL', 'turnR', 'round', 'round', 'roundR', 'lane']);
  assert.equal(N.spot('roundabout').image.pano, C.IMAGERY.round.pano);
  assert.equal(N.spot('lane-change').image, null);
  assert.equal(N.spot('reverse-park'), null); assert.equal(N.spot('three-point'), null);
});

test('street imagery: where a head check points the view, and when the hazard is in it', opts, () => {
  const N = ctx.DRILLPANO, T = N.TUNE;
  assert.deepEqual([N.glance('L'), N.glance('R'), N.glance('B'), N.glance('x')], [-T.shoulder, T.shoulder, T.back, 0]);
  // The learner's own left is a turn of the view anticlockwise; a full calibrated turn is a shoulder check.
  assert.equal(N.follow(1), -T.shoulder); assert.equal(N.follow(-1), T.shoulder); assert.equal(N.follow(-0.5), T.shoulder / 2);
  assert.equal(N.follow(T.deadband - 0.01), 0); assert.equal(N.follow(-(T.deadband - 0.01)), 0);
  assert.equal(N.follow(5), -T.shoulder * T.ratioMax); assert.equal(N.follow(-5), T.shoulder * T.ratioMax);
  const sides = Object.fromEntries(P.PROCS.map(p => [p.id, N.hazardSide(p)]));
  assert.deepEqual(plain(sides), { 'kerb-start': 'R', 'kerb-stop': 'L', 'turn-left': 'F', 'turn-right': 'F', 'roundabout-left': 'F', roundabout: 'F', 'roundabout-right': 'F', 'lane-change': 'R', 'reverse-park': 'B', 'three-point': 'R' });
  assert.equal(N.facing(T.shoulder, 'R'), true); assert.equal(N.facing(0, 'R'), false); assert.equal(N.facing(-T.shoulder, 'R'), false);
  assert.equal(N.facing(-T.shoulder, 'L'), true); assert.equal(N.facing(T.shoulder, 'L'), false);
  assert.equal(N.facing(0, 'F'), true); assert.equal(N.facing(T.shoulder, 'F'), false);
  assert.equal(N.facing(T.back, 'B'), true); assert.equal(N.facing(0, 'B'), false);
  // Straight back is the same direction whichever way round the view got there: it shows either rear quarter.
  for (const side of ['L', 'R']) for (const off of [T.back, -T.back, T.rear, -T.rear]) assert.equal(N.facing(off, side), true, side + off);
  assert.equal(N.facing(T.rear - 1, 'L'), false); assert.equal(N.facing(-(T.rear - 1), 'R'), false);
  assert.equal(N.facing(T.back, 'F'), false);
  assert.equal(N.hazardSide({ steps: [] }), 'F');
  assert.equal(N.hazardSide({ steps: [{ id: 'a', detect: 'head:L' }], hazard: { on: 'a' } }), 'L');
  assert.equal(N.hazardSide({ steps: [{ id: 'a', detect: 'head:L' }], hazard: { on: 'a', at: 'F' } }), 'F');
});

test('head tracker: the turn is a signed share of the calibrated turn, whichever way the image is mirrored', opts, () => {
  for (const leftSign of [1, -1]) {
    const tr = new D.HeadTracker(), f = d => ({ head: 0.1 + d * leftSign, leftSign }); let t = 0;
    assert.equal(tr.turn(f(0.08)), 0, 'not calibrated yet');
    const hold = (d, ms) => { for (let i = 0; i <= ms; i += 50) { tr.observe(f(d), t); t += 50; } };
    hold(0, 1200); hold(0.08, 800); hold(-0.1, 800);
    assert.equal(tr.ready(), true);
    assert.ok(Math.abs(tr.turn(f(0.08)) - 1) < 1e-9); assert.ok(Math.abs(tr.turn(f(0.04)) - 0.5) < 1e-9);
    assert.ok(Math.abs(tr.turn(f(-0.1)) + 1) < 1e-9); assert.ok(Math.abs(tr.turn(f(-0.05)) + 0.5) < 1e-9);
    assert.equal(tr.turn(null), 0);
  }
});
