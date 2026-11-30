// Chinese slip suggestions for Quick's proofreading, beside Harper's English.
// The IME engine finds them (a same-pinyin character that makes the sentence
// clearly more likely, 侧量 → 测量); the desktop shell relays the draft to it.
// Suggestions only: nothing here changes the draft.
import { overlapsProtected, protectedRanges } from './portal-ime-review.mjs';

const KIND = 'Chinese';
const HAN = /\p{Script=Han}/u;
// What the shell's guard (shell_core.ime_check_text) refuses. The shell drops
// a refused call without answering, so it is not sent at all.
const MAX_CHECK = 4000;
const REFUSED = /[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u2028\u2029\ufffc]/;
// The shell gives the broker 4 s and the broker the engine 3 s; a draft of
// 4,000 characters of prose takes the engine 0.5-1.2 s (review_broker.rs).
// Live review waits less: its revision has a 4 s lease in all.
const WAIT_MS = 3500;

/** The engine's findings in the shape Harper's take, less any in code or a
 *  project term, as Harper's are. An answer that does not fit the text, or
 *  is not in order, is dropped whole. */
export function chineseFindings(text, raw, terms = []) {
    if (!Array.isArray(raw)) return [];
    const out = [];
    let after = 0;
    for (const item of raw) {
        const { start, end, original, replacement } = item ?? {};
        if (!Number.isSafeInteger(start) || !Number.isSafeInteger(end) || start < after || end > text.length || start >= end
            || typeof original !== 'string' || typeof replacement !== 'string'
            || text.slice(start, end) !== original || !HAN.test(replacement) || replacement === original) {
            return [];
        }
        after = end;
        out.push({ start, end, original, replacement, kind: KIND, reason: `可能是同音错字：${original} → ${replacement}` });
    }
    const spans = protectedRanges(text, terms);
    return out.filter(item => !overlapsProtected(item.start, item.end, spans));
}

/** Harper's findings and the Chinese ones in reading order. A Chinese one
 *  overlapping an English one is left out: they never should, and the English
 *  check was there first. */
export function mergeFindings(english, chinese) {
    const overlaps = item => english.some(other => item.start < other.end && other.start < item.end);
    return [...english, ...chinese.filter(item => !overlaps(item))]
        .sort((a, b) => a.start - b.start || a.end - b.end);
}

let last = {};

/** The Chinese findings for `text` from the desktop shell, or none when it is
 *  not there (a browser tab), the IME is not installed, the shell would refuse
 *  the text, anything fails, or no answer comes within `waitMs`: English
 *  suggestions never wait longer. The last answer is reused for the same text,
 *  which a change of dialect or project re-checks. */
export async function requestChinese(bridge, text, { terms = [], waitMs = WAIT_MS } = {}) {
    if (typeof bridge?.check_chinese !== 'function' || !HAN.test(text) || text.length > MAX_CHECK
        || REFUSED.test(text)) return [];
    if (last.bridge === bridge && last.text === text) return chineseFindings(text, last.raw, terms);
    let timer;
    const late = new Promise(resolve => { timer = setTimeout(() => resolve(null), waitMs); });
    try {
        const raw = await Promise.race([bridge.check_chinese(text), late]);
        if (Array.isArray(raw)) last = { bridge, text, raw };
        return chineseFindings(text, raw, terms);
    } catch {
        return [];
    } finally {
        clearTimeout(timer);
    }
}

/** Harper's findings with the Chinese ones for the same text, or undefined
 *  when `current()` says the text changed while the Chinese answer was on
 *  its way: an answer for an older draft is never shown on a newer one. */
export async function withChinese(english, pending, current) {
    const chinese = await pending;
    return current() ? mergeFindings(english, chinese) : undefined;
}
