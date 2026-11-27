// Situation map (apps/personal/learner-driver): its points, what each says to do, and the drawing.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { REPO_ROOT } from './shim.mjs';
const base = path.join(REPO_ROOT, 'apps/personal/learner-driver/pages');
const opts = { skip: !fs.existsSync(path.join(base, 'road-map.js')) && 'personal app absent' };
const ctx = vm.createContext({});
if (!opts.skip) for (const name of ['procedures.js', 'road-map.js']) vm.runInContext(fs.readFileSync(path.join(base, name), 'utf8'), ctx, { filename: name });
const P = ctx.DRVPROC, M = ctx.DRVMAP;
const plain = x => JSON.parse(JSON.stringify(x));

test('the map covers the situations asked for, numbered along one drive, with four points off it', opts, () => {
  assert.ok(M && P, 'both scripts loaded');
  assert.deepEqual(plain(M.SPOTS.map(s => s.n)), ['1', '2', '3', '4', '5', '6', '7', '8', '9', 'A', 'B', 'C', 'D']);
  assert.equal(new Set(M.SPOTS.map(s => s.id)).size, M.SPOTS.length);
  const titles = M.SPOTS.map(s => s.title).join('|');
  for (const need of ['路边起步', '十字路口', '环岛', 'T 字路口：尽头路右转出', 'T 字路口：尽头路左转上主路', '主路进辅路', '靠边停车', '辅路上主路', '变道', 'T 字路口：从主路右转进支路', '倒车入位', '三点掉头', '人行横道'])
    assert.ok(titles.includes(need), need);
  assert.deepEqual(plain(M.byId('cross').options.map(o => o.label)), ['直行', '左转', '右转', '红绿灯右转']);
  assert.deepEqual(plain(M.byId('round').options.map(o => o.proc)), ['roundabout-right', 'roundabout', 'roundabout-left']);
  assert.equal(M.byId('nowhere'), null);
});
test('a point that is a drilled procedure shows that procedure\'s own steps; the others carry their own list', opts, () => {
  let drilled = 0, own = 0;
  for (const s of M.SPOTS) for (const o of s.options) {
    assert.ok(!!o.proc !== !!o.steps, `${s.id}/${o.label}: exactly one of proc and steps`);
    if (o.proc) { drilled++; assert.deepEqual(plain(M.steps(o)), plain(P.byId(o.proc).steps.map(st => st.cue)), s.id); }
    else { own++; assert.ok(o.steps.length >= 4, s.id); assert.notEqual(M.steps(o), o.steps, 'a copy, not the list itself'); }
    assert.ok(o.giveWay.length >= 1 && o.giveWay.every(x => typeof x === 'string' && x.length >= 4), s.id);
    assert.ok(o.sources.length >= 1, s.id);
    for (const k of o.sources) assert.ok(P.SOURCES[k], `${s.id}: unknown source ${k}`);
  }
  assert.equal(own, 4); assert.equal(drilled, 15);
  // Every drilled procedure can be reached from the map.
  const used = new Set(M.SPOTS.flatMap(s => s.options.map(o => o.proc).filter(Boolean)));
  assert.deepEqual(plain(P.PROCS.map(p => p.id).filter(id => !used.has(id))), []);
  // The own lists keep the house order: indicator, mirror, blind spot, then the move.
  for (const id of ['to-service', 'to-main']) {
    const st = M.byId(id).options[0].steps, side = id === 'to-service' ? '左' : '右';
    assert.deepEqual(plain(st.slice(0, 3)), [`打${side}灯`, `看${side}镜`, `${side}盲点`], id);
    assert.equal(st.at(-1), '回正关灯');
  }
});
test('what the official pages do not say is listed as not stated, not filled in', opts, () => {
  const unknown = id => (M.byId(id).options[0].unknown || []).join('');
  // Service roads are in none of the pages read: both service-road points say so and send the learner to the coach.
  for (const id of ['to-service', 'to-main']) { assert.ok(unknown(id).includes('官方页面没有提到辅路'), id); assert.ok(unknown(id).includes('按教练在实车上教的做'), id); }
  assert.ok(unknown('cross').includes('没有标志、没有标线时直行该让谁'));
  assert.ok(unknown('lane').includes('官方页面没写时间'));
  // Give-way lines that the pages do state.
  const give = (id, i) => M.byId(id).options[i || 0].giveWay.join('');
  assert.ok(give('t-right').includes('让连续道路上的所有车') && give('t-left').includes('让连续道路上的所有车'));
  assert.ok(give('t-into').includes('连续道路上对向直行的车') && give('t-into').includes('左转的车'));
  assert.ok(give('cross', 2).includes('对向直行的车和对向左转的车') && give('cross', 1).includes('对向') === false);
  assert.ok(give('to-main').includes('让那条车道里已有的车') && give('to-main').includes('让在你前面的车'));
  assert.ok(give('round').includes('所有已在环岛内的车'));
  // Traffic lights are spoken for by one option only, the one that cites the traffic lights page.
  const lit = []; for (const s of M.SPOTS) s.options.forEach((o, i) => { if (/信号灯|红绿灯|红灯|绿灯|黄灯/.test(o.label + o.giveWay.join('') + (o.gaps || []).join(''))) lit.push(s.id + '/' + i); });
  assert.deepEqual(lit, ['cross/3']); assert.ok(M.byId('cross').options[3].sources.includes('lights'));
  // The pedestrian crossing: its page's rules, and what that page does not say.
  for (const part of ['必须给正在过横道的行人让路', '车速要能在横道前减速停住', '不能超它', '前方路堵着时不能开上横道', '等所有行人离开横道才能走']) assert.ok(give('crossing').includes(part), part);
  assert.ok(unknown('crossing').includes('一眼看不清横道两头时要不要先停下：官方页面没写') && unknown('crossing').includes('按教练在实车上教的做'));
  assert.deepEqual(plain(M.byId('crossing').options[0].sources), ['crossings', 'guide']);
  // Practice advice with no official source is kept apart from the rules: one line, on one option.
  const tipped = []; for (const s of M.SPOTS) s.options.forEach((o, i) => { if (o.tips) tipped.push([s.id + '/' + i, plain(o.tips)]); });
  assert.deepEqual(tipped, [['cross/3', ['停在前车后面时，要能看到前车的后轮。官方的要求是上面那条：一到两个车身。']]]);
  for (const s of M.SPOTS) for (const o of s.options) assert.equal(o.giveWay.join('').includes('后轮'), false, s.id);
});
test('the drawing has one marker per point, marks the selected one, and the route passes each numbered point in order', opts, () => {
  const svg = M.svg('round');
  for (const s of M.SPOTS) assert.equal(svg.split(`data-spot="${s.id}"`).length - 1, 1, s.id);
  assert.ok(/class="rm-mark on" data-spot="round"[^>]*aria-pressed="true"/.test(svg));
  assert.equal(svg.split('aria-pressed="true"').length - 1, 1);
  // The picked marker carries a ring as well as its state: a shape, not a colour.
  assert.equal(svg.split('class="rm-ring"').length - 1, 1); assert.equal(M.svg('nowhere').includes('rm-ring'), false);
  assert.ok(/class="rm-mark rm-extra" data-spot="t-into"/.test(svg) && !/rm-extra[^>]*data-spot="start"/.test(svg));
  assert.ok(svg.includes(`<path class="rm-route" d="${M.ROUTE}"`) && svg.includes('role="button" tabindex="0"'));
  // The route (its points joined by straight lines) comes within a lane or two of each numbered point, in order.
  const pts = [...M.ROUTE.matchAll(/(-?\d+),(-?\d+)/g)].map(m => [+m[1], +m[2]]);
  const near = (a, b, q) => { const dx = b[0] - a[0], dy = b[1] - a[1], t = Math.max(0, Math.min(1, ((q[0] - a[0]) * dx + (q[1] - a[1]) * dy) / (dx * dx + dy * dy || 1))); return Math.hypot(q[0] - a[0] - t * dx, q[1] - a[1] - t * dy); };
  let from = 0;
  for (const s of M.SPOTS.filter(x => /\d/.test(x.n))) {
    let i = -1;
    for (let k = from; k < pts.length - 1 && i < 0; k++) if (near(pts[k], pts[k + 1], s.at) <= (s.id === 'round' ? 60 : 30)) i = k;  // the roundabout's point is its centre
    assert.ok(i >= 0, `${s.n} ${s.title}: the route does not pass it at or after segment ${from}`);
    from = i;
  }
  assert.equal(M.SPOTS.filter(x => /[A-Z]/.test(x.n)).length, 4, 'four points are lettered: off the drive');
  // The pedestrian crossing is drawn as stripes across the main road, under its point.
  const zebra = [...svg.matchAll(/<rect class="rm-zebra" x="(\d+)" y="(\d+)" width="(\d+)" height="(\d+)"/g)].map(m => m.slice(1).map(Number));
  assert.equal(zebra.length, 7); const at = M.byId('crossing').at;
  assert.ok(zebra.every(z => z[0] <= at[0] && at[0] <= z[0] + z[2] && z[1] >= 250 && z[1] + z[3] <= 330), 'across the main road (y 250 to 330), at the point');
  // With nothing picked, or an id that is no point, no marker is marked.
  assert.equal(M.svg('nowhere').includes('aria-pressed="true"'), false);
});

