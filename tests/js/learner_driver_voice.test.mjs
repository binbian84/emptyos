import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { REPO_ROOT } from './shim.mjs';
const file = path.join(REPO_ROOT, 'apps/personal/learner-driver/pages/drive-voice.js');
const opts = { skip: !fs.existsSync(file) && 'personal app absent' };
const ctx = vm.createContext({});
if (!opts.skip) vm.runInContext(fs.readFileSync(file, 'utf8'), ctx);
const parse = text => { const p = ctx.DRVVOICE.parse(text); return p && { ...p }; };

test('voice module exports the shipped parser without needing a DOM', opts, () => {
  assert.equal(typeof ctx.DRVVOICE.parse, 'function'); assert.equal(typeof ctx.DRVVOICE.create, 'function');
});
test('braking commands always release throttle and use fixed pedal depth', opts, () => {
  assert.deepEqual(parse('保持刹车'), { brk: 0.35, thr: 0 });
  assert.deepEqual(parse('踩刹车'), { brk: 0.5, thr: 0 });
  assert.deepEqual(parse('轻踩刹车'), { brk: 0.2, thr: 0 });
  assert.deepEqual(parse('全力刹车'), { brk: 1, thr: 0 });
  assert.deepEqual(parse('停车'), { brk: 1, thr: 0 });
});
test('accelerator commands release brake; releasing one pedal preserves the other', opts, () => {
  assert.deepEqual(parse('轻踩油门'), { thr: 0.2, brk: 0 });
  assert.deepEqual(parse('踩油门'), { thr: 0.35, brk: 0 });
  assert.deepEqual(parse('松开油门'), { thr: 0 });
  assert.deepEqual(parse('松开刹车'), { brk: 0 });
  assert.deepEqual(parse('松开踏板'), { thr: 0, brk: 0 });
});
test('percent commands handle spoken Chinese and digits with bounded exclusive pedals', opts, () => {
  assert.deepEqual(parse('刹车50%'), { brk: .5, thr: 0 });
  assert.deepEqual(parse('油门 20％'), { thr: .2, brk: 0 });
  for (const [word, value] of [['零', 0], ['五', 0.05], ['十', 0.1], ['十五', 0.15], ['五十', 0.5], ['九十九', 0.99], ['一百', 1], ['35', 0.35], ['100', 1]]) {
    assert.deepEqual(parse('刹车百分之' + word), { brk: value, ...(value > 0 ? { thr: 0 } : {}) });
    assert.deepEqual(parse('油门百分之' + word), { thr: value, ...(value > 0 ? { brk: 0 } : {}) });
  }
});
test('negation, commentary, combined commands and out-of-range values cannot partly execute', opts, () => {
  for (const text of ['', '不要踩油门', '还不能松开刹车', '前方行人，我准备踩刹车', '松开刹车，轻踩油门', '踩油门还是刹车', '刹车百分之101', '油门百分之二百', '油门百分之负十', '油门百分之十十']) assert.equal(parse(text), null, text);
});
test('punctuation and surrounding whitespace are accepted without erasing meaningful words', opts, () => {
  assert.deepEqual(parse('  保持刹车。  '), { brk: 0.35, thr: 0 });
  assert.equal(parse('不要，踩油门'), null);
  const p = parse('踩油门'); p.thr = 1;
  assert.equal(parse('踩油门').thr, 0.35, 'callers cannot mutate the command dictionary');
});
