// Examiner instructions (apps/personal/learner-driver/pages/instructions.js): the sentences, where each is from,
// and how a round and its four meanings are drawn.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { REPO_ROOT } from './shim.mjs';
const base = path.join(REPO_ROOT, 'apps/personal/learner-driver/pages');
const opts = { skip: !fs.existsSync(path.join(base, 'instructions.js')) && 'personal app absent' };
const ctx = vm.createContext({});
if (!opts.skip) vm.runInContext(fs.readFileSync(path.join(base, 'instructions.js'), 'utf8'), ctx, { filename: 'instructions.js' });
const T = ctx.DRVINSTR;
const plain = x => JSON.parse(JSON.stringify(x));

test('every sentence is well formed, names its post, and means one thing no other sentence means', opts, () => {
  assert.ok(T, 'script loaded');
  assert.equal(T.ITEMS.length, 44);
  assert.equal(new Set(T.ITEMS.map(x => x.id)).size, 44); assert.equal(new Set(T.ITEMS.map(x => x.en)).size, 44);
  assert.equal(new Set(T.ITEMS.map(x => x.zh)).size, 44, 'two sentences with one meaning would make a right answer look wrong');
  // Each pair of close meanings names real sentences.
  for (const pair of T.CLOSE) for (const id of pair) assert.ok(T.byId(id), id);
  // Where the AI summary words a sentence differently, the first post's wording is used and marked as its own.
  assert.deepEqual(plain([...new Set(T.ITEMS.map(x => x.src))].sort()), ['P1', 'P2']);
  assert.deepEqual(plain(T.ITEMS.filter(x => x.src === 'P2').map(x => x.id)), ['round-second', 'check-indicator', 'check-hazard', 'check-brake', 'check-wipers', 'check-demister', 'check-high', 'check-horn']);
  for (const x of T.ITEMS) {
    assert.ok(T.GROUPS[x.group], x.id); assert.ok(['P1', 'P2'].includes(x.src), x.id);
    assert.ok(/^[A-Z][A-Za-z ,'-]+\.$/.test(x.en), x.id + ': plain English, one sentence'); assert.ok(x.zh.length >= 4, x.id);
  }
  assert.deepEqual(plain(Object.keys(T.GROUPS)), ['straight', 'turn', 'lane', 'change', 'round', 'around', 'kerb', 'check']);
  // A sentence found only in the post that calls itself an AI summary says so after the answer.
  for (const x of T.ITEMS.filter(x => x.src === 'P2')) assert.ok(x.note.includes('只在 AI 汇总的那篇帖子里出现'), x.id);
  assert.equal(T.POSTS.P2.includes('AI 汇总'), true);
  // The posts' slips are corrected, and said to be; the item no NSW post supports is left out.
  assert.equal(T.byId('median-uturn').en, 'At the median strip, do a U-turn.'); assert.ok(T.byId('median-uturn').note.includes('medium strip'));
  assert.equal(T.byId('right-left-lane').zh, '下一个红绿灯右转，用两条右转车道里左边那条');
  assert.ok(T.byId('check-wipers').note.includes('原帖写成 Washes and Wipes'));
  assert.equal(T.byId('pull-over').zh, '安全的时候，靠边停车', 'the post says the kerb, not which side');
  assert.equal(T.byId('follow').note + T.byId('follow-right').note, '', 'no explanation the posts do not give');
  assert.equal(T.ITEMS.some(x => /angle park/i.test(x.en)), false);
  assert.equal(T.ASK, 'Sorry, could you please repeat that?');
  // Spot checks of the meaning, as the posts explain them.
  const zh = id => T.byId(id).zh;
  assert.equal(zh('next-right'), '下一个路口右转'); assert.equal(zh('end-left'), '这条路走到尽头，左转');
  assert.equal(zh('left-into-right'), '左转，转进去以后直接进右边的车道'); assert.equal(zh('make-safe'), '靠边停好，拉手刹、挂 P 挡');
  assert.equal(zh('straight-left'), '下一个红绿灯，从最左边可以直行的车道直行');
});
test('four meanings per sentence: its own, its left/right twin first, then its own group', opts, () => {
  const twins = T.ITEMS.filter(x => T.twin(x)).map(x => [x.id, T.twin(x).id]);
  assert.deepEqual(plain(twins), [['next-right', 'next-left'], ['next-left', 'next-right'], ['end-left', 'end-right'], ['end-right', 'end-left'],
    ['move-left', 'change-right'], ['change-right', 'move-left'], ['round-left', 'round-right'], ['round-right', 'round-left']]);
  for (const seed of [1, 2, 3, 99, 12345]) for (const item of T.ITEMS) {
    const o = T.options(item, T.rng(seed));
    assert.equal(o.length, 4, item.id); assert.equal(new Set(o.map(x => x.zh)).size, 4, item.id);
    assert.equal(o.filter(x => x === item).length, 1, item.id + ': the right meaning is there once');
    if (T.twin(item)) assert.ok(o.includes(T.twin(item)), item.id + ': its twin is among the wrong ones');
    // No two meanings so close that either could be called right.
    for (const [a, b] of T.CLOSE) assert.ok(!(o.some(x => x.id === a) && o.some(x => x.id === b)), `${item.id}: ${a} and ${b} offered together`);
    const near = T.ITEMS.filter(x => x.group === item.group && x !== item && !T.CLOSE.some(([a, b]) => [a, b].includes(x.id) && [a, b].includes(item.id))).length;
    assert.ok(o.filter(x => x.group === item.group).length >= Math.min(2, near + 1), item.id + ': wrong answers come from its own group first');
  }
  // The right answer does not always sit in the same place.
  const at = new Set([1, 2, 3, 4, 5, 6, 7, 8].map(seed => T.options(T.byId('next-right'), T.rng(seed)).indexOf(T.byId('next-right'))));
  assert.ok(at.size >= 3, [...at].join());
});
test('a round: ten sentences, all of them, or only the ones missed; the same seed gives the same round', opts, () => {
  const ten = T.round(T.rng(5), 10);
  assert.equal(ten.length, 10); assert.equal(new Set(ten).size, 10);
  assert.deepEqual(plain(ten.map(x => x.id)), plain(T.round(T.rng(5), 10).map(x => x.id)));
  assert.notDeepEqual(plain(ten.map(x => x.id)), plain(T.round(T.rng(6), 10).map(x => x.id)));
  assert.equal(T.round(T.rng(5), 0).length, 44);
  assert.deepEqual(plain(T.round(T.rng(5), 0, ['court', 'horn-nope', 'next-left']).map(x => x.id).sort()), ['court', 'next-left']);
  assert.equal(T.round(T.rng(5), 0, []).length, 0, 'an empty missed list is an empty round, not every sentence');
  assert.equal(T.round(T.rng(5), 0, undefined).length, 44);
});