// The course's own table of least gaps (index.html, module 04), read from the page: action → [[side, seconds, metres], …] and its handbook page.
function courseGaps() {
  const html = fs.readFileSync(new URL('../../apps/personal/learner-driver/pages/index.html', import.meta.url), 'utf8');
  const table = html.slice(html.indexOf('<tr><th>动作</th><th>看哪边</th><th>最少空隙</th>'));
  const row = (label) => { const m = new RegExp('<td[^>]*>' + label + '</td>(.*?)</tr>(?:\\s*<tr>(?!<td[^>]*>[^<]*</td><td>)(.*?)</tr>)?').exec(table); assert.ok(m, label); return m[0]; };
  return { row };
}
test('the least gaps on the map are the figures and pages of the course table', opts, () => {
  const { row } = courseGaps(), gaps = id => plain(M.byId(id.split('/')[0]).options[+id.split('/')[1]].gaps || []);
  // Which points carry a gap line: the ones the course table has a row for.
  const withGaps = []; for (const s of M.SPOTS) s.options.forEach((o, i) => { if (o.gaps) withGaps.push(s.id + '/' + i); });
  assert.deepEqual(withGaps, ['cross/0', 'cross/1', 'cross/2', 'cross/3', 't-right/0', 't-left/0']);
  for (const id of withGaps) assert.ok(M.byId(id.split('/')[0]).options[+id.split('/')[1]].sources.includes('hpt'), id + ' cites the handbook');
  const left = row('从支路左转进入主路');
  // Each figure is read beside the side it belongs to, so a swap in the course table is seen.
  for (const part of ['<td>右侧来车</td><td class="num">6 秒</td><td class="num">100 m</td>', 'p.38–39']) assert.ok(left.includes(part), part);
  for (const id of ['cross/1', 't-left/0']) assert.deepEqual(gaps(id), ['从支路左转进主路：右侧来车至少 6 秒 ≈ 100 米（p.38–39）。']);
  const tee = row('T 字路口右转');
  for (const part of ['<td>右侧来车</td><td class="num">4 秒</td><td class="num">70 m</td>', '<td>左侧来车</td><td class="num">6 秒</td><td class="num">100 m</td>', '>p.40、p.42<']) assert.ok(tee.includes(part), part);
  assert.deepEqual(gaps('t-right/0'), ['右转上主路：右侧来车至少 4 秒 ≈ 70 米，左侧来车至少 6 秒 ≈ 100 米（p.40、p.42）。']);
  const cross = row('十字路口右转');
  for (const part of ['<td>右 / 左 / 前方</td><td class="num">4 / 6 / 4 秒</td><td class="num">70 / 100 / 70 m</td>', 'p.41–42']) assert.ok(cross.includes(part), part);
  assert.deepEqual(gaps('cross/2'), ['十字路口右转：右侧来车至少 4 秒 ≈ 70 米，左侧来车至少 6 秒 ≈ 100 米，对向来车至少 4 秒 ≈ 70 米（p.41–42）。']);
  const through = row('穿越路口（从静止起步）');
  for (const part of ['<td>右 / 左</td><td class="num">3 / 4 秒</td><td class="num">50 / 70 m</td>', 'p.46–47']) assert.ok(through.includes(part), part);
  const lights = row('红绿灯右转');
  assert.ok(lights.includes('<td>对向来车</td><td class="num">4 秒</td><td class="num">70 m</td>') && lights.includes('p.42'));
  assert.deepEqual(gaps('cross/3'), ['红绿灯右转：对向来车至少 4 秒 ≈ 70 米（p.42）。']);
  // The pages the notes cite are the ones the course text cites for the same statements.
  const html = fs.readFileSync(new URL('../../apps/personal/learner-driver/pages/index.html', import.meta.url), 'utf8');
  for (const part of ['不需要任何其他道路使用者减速或变道</b> <span class="cite">p.35–36</span>', '空隙不够就不走，等待 <span class="cite">p.36</span>',
    '都是 60 km/h 路段的最少值，手册强调这些不是死规定，需要在真实道路上建立自己的判断 <span class="cite">p.38、p.42、p.47</span>']) assert.ok(html.includes(part), part);
  assert.deepEqual(gaps('cross/0'), ['从静止起步穿过路口：右侧来车至少 3 秒 ≈ 50 米，左侧来车至少 4 秒 ≈ 70 米（p.46–47）。']);
  assert.equal(M.GAP_NOTE, '手册给 60 km/h 路段的最少值，不是死规定；空隙不够就等（HPT 手册 p.36、p.38、p.42、p.47）。');
  // The procedure drill's look tables carry the same figures.
  const lk = id => plain(P.look(P.byId(id)).rows.filter(r => r[2]).map(r => [r[0], r[2], r[3]]));
  assert.deepEqual(lk('turn-left'), [['右侧', '从支路进主路：至少 6 秒 ≈ 100 米', 'p.38–39']]);
  assert.deepEqual(lk('turn-right'), [['对向', '十字路口、红绿灯：至少 4 秒 ≈ 70 米', 'p.41–42'], ['右侧', 'T 字路口、十字路口：至少 4 秒 ≈ 70 米', 'p.40–42'], ['左侧', 'T 字路口、十字路口：至少 6 秒 ≈ 100 米', 'p.40–42']]);
  // Page numbers corrected against the handbook PDF on 2026-11-22 stay corrected in the course text.
  for (const part of ['<td>下雨、雾、结冰、夜间</td><td class="num">4 秒以上</td><td class="cite">p.30、p.82</td>', '安全空隙：别人不需要紧急避让的空隙</td><td class="cite">p.86</td>']) assert.ok(html.includes(part), part);
  for (const id of ['kerb-start', 'kerb-stop', 'lane-change', 'roundabout', 'roundabout-left', 'roundabout-right']) assert.deepEqual(lk(id), [], id + ': the course table has no row for it');
});

