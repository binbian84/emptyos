// Road-test notes (apps/personal/learner-driver/pages/field-notes.js): the Guide's list of common errors, and
// what other learners wrote about the Silverwater test centre, each with the post it came from.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { REPO_ROOT } from './shim.mjs';
const base = path.join(REPO_ROOT, 'apps/personal/learner-driver/pages');
const opts = { skip: !fs.existsSync(path.join(base, 'field-notes.js')) && 'personal app absent' };
const ctx = vm.createContext({});
if (!opts.skip) for (const name of ['procedures.js', 'field-notes.js']) vm.runInContext(fs.readFileSync(path.join(base, name), 'utf8'), ctx, { filename: name });
const P = ctx.DRVPROC, N = ctx.DRVNOTES;
const plain = x => JSON.parse(JSON.stringify(x));
const esc = t => String(t).replace(/&/g, '&amp;').replace(/</g, '&lt;');

test('the common-error list is the Guide\'s: every line carries a page, and none comes from a post', opts, () => {
  assert.ok(N && P, 'both scripts loaded');
  assert.deepEqual(plain(N.PITFALLS.map(r => r[0])), ['超速', '开得太慢', '黄灯', '停车标志', '盲点', '看镜', '打灯', '压线', '转弯后的车道', '犹豫', '考官帮忙', '路缘', '跟车', '方向盘']);
  for (const r of N.PITFALLS) {
    assert.ok(r.length === 3 || (r.length === 4 && r[3].length === 2), r[0]); assert.ok(r[1].length >= 8, r[0]);
    assert.ok(/^p\.\d+(–\d+)?(、p\.\d+(–\d+)?)*$/.test(r[2]), `${r[0]}: ${r[2]} is not a page reference`);
    assert.equal(/帖|网友|小红书|教练/.test(r[1]), false, r[0] + ': the list speaks for the Guide only');
  }
  // The wording, as checked against the Guide's text (05/2026) on 2026-11-22 and 23. A copy: an edit to a line must be made here too.
  assert.deepEqual(plain(N.PITFALLS), [["超速", "任何时候超过限速都不及格，包括学校区域的 40 和经过闪灯公交车时的 40。", "p.33"], ["开得太慢", "路况不需要却明显低于限速，算不合理地妨碍其他车辆，不及格。", "p.34"], ["黄灯", "能安全停住就必须停；能停却不停不及格。只有急刹可能引起碰撞时才过。", "p.31"], ["停车标志", "必须完全停住；停在线前、离线 1 米以内，车身不过线。停得离线超过 1 米或过了线，是不及格的例子。", "p.14、p.31"], ["盲点", "变道、驶离或靠向路缘、并线或分道、倒车、左转、右转、汇入车流、在多车道环岛里离开内侧车道之前，都要转头看盲点。多次漏看不及格。", "p.10、p.35"], ["看镜", "一定要看镜子，知道后面的情况，尤其是减速或改变方向之前；接近绿灯时也要看镜、准备停。考官全程看你的观察，观察差不及格。", "p.8、p.24", ["每 8 到 10 秒看一次镜子，车内和两侧都看；开车时一直这样重复。", "危险感知手册 p.58、p.59、p.62"]], ["打灯", "该打灯时多次不打不及格；驶离路缘或车位前至少 5 秒。", "p.34"], ["压线", "没有必要却越过实线中线、车道线或边线，或开到道路另一侧，不及格。", "p.14、p.31"], ["转弯后的车道", "有多条转弯车道时，转出来必须进允许的车道；进错不及格。", "p.16、p.32"], ["犹豫", "明明安全却不走、放过安全空隙、不必要地停下或让行，可能不及格。", "p.23、p.33"], ["考官帮忙", "需要考官口头提醒或动手（包括踩副刹），不及格。", "p.33"], ["路缘", "骑上路缘任何时候都不及格；碰到路缘立面不算不及格。", "p.22、p.32"], ["跟车", "前方至少留 3 秒，条件差时加大；保持不了安全车距不及格。", "p.11、p.35"], ["方向盘", "要求双手握在方向盘外圈（操作其他控制时除外），用交叉手或推拉手法。", "p.29"]]);
  // Only the last line states a requirement with no fail wording; every other names a fail (or, for 犹豫, a possible one).
  assert.deepEqual(plain(N.PITFALLS.filter(r => !r[1].includes('不及格')).map(r => r[0])), ['方向盘']);
  // A habit from another document sits only on the mirror row, names its source, and is said not to be a test criterion.
  assert.deepEqual(plain(N.PITFALLS.filter(r => r[3]).map(r => r[0])), ['看镜']);
  assert.ok(N.pitfallsHtml(esc).includes('<span class="fn-ref fn-habit">习惯：每 8 到 10 秒看一次镜子，车内和两侧都看；开车时一直这样重复。（危险感知手册 p.58、p.59、p.62，是驾驶习惯，不是路考评分标准）</span></td></tr>'));
  assert.equal(N.pitfallsHtml(esc).split('fn-habit').length - 1, 1);
  assert.ok(N.pitfallsHtml(() => 'X').includes('习惯：X（X，是驾驶习惯，不是路考评分标准）'), 'the habit goes through the escaper too');
  // The habit's pages, as checked against the handbook's text: the heading on p.58, the routine repeated on p.59, inside and outside mirrors on p.62.
  assert.equal(N.PITFALLS.find(r => r[0] === '看镜')[3][1], '危险感知手册 p.58、p.59、p.62');
  for (const r of N.PITFALLS) if (r[3]) assert.ok(/^危险感知手册 p\.\d+/.test(r[3][1]), r[0] + ': a habit names the handbook and its page');
  const html = N.pitfallsHtml(esc);
  assert.equal(html.split('<tr>').length - 1, 14);
  assert.ok(html.includes('<th scope="row">超速</th><td>任何时候超过限速都不及格，包括学校区域的 40 和经过闪灯公交车时的 40。<span class="lk-cite">p.33</span></td>'));
});
test('what other learners wrote about Silverwater is kept apart from the rules, each line with who wrote it and the post', opts, () => {
  assert.equal(N.SILVERWATER.length, 10); assert.deepEqual(plain(N.READ), { posts: 69, on: '2026-11-22' });
  // The wording, as checked against the per-post notes on 2026-11-23: each line says what a post says, not a rule.
  assert.deepEqual(plain(N.SILVERWATER), [["教练帖子说：考场出口算建筑出口，路权最低，出来要让所有车，包括对面小路右转出来的车。", "教练", ["silver water路考考场，出门口要小心陷阱"]], ["有人写：考线上有一个路口的停车标志被树枝挡住，没开过的人容易反应不过来。", "学员", ["记录我的悉尼路考"]], ["有人写：限速从 40 到 80 都有；80 的路段要变道，慢了被记，快了错过路口。", "学员", ["悉尼路考首战失败心得: 绿灯右转藏大坑", "悉尼路考不推荐任何人选择silverwater"]], ["有人写：红绿灯多，容易遇到黄灯；自己有一次因为闯黄灯没过，还提到黄灯刹车过了线。", "学员", ["悉尼路考不推荐任何人选择silverwater"]], ["有人写：自己有一次因为信号灯坏了、没看灯下面的停车标志而没过。", "学员", ["悉尼路考不推荐任何人选择silverwater"]], ["有人写：没有箭头的绿灯右转，在路口里等到灯变红后还迟疑了一下，被考官催，认为因此没过。", "学员", ["悉尼路考首战失败心得: 绿灯右转藏大坑"]], ["有人写：路边停的车多，从小路转出来时视线被挡住，自己因此没让直行的车而没过。", "学员", ["悉尼路考不推荐任何人选择silverwater"]], ["有人写：转弯和停车前速度太快，被扣了很多速度分（不是超速）。", "学员", ["悉尼路考silver water狠狠挂了 求分析"]], ["有人写：考官说停车时离前车太近，尽管每次都能看到前车轮胎。", "学员", ["悉尼路考silver water狠狠挂了 求分析"]], ["有人考到的项目是三点掉头加靠边停车；另一篇写靠边停车必考，侧方倒车停车和三点掉头里再抽一个。", "学员", ["silverwater 第三次路考终于过了", "悉尼路考笔记 - 1"]]]);
  for (const r of N.SILVERWATER) assert.ok(/^(有人|教练帖子说)/.test(r[0]), r[0] + ': worded as a report');
  for (const r of N.SILVERWATER) {
    assert.equal(r.length, 3, r[0]); assert.ok(['学员', '教练', '驾校'].includes(r[1]), r[0]);
    assert.ok(Array.isArray(r[2]) && r[2].length >= 1 && r[2].every(t => typeof t === 'string' && t.length >= 6), r[0] + ': no post named');
    // A post is not an official source: no line borrows a page number or the Guide's name.
    assert.equal(/p\.\d|路考指南|Guide|NSW 官方/.test(r[0]), false, r[0]);
  }
  const html = N.silverwaterHtml(esc);
  assert.equal(html.split('<li>').length - 1, 10); assert.equal(html.split('class="fn-ref"').length - 1, 10);
  assert.ok(html.includes('<li>教练帖子说：考场出口算建筑出口，路权最低，出来要让所有车，包括对面小路右转出来的车。<span class="fn-ref">教练帖子：《silver water路考考场，出门口要小心陷阱》</span></li>'));
  assert.ok(html.includes('学员帖子：《悉尼路考首战失败心得: 绿灯右转藏大坑》《悉尼路考不推荐任何人选择silverwater》'), 'every post behind a line is named');
  // Whatever is shown goes through the page's escaper.
  const odd = ctx.DRVNOTES.silverwaterHtml(() => 'X');
  assert.ok(odd.includes('<li>X<span class="fn-ref">X帖子：《X》</span></li>') && N.pitfallsHtml(() => 'X').includes('<th scope="row">X</th><td>X<span class="lk-cite">X</span></td>'));
});
test('in a turn the blind spot is checked before steering, and a kerb stop does not switch the engine off', opts, () => {
  const detail = (proc, id) => P.byId(proc).steps.find(st => st.id === id).detail;
  assert.equal(detail('turn-left', 'headL'), '开始转向之前查左侧盲点，留意自行车、摩托车和行人。');
  assert.equal(detail('turn-right', 'headR'), '开始转向之前查右侧盲点，留意从右侧超越的车辆。');
  // The blind-spot step sits before the move in both turns: the order the text describes.
  for (const [proc, head] of [['turn-left', 'headL'], ['turn-right', 'headR']]) { const ids = P.byId(proc).steps.map(st => st.id); assert.ok(ids.indexOf(head) < ids.indexOf('move'), proc); }
  assert.ok(detail('kerb-stop', 'secure').endsWith('不用熄火。'));
  const notes = P.byId('kerb-stop').notes.join('');
  // The engine line is the learner's own practice, said as that, and it does not claim the Guide for it.
  assert.ok(notes.includes('靠边停车停稳后不用熄火，考试最后回到考场停好才熄（自己的做法，2026-11-23；《路考指南》没有写要不要熄火。有学员帖子写考官一般要求关引擎，拿不准可以开考前问考官）。'));
});
