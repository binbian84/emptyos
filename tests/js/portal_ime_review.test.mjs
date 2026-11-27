import assert from 'node:assert/strict';
import test from 'node:test';
import { englishRuns, maskProtected, overlapsProtected, protectedRanges, replaceChecked, restoreProtected } from '../../apps/public/standard/portal/pages/portal-ime-review.mjs';

test('the editable English range keeps Chinese, the emoji and protected identifiers', () => {
    const text = '检核：🙂 We checked teh XLPE cable at 33 kV.';
    const [{ start, text: run }] = englishRuns(text);
    assert.equal(run, '🙂 We checked teh XLPE cable at 33 kV.');
    const idx = start + run.indexOf('teh');
    const ranges = protectedRanges(text);
    assert(!overlapsProtected(idx, idx + 3, ranges));
    assert(overlapsProtected(text.indexOf('XLPE'), text.indexOf('XLPE') + 4, ranges));
    assert(overlapsProtected(text.indexOf('kV'), text.indexOf('kV') + 2, ranges));
    const change = { start: idx, end: idx + 3, original: 'teh', replacement: 'the' };
    assert.equal(replaceChecked(text, change), '检核：🙂 We checked the XLPE cable at 33 kV.');
    assert.equal(replaceChecked('new ' + text, change), null);
});

test('project vocabulary is matched literally, including punctuation', () => {
    const text = 'Inspect Busbar+A, then inspect busbarA.';
    assert.deepEqual(protectedRanges(text, ['busbar+a']), [[8, 16]]);
    assert.deepEqual(maskProtected('需要检查busbar的载流量。', ['busbar']).tokens, ['busbar']);
});

test('unrelated words after numbers or containing a short term remain eligible', () => {
    const text = 'We checked 33 teh faclity cables.';
    const ranges = protectedRanges(text, ['AC']);
    for (const word of ['teh', 'faclity']) {
        const start = text.indexOf(word);
        assert(!overlapsProtected(start, start + word.length, ranges));
    }
});

test('fenced code is skipped by proofreading and restored byte for byte after a rewrite', () => {
    const code = ['````python', 'teh_value = "检查 33 kV"', '```', 'dont_lint = 7', '`````'].join('\r\n');
    const text = '🙂 We checked teh input.\r\n' + code + '\r\nWe checked teh output.';
    const runs = englishRuns(text);
    assert.equal(runs.length, 2);
    assert.equal(runs[0].text, '🙂 We checked teh input.\r\n');
    assert.equal(runs[1].start + runs[1].text.indexOf('We checked'), text.lastIndexOf('We checked'));
    assert.deepEqual(maskProtected(text).tokens, [code]);
    assert.equal(restoreProtected('Notes\r\n[[EOS_TERM_0]]\r\nDone.', [code]), 'Notes\r\n' + code + '\r\nDone.');
});

test('unfinished tilde fences and inline code with embedded backticks are protected', () => {
    const inline = '``keep `teh` flag``';
    const code = '  ~~~js\nconst tehValue = 3;\n```\nconst otherValue = 4;';
    const text = 'Use ' + inline + ' here.\n' + code;
    assert.deepEqual(maskProtected(text).tokens, [inline, code]);
    assert.deepEqual(englishRuns(text).map(run => run.text), ['Use ' + inline + ' here.\n']);
});

test('an inline URL cannot claim the adjacent unprotected prose', () => {
    const code = '`https://docs.example`';
    const text = code + 'teh link.';
    assert.deepEqual(maskProtected(text).tokens, [code]);
    assert(!overlapsProtected(code.length, code.length + 3, protectedRanges(text)));
});

test('rewrite preserves compound units, signed values and hyphenated equipment tags', () => {
    const text = 'Inspect cable-42A and Q-02 at −1.5e-3 Ω·m, 1,250.5 A/mm² and 33 kV/mm, then check teh result.';
    assert.deepEqual(maskProtected(text).tokens, ['cable-42A', 'Q-02', '−1.5e-3 Ω·m', '1,250.5 A/mm²', '33 kV/mm']);
    const error = text.indexOf('teh');
    assert(!overlapsProtected(error, error + 3, protectedRanges(text)));
});

test('measurements keep the grouping, compound unit and range next to Chinese prose', () => {
    const text = '记录 1 250,5 A/mm²和 0.01 m/s²，扭矩为 50 N·m。33–35 kV的频率需核对。13 200 V，容差 ±5%。';
    assert.deepEqual(maskProtected(text).tokens, ['1 250,5 A/mm²', '0.01 m/s²', '50 N·m', '33–35 kV', '13 200 V', '±5%']);
});

test('rewrite restores exact terms, identifiers and units and rejects lost or introduced values', () => {
    const raw = '请检查 IEC60287 的 busbar at 33 kV.';
    const masked = maskProtected(raw, ['busbar']);
    assert.deepEqual(masked.tokens, ['IEC60287', 'busbar', '33 kV']);
    const reply = 'Under [[EOS_TERM_0]], check the [[EOS_TERM_1]] at [[EOS_TERM_2]].';
    assert.equal(restoreProtected(reply, masked.tokens), 'Under IEC60287, check the busbar at 33 kV.');
    assert.equal(restoreProtected(reply.replace('[[EOS_TERM_2]]', '40 kV'), masked.tokens), null);
    assert.equal(restoreProtected(reply + ' Plus 5 kW.', masked.tokens), null);
    assert.equal(restoreProtected(reply + ' [[EOS_TERM_1]]', masked.tokens), null);
    assert.equal(restoreProtected(reply.replace('TERM_0', 'TERM_2').replace('TERM_2]].', 'TERM_0]].'), masked.tokens), null);
    assert.equal(restoreProtected(reply + ' Plus ５ kW.', masked.tokens), null);
});