test('a sketch shows who comes from where with the option\'s own gaps, and nothing the option does not say', opts, () => {
  const all = []; for (const s of M.SPOTS) s.options.forEach((o, i) => all.push([s.id + '/' + i, o]));
  assert.deepEqual(all.filter(([, o]) => o.sketch).map(([id]) => id), ['cross/0', 'cross/1', 'cross/2', 'cross/3', 't-right/0', 't-left/0', 't-into/0', 'crossing/0']);
  const NAME = { E: '右侧来车', W: '左侧来车', N: '对向来车' };
  for (const [id, o] of all) {
    const k = o.sketch, svg = M.sketch(o);
    if (!k) { assert.equal(svg, '', id); continue; }
    assert.ok(/^[NEW]{1,3}$/.test(k.arms) && new Set(k.arms).size === k.arms.length && 'LRS'.includes(k.path), id);
    // You can only turn into, or be met from, a road that is there.
    if (k.path !== 'S') assert.ok(k.arms.includes(k.path === 'L' ? 'W' : 'E'), id); else assert.ok(k.arms.includes('N'), id);
    const text = o.giveWay.join('') + (o.gaps || []).join('');
    for (const [arm, name, gap, duty] of k.give) {
      assert.ok(k.arms.includes(arm), id + ': traffic from a road that is not drawn'); assert.equal(name, NAME[arm], id); assert.equal(typeof duty, 'boolean', id);
      if (gap) assert.ok((o.gaps || []).join('').includes(`${name}至少 ${gap}`), `${id}: ${name} ${gap} is not the option's gap line`);
      // A stream is marked as one to give way to only where the option's own give-way lines name that side
      // (or, leaving a road that ends, every vehicle on the continuing road); otherwise it is a gap to judge.
      const named = o.giveWay.join('').includes(name.slice(0, 2)) && !o.giveWay.join('').includes('对面没有来车') || o.giveWay.join('').includes('让连续道路上的所有车');
      assert.equal(duty, arm === 'N' ? o.giveWay.join('').includes('对向') : named, `${id}: ${name} give-way mark`);
      assert.ok(gap || duty, id + ': a stream with neither a gap nor a duty has no reason to be drawn');
    }
    // Every side the option's gap line gives a figure for is drawn, and no other.
    const sided = Object.values(NAME).filter(name => (o.gaps || []).join('').includes(name + '至少'));
    assert.deepEqual(plain(k.give.filter(g => g[2]).map(g => g[1]).sort()), sided.sort(), id);
    if (k.path === 'L') assert.equal(k.give.some(g => g[0] === 'N'), false, id + ': a left turn names no oncoming traffic');
    if (k.peds) assert.ok(k.peds === 'N' ? id === 'crossing/0' : k.peds === (k.path === 'L' ? 'W' : 'E'), id + ': pedestrians cross the road you turn into');
    assert.equal(!!k.peds, /行人/.test(text), id);
    // The drawing: one arrow per side, the crossing stripes, your own path, the signal only where there is one.
    assert.deepEqual([...svg.matchAll(/class="sk-flow" data-from="(\w)"/g)].map(m => m[1]), plain(k.give.map(g => g[0])), id);
    assert.equal(svg.split('class="sk-zebra"').length - 1, k.peds ? 5 : 0, id); if (k.peds) assert.ok(svg.includes(`data-peds="${k.peds}"`) && svg.includes('行人：要让'), id);
    assert.equal(svg.split(`class="sk-path" data-path="${k.path}"`).length - 1, 1, id);
    assert.equal(svg.includes('data-lights'), id === 'cross/3', id); assert.equal(!!k.lights, id === 'cross/3', id);
    assert.equal(svg.split('class="sk-road"').length - 1, k.arms.length + 2, id + ': one road per arm, yours, and the junction');
    for (const [arm, name, gap, duty] of k.give) {
      // The words sit beside their own arrow: right-side traffic lower right, left-side upper left, oncoming upper right.
      const at = { E: 'x="314" y="172" text-anchor="end"', W: 'x="6" y="76" text-anchor="start"', N: 'x="196" y="30" text-anchor="start"' }[arm];
      assert.ok(svg.includes(`<text ${at}>${name}${duty ? '：要让' : ''}</text>`), `${id}: ${name}`); if (gap) assert.ok(svg.includes(`>至少 ${gap}</text>`), id);
    }
    // Each road is drawn where it is: ahead, on your right, on your left.
    const ROAD = { N: 'x="134" y="0" width="52" height="125"', E: 'x="160" y="99" width="160" height="52"', W: 'x="0" y="99" width="160" height="52"' };
    for (const arm of 'NEW') assert.equal(svg.includes(`<rect class="sk-road" ${ROAD[arm]}/>`), k.arms.includes(arm), `${id}: road ${arm}`);
    if (k.peds) assert.ok(svg.includes({ E: 'data-peds="E" x="200" y="101"', W: 'data-peds="W" x="106" y="101"', N: 'data-peds="N" x="136" y="52"' }[k.peds]), id + ': stripes on the road pedestrians cross');
    assert.equal(svg.split('class="sk-gap"').length - 1, k.give.filter(g => g[2]).length, id);
  }
  // Said in words too, for a reader who cannot see the drawing.
  assert.ok(M.sketch(M.byId('cross').options[2]).includes('aria-label="示意图：你从下方来，右转。要让：对向来车（至少 4 秒 ≈ 70 米）、右侧来车（至少 4 秒 ≈ 70 米）、过马路的行人。要留够空隙：左侧来车（至少 6 秒 ≈ 100 米）。"'));
  assert.ok(M.sketch(M.byId('cross').options[3]).includes('aria-label="示意图：你从下方来，右转，有红绿灯。要让：对向来车（至少 4 秒 ≈ 70 米）、过马路的行人。"'));
  assert.ok(M.sketch(M.byId('t-into').options[0]).includes('要让：对向来车、过马路的行人。'));
  // Going straight on, the pages give no give-way rule: the two sides are gaps to judge, not marked as a duty.
  const straight = M.sketch(M.byId('cross').options[0]);
  assert.ok(straight.includes('aria-label="示意图：你从下方来，直行。要留够空隙：右侧来车（至少 3 秒 ≈ 50 米）、左侧来车（至少 4 秒 ≈ 70 米）。"') && !straight.includes('要让'));
  assert.ok(straight.includes('data-path="S" d="M147,196 L147,22"'));
  assert.ok(M.sketch(M.byId('crossing').options[0]).includes('aria-label="示意图：你从下方来，直行。要让：过马路的行人。"'));
  // Whatever a sketch shows goes through the escaper, in the drawing and in its spoken label.
  const odd = M.sketch({ sketch: { arms: 'E', path: 'R', give: [['E', 'a"b<c', 'd<e', true]] } });
  assert.ok(odd.includes('（至少 d&lt;e）') && odd.includes('a&quot;b&lt;c（至少') && odd.includes('>a&quot;b&lt;c：要让</text>') && odd.includes('>至少 d&lt;e</text>'));
  assert.equal(odd.includes('a"b<c'), false);
  // Traffic from the right is drawn in the near lane, from the left in the far lane, oncoming on the right half ahead (left-hand traffic).
  const d = M.sketch(M.byId('cross').options[2]);
  for (const part of ['data-from="E" d="M306,138 L226,138"', 'data-from="W" d="M14,112 L114,112"', 'data-from="N" d="M173,10 L173,84"', 'data-path="R" d="M147,196 L147,140 Q147,112 186,112 L296,112"']) assert.ok(d.includes(part), part);
  assert.ok(M.sketch(M.byId('t-left').options[0]).includes('data-path="L" d="M147,196 L147,160 Q147,138 120,138 L24,138"'));
});

