import assert from 'node:assert/strict';
import test from 'node:test';
import { chineseFindings, mergeFindings, requestChinese, withChinese } from '../../apps/public/standard/portal/pages/portal-ime-chinese.mjs';
import { replaceChecked } from '../../apps/public/standard/portal/pages/portal-ime-review.mjs';

const TEXT = '结果：接地电阻的侧量结果正常。';
const SLIP = { start: 8, end: 9, original: '侧', replacement: '测' };

test('a Chinese finding takes the shape the review panel shows and applies', () => {
    const [item] = chineseFindings(TEXT, [SLIP]);
    assert.equal(item.kind, 'Chinese');
    assert.match(item.reason, /同音/);
    assert.match(item.reason, /侧 → 测/);
    assert.equal(replaceChecked(TEXT, item), '结果：接地电阻的测量结果正常。');
});

test('an answer that does not fit the text is dropped whole', () => {
    assert.deepEqual(chineseFindings(TEXT, null), []);
    assert.deepEqual(chineseFindings(TEXT, { start: 8 }), []);
    for (const bad of [
        { ...SLIP, start: 9, end: 10 },         // points at another character
        { ...SLIP, end: 99 },                   // past the end
        { ...SLIP, start: 9, end: 9 },          // empty
        { ...SLIP, start: '8' },                // not a number
        { ...SLIP, replacement: '' },           // nothing to put there
        { ...SLIP, replacement: '侧' },          // no change
        { ...SLIP, replacement: '\u0000' },     // not a character to write
    ]) {
        assert.deepEqual(chineseFindings(TEXT, [bad]), [], JSON.stringify(bad));
    }
    assert.deepEqual(chineseFindings(TEXT, [SLIP, SLIP]), [], 'the same span twice');
    const early = { start: 3, end: 4, original: '接', replacement: '街' };
    assert.equal(chineseFindings(TEXT, [early, SLIP]).length, 2);
    assert.deepEqual(chineseFindings(TEXT, [SLIP, early]), [], 'out of order');
    assert.deepEqual(chineseFindings(TEXT, [early, { ...SLIP, end: 99 }]), [], 'one bad finding drops the answer');
});

test('no suggestion inside code or a project term, as for English', () => {
    const code = '说明：`侧量结果` 原样保留。';
    const at = code.indexOf('侧');
    const slip = { start: at, end: at + 1, original: '侧', replacement: '测' };
    assert.deepEqual(chineseFindings(code, [slip]), []);
    assert.deepEqual(chineseFindings(TEXT, [SLIP], ['侧量']), []);
    assert.equal(chineseFindings(TEXT, [SLIP], ['电阻值']).length, 1);
});

test('Chinese findings join Harper\'s in reading order and never overlap one', () => {
    const english = [{ start: 2, end: 5, original: 'teh', replacement: 'the', kind: 'Spelling' },
        { start: 20, end: 23, original: 'abc', replacement: 'abd', kind: 'Spelling' }];
    const chinese = [{ start: 10, end: 11, kind: 'Chinese' }, { start: 4, end: 5, kind: 'Chinese' },
        { start: 5, end: 6, kind: 'Chinese' }];
    const merged = mergeFindings(english, chinese);
    assert.deepEqual(Array.from(merged, item => [item.start, item.kind]),
        [[2, 'Spelling'], [5, 'Chinese'], [10, 'Chinese'], [20, 'Spelling']], 'touching is not overlapping');
    assert.deepEqual(Array.from(mergeFindings([], chinese), item => item.start), [4, 5, 10]);
});

test('the shell is asked only for text it would accept, and a failure is no findings', async () => {
    let asked = 0;
    const bridge = { check_chinese: async text => { asked++; return text.includes('侧量') ? [SLIP] : []; } };
    assert.equal((await requestChinese(bridge, TEXT)).length, 1);
    assert.deepEqual(await requestChinese(bridge, 'We checked teh cable.'), []);
    assert.equal(asked, 1, 'text with no Chinese is not sent');
    // The shell drops these unanswered, so sending them would only wait.
    for (const refused of ['第一行\u000b第二行', '第一行\u2028第二行', '字'.repeat(4001)]) {
        assert.deepEqual(await requestChinese(bridge, refused), []);
    }
    assert.equal(asked, 1, 'text the shell refuses is not sent');
    assert.deepEqual(await requestChinese({ check_chinese: async () => [] }, '\u3400\u3401\u3402\u3403'), []);
    assert.deepEqual(await requestChinese(undefined, TEXT), []);
    assert.deepEqual(await requestChinese({}, TEXT), []);
    assert.deepEqual(await requestChinese({ check_chinese: async () => { throw new Error('no IME'); } }, TEXT), []);
});

test('rare characters are Chinese too', async () => {
    let asked = 0;
    await requestChinese({ check_chinese: async () => { asked++; return []; } }, '\u3400\u3401\u3402\u3403');
    assert.equal(asked, 1, 'Extension A text is sent');
});

test('the same text is checked once, with each call\'s terms applied to the answer', async () => {
    let asked = 0;
    const bridge = { check_chinese: async () => { asked++; return [SLIP]; } };
    assert.equal((await requestChinese(bridge, TEXT)).length, 1);
    assert.deepEqual(await requestChinese(bridge, TEXT, { terms: ['侧量'] }), []);
    assert.equal(asked, 1);
    await requestChinese(bridge, TEXT + '另一句。');
    assert.equal(asked, 2, 'a new text is asked about');
});

test('a slow answer is given up on, so English suggestions are not held back', async () => {
    const slow = { check_chinese: () => new Promise(resolve => setTimeout(() => resolve([SLIP]), 200)) };
    const began = Date.now();
    assert.deepEqual(await requestChinese(slow, TEXT, { waitMs: 20 }), []);
    assert.ok(Date.now() - began < 150, 'did not wait for the late answer');
    assert.equal((await requestChinese(slow, TEXT, { waitMs: 1000 })).length, 1, 'an answer in time is kept');
});

test('an answer that arrives after the text changed is not shown', async () => {
    const english = [{ start: 0, end: 2, kind: 'Spelling' }];
    const chinese = Promise.resolve([{ start: 8, end: 9, kind: 'Chinese' }]);
    assert.equal((await withChinese(english, chinese, () => true)).length, 2);
    assert.equal(await withChinese(english, chinese, () => false), undefined);
    let current = true;
    const late = new Promise(resolve => setTimeout(() => resolve([]), 30));
    const pending = withChinese(english, late, () => current);
    current = false;
    assert.equal(await pending, undefined, 'judged when the answer lands, not when asked');
});