// The wording of every give-way line, not-stated line and source list, as checked against the NSW pages on
// 2026-11-22 (intersections, roundabouts, indicating and turning, merging and changing lanes). This copy was
// The crossing and traffic-light entries were written from the NSW pedestrian crossings and traffic lights pages the same day.
// taken from the reviewed text, so it proves nothing about the pages themselves: it is here so that an edit to a
// rule in road-map.js cannot land without the same edit, and a second look, here.
const REVIEWED = {
 "cross/3": {
  "g": [
   "红灯必须停，尽量靠近停止线后面停。",
   "黄灯也要停；只有不能在停止线前安全停住时才能过，不急刹也不加速抢。",
   "绿灯、没有右转箭头：等对向来车过完或有空当再转。",
   "人在路口里时灯变黄或变红：一到安全就把右转做完。",
   "等待右转时方向盘保持回正（路考指南 p.17）。",
   "红色箭头不能转；绿色箭头可以转。",
   "给正在横过你要转入那条路的行人让路；他们的灯在闪红、人还没走完也一样。",
   "路口另一侧你的车道上没有空位时，不能进入路口。",
   "通过红绿灯前一定转头看：没有闯红灯的车，没有行人违反信号还在过，确认安全再走（路考指南 p.9）。",
   "停在车流里时和前车留一到两个车身；后面有车停下以后，可以往前挪到 1 米以内（路考指南 p.12）。"
  ],
  "u": [
   "绿灯时要不要先开进路口里等：官方页面只写了等对向过完或有空当再转，没有写在哪里等。这一点官方页面没写，按教练在实车上教的做。"
  ],
  "s": [
   "lights",
   "intersections",
   "turning",
   "hpt",
   "guide"
  ]
 },
 "crossing/0": {
  "g": [
   "必须给正在过横道的行人让路。",
   "接近时的车速要能在横道前减速停住；总是减速并准备让行。",
   "前面的车为让行人停下或正在停下时，不能超它。",
   "前方路堵着时不能开上横道。",
   "有儿童或老人在过，可能要多等一会。",
   "地上的锯齿线是提示前面有横道。",
   "插着红橙色旗子的儿童横道：停在白色条纹或停止线前，等所有行人离开横道才能走。",
   "让行人时不能停在横道上或压着停止线；不能超过或绕过停在横道前的车（路考指南 p.32，都是不及格的例子）。"
  ],
  "u": [
   "一眼看不清横道两头时要不要先停下：官方页面没写，只要求车速能在横道前停住。这一点官方页面没写，按教练在实车上教的做。",
   "这一处的操作顺序是照其他流程的习惯排的，官方页面没有给步骤。"
  ],
  "s": [
   "crossings",
   "guide"
  ]
 },
 "start/0": {
  "g": [
   "驶离路边前，转向灯至少亮 5 秒。"
  ],
  "u": [
   "驶离路边时该让谁：这次读的官方页面没有写。流程里的“空隙，让行”一步照做。这一点官方页面没写，按教练在实车上教的做。"
  ],
  "s": [
   "turning"
  ]
 },
 "cross/0": {
  "g": [
   "有 STOP 或让行标志、标线时：让所有在路口内、正在进入或驶近路口的车。",
   "停车标志：要完全停住，停在停止线前并尽量靠近；离线超过 1 米要再往前停到 1 米以内，车身任何部分不过线；一直停到可以安全走为止（路考指南 p.14）。",
   "路口另一侧你的车道上没有空位时，不能进入路口。"
  ],
  "u": [
   "没有标志、没有标线时直行该让谁：官方路口页面只写了转弯的情况。这一点官方页面没写，按教练在实车上教的做。",
   "直行的操作顺序是照其他流程的习惯排的，官方页面没有给步骤。"
  ],
  "s": [
   "intersections",
   "hpt",
   "guide"
  ]
 },
 "cross/1": {
  "g": [
   "右侧来车。",
   "正在横过你要转入那条路的行人。",
   "有 STOP 或让行标志、标线时：让所有在路口内、正在进入或驶近路口的车。",
   "停车标志：要完全停住，停在停止线前并尽量靠近；离线超过 1 米要再往前停到 1 米以内，车身任何部分不过线；一直停到可以安全走为止（路考指南 p.14）。"
  ],
  "u": [],
  "s": [
   "intersections",
   "turning",
   "hpt",
   "guide"
  ]
 },
 "cross/2": {
  "g": [
   "对向直行的车和对向左转的车。",
   "右侧来车。",
   "正在横过你要转入那条路的行人。",
   "有 STOP 或让行标志、标线时：让所有在路口内、正在进入或驶近路口的车。",
   "停车标志：要完全停住，停在停止线前并尽量靠近；离线超过 1 米要再往前停到 1 米以内，车身任何部分不过线；一直停到可以安全走为止（路考指南 p.14）。",
   "等待时车身和前轮朝前，不挡对向车。"
  ],
  "u": [],
  "s": [
   "intersections",
   "turning",
   "hpt",
   "guide"
  ]
 },
 "round/0": {
  "g": [
   "所有已在环岛内的车，从哪个方向进来的都算。"
  ],
  "u": [],
  "s": [
   "roundabouts"
  ]
 },
 "round/1": {
  "g": [
   "所有已在环岛内的车，从哪个方向进来的都算。"
  ],
  "u": [],
  "s": [
   "roundabouts"
  ]
 },
 "round/2": {
  "g": [
   "所有已在环岛内的车，从哪个方向进来的都算。"
  ],
  "u": [],
  "s": [
   "roundabouts"
  ]
 },
 "t-right/0": {
  "g": [
   "T 字路口从尽头路出来：让连续道路上的所有车，除非标志另有规定。",
   "正在横过你要转入那条路的行人。",
   "这里是尽头路，对面没有来车：流程里“对向”那一句和对向来车的变化在这里不适用。"
  ],
  "u": [],
  "s": [
   "intersections",
   "turning",
   "hpt"
  ]
 },
 "t-left/0": {
  "g": [
   "T 字路口从尽头路出来：让连续道路上的所有车，除非标志另有规定。",
   "正在横过你要转入那条路的行人。"
  ],
  "u": [],
  "s": [
   "intersections",
   "turning",
   "hpt"
  ]
 },
 "to-service/0": {
  "g": [
   "借用变道的规则：移入另一条车道前，让那条车道里的车。",
   "变道前必须打灯；看镜和盲点，留意摩托车和自行车。"
  ],
  "u": [
   "官方页面没有提到辅路：进辅路时谁让谁、要不要让行人，都没有写，上面两条只是相近的变道规则。这一点官方页面没写，按教练在实车上教的做。",
   "这一处的操作顺序是照变道流程排的，官方页面没有给步骤。"
  ],
  "s": [
   "lanes"
  ]
 },
 "stop/0": {
  "g": [
   "左后方的自行车和行人：横向移动前看左镜、左盲点。"
  ],
  "u": [],
  "s": [
   "parking",
   "guide"
  ]
 },
 "stop/1": {
  "g": [
   "驶离路边前，转向灯至少亮 5 秒。"
  ],
  "u": [
   "驶离路边时该让谁：这次读的官方页面没有写。流程里的“空隙，让行”一步照做。这一点官方页面没写，按教练在实车上教的做。"
  ],
  "s": [
   "turning"
  ]
 },
 "to-main/0": {
  "g": [
   "你的车道到头、要越过虚线并入时：让那条车道里已有的车；减速找合适的空隙。",
   "两条车道并成一条、中间没有车道线时（拉链式）：让在你前面的车。"
  ],
  "u": [
   "官方页面没有提到辅路：从辅路进主路时，以上两条哪一条适用要看现场的标线。这一点官方页面没写，按教练在实车上教的做。",
   "并入时要不要先把车速提到和主路车流一样：官方页面没写。这一点官方页面没写，按教练在实车上教的做。",
   "这一处的操作顺序是照变道流程排的，官方页面没有给步骤。"
  ],
  "s": [
   "lanes"
  ]
 },
 "lane/0": {
  "g": [
   "你要移入的那条车道里的车。",
   "变道前必须打灯；看镜和盲点，留意摩托车和自行车。"
  ],
  "u": [
   "变道前转向灯要亮多久：官方页面没写时间（“至少 5 秒”只针对驶离路边）。这一点官方页面没写，按教练在实车上教的做。"
  ],
  "s": [
   "lanes"
  ]
 },
 "t-into/0": {
  "g": [
   "连续道路上对向直行的车，和在这个路口左转的车。",
   "正在横过你要转入那条路的行人。",
   "等待时车身和前轮朝前，不挡对向车。"
  ],
  "u": [],
  "s": [
   "intersections",
   "turning"
  ]
 },
 "park/0": {
  "g": [
   "后方和两侧的行人、自行车、车辆：有人或车接近就停。"
  ],
  "u": [],
  "s": [
   "parking",
   "guide"
  ]
 },
 "three/0": {
  "g": [
   "两个方向的来车和行人：每一步前都左右观察。"
  ],
  "u": [],
  "s": [
   "guide"
  ]
 }
};
test('every give-way line, not-stated line and source list is the reviewed wording', opts, () => {
  const now = {};
  for (const s of M.SPOTS) s.options.forEach((o, i) => { now[s.id + '/' + i] = { g: o.giveWay, u: o.unknown || [], s: o.sources }; });
  assert.deepEqual(plain(now), REVIEWED);
});
test('every point sits on the road its title names, on the side a car keeping left would be', opts, () => {
  const at = id => M.byId(id).at, inBox = (p, x0, y0, x1, y1) => p[0] >= x0 && p[0] <= x1 && p[1] >= y0 && p[1] <= y1;
  const CROSS = [190, 20, 250, 620], MAIN = [0, 250, 1040, 330], SERVICE = [596, 195, 950, 250], SIDE = [490, 20, 550, 252];
  assert.ok(inBox(at('start'), ...CROSS) && at('start')[0] < 220, 'kerb start: heading north, in the west half');
  assert.ok(inBox(at('cross'), ...CROSS) && inBox(at('cross'), ...MAIN));
  assert.ok(Math.hypot(at('round')[0] - 220, at('round')[1] - 110) < 54, 'on the roundabout');
  assert.ok(inBox(at('t-right'), ...SIDE) && at('t-right')[1] > 80 && at('t-right')[1] < 140, 'where the street ends at the side street');
  assert.ok(inBox(at('t-left'), ...SIDE) && at('t-left')[1] >= 236, 'where the side street ends at the main road');
  for (const id of ['to-service', 'stop', 'to-main']) assert.ok(inBox(at(id), ...SERVICE), id);
  assert.ok(at('to-service')[0] < at('stop')[0] && at('stop')[0] < at('to-main')[0], 'in, stop, out, in the direction of travel');
  assert.ok(inBox(at('lane'), ...MAIN) && at('lane')[1] < 290, 'eastbound half');
  assert.ok(inBox(at('t-into'), ...MAIN) && at('t-into')[1] > 290 && at('t-into')[0] > 490 && at('t-into')[0] < 550, 'westbound half, opposite the side street: a right turn into it');
  assert.ok(inBox(at('park'), ...CROSS) && inBox(at('three'), ...CROSS));
});
test('the route keeps left all the way, goes round the roundabout clockwise, and ends in the right-hand lane', opts, () => {
  const pts = [...M.ROUTE.matchAll(/(-?\d+),(-?\d+)/g)].map(m => [+m[1], +m[2]]);
  // Points along the drive, a few to each straight piece between the route's own points.
  const along = []; for (let k = 0; k < pts.length - 1; k++) for (let t = 0; t <= 1; t += 0.25) along.push([pts[k][0] + t * (pts[k + 1][0] - pts[k][0]), pts[k][1] + t * (pts[k + 1][1] - pts[k][1])]);
  const where = (f) => along.filter(f);
  const north = where(p => p[1] > 175 && p[0] < 300), east = where(p => p[1] > 80 && p[1] < 140 && p[0] > 285 && p[0] < 485);
  const south = where(p => p[0] > 490 && p[0] < 550 && p[1] > 145 && p[1] < 230), main = where(p => p[1] >= 250 && p[0] > 560);
  for (const [name, set, ok] of [['northbound on the cross street', north, p => p[0] > 190 && p[0] < 220], ['eastbound on the upper street', east, p => p[1] < 110],
    ['southbound on the side street', south, p => p[0] > 520 && p[0] < 550], ['eastbound on the main road', main, p => p[1] < 290]]) {
    assert.ok(set.length >= 3, name + ': the drive has no points there'); assert.ok(set.every(ok), name + ' ' + JSON.stringify(set.find(p => !ok(p))));
  }
  // Round the island clockwise as drawn (y grows downward): each step turns the same way about the centre, and stays off the island.
  const ring = pts.filter(p => Math.hypot(p[0] - 220, p[1] - 110) < 60);
  assert.ok(ring.length >= 5);
  for (let k = 0; k < ring.length - 1; k++) {
    const a = [ring[k][0] - 220, ring[k][1] - 110], b = [ring[k + 1][0] - 220, ring[k + 1][1] - 110];
    assert.ok(a[0] * b[1] - a[1] * b[0] > 0, 'anticlockwise step at ' + JSON.stringify(ring[k]));
    assert.ok(Math.hypot(...a) > 20, 'over the island');
  }
  // In and out of the service road, which is above (to the left of) the eastbound lanes; then one lane to the right.
  const service = where(p => p[1] < 235 && p[0] > 630 && p[0] < 890);
  assert.ok(service.length >= 3 && service.every(p => p[1] > 195 && p[1] < 230));
  const end = pts.slice(-3);
  assert.ok(end[0][1] === 260 && end[1][1] === 280 && end[2][1] === 280 && end[2][0] > end[1][0], 'kerb lane to the right-hand lane, still heading east');
});
