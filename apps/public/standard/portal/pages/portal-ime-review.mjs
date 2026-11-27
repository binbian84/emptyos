const spacing = String.raw`[ \t\u00a0\u2009\u202f]`;
const unit = String.raw`(?:[kMGTmunμµ]?(?:Wh?|V(?:Ar?)?|Ah?|Hz|Ω|J|F|H|Pa|N|var)|[kcmμµ]?m|ms|s|min|h|kg|mg|g|°[CF]|[%‰])(?:[²³]|\^[23])?`;
const units = String.raw`(?:${spacing}*${unit}(?:[/·⋅]${unit})*(?![\p{Script=Latin}\p{M}\p{N}_]))`;
const number = String.raw`[+\-−±]?\p{N}+(?:[ \u00a0\u2009\u202f]\p{Nd}{3}(?!\p{Nd}))*(?:[.,．，]\p{N}+)*(?:[eE][+\-−]?\p{N}+)?`;
const rangeSeparator = String.raw`(?:${spacing}*[-–±]${spacing}*|${spacing}+to${spacing}+)`;
const quantity = String.raw`${number}(?:${units}?${rangeSeparator}${number})?${units}?`;
const inlineCode = /(?<!\x60)(\x60+)(?!\x60)[^\r\n]*?(?<!\x60)\1(?!\x60)/g;
const protectedText = new RegExp([
    String.raw`https?:\/\/[^\s<>]+`,
    String.raw`\b[A-Za-z]+(?:[-_][A-Za-z]+)*[-_]?[0-9]+[A-Za-z0-9_-]*\b`,
    String.raw`\b[A-Z]{2,}[A-Z0-9_-]*\b`,
    quantity,
].join('|'), 'gu');

function fencedCodeRanges(text) {
    const ranges = [];
    let open;
    // CommonMark top-level fences can close with a longer run of the same
    // delimiter. An unfinished block stays literal through the end.
    // https://spec.commonmark.org/0.31.2/#fenced-code-blocks
    for (const match of text.matchAll(/^ {0,3}(\x60{3,}|~{3,})([^\r\n]*)/gm)) {
        const [line, fence, tail] = match;
        if (open) {
            if (fence[0] === open.fence[0] && fence.length >= open.fence.length && /^[ \t]*$/.test(tail)) {
                ranges.push([open.start, match.index + line.length]);
                open = undefined;
            }
        } else if (fence[0] === '~' || !tail.includes('\x60')) {
            open = { start: match.index, fence };
        }
    }
    if (open) ranges.push([open.start, text.length]);
    return ranges;
}

function rangesMatching(text, pattern, excluded) {
    const ranges = [];
    let start = 0;
    for (const [from, to] of [...excluded, [text.length, text.length]]) {
        for (const match of text.slice(start, from).matchAll(pattern)) {
            ranges.push([start + match.index, start + match.index + match[0].length]);
        }
        start = to;
    }
    return ranges;
}

export function englishRuns(text) {
    const runs = [];
    const gaps = fencedCodeRanges(text);
    for (const match of text.matchAll(/[\p{Script=Han}\u3000-\u303f\uff00-\uffef]+/gu)) {
        gaps.push([match.index, match.index + match[0].length]);
    }
    gaps.sort(([a], [b]) => a - b);
    gaps.push([text.length, text.length]);
    let start = 0;
    for (const [from, to] of gaps) {
        const part = text.slice(start, from);
        if (/[A-Za-z]/.test(part)) runs.push({ start, text: part });
        start = Math.max(start, to);
    }
    return runs;
}

export function protectedRanges(text, terms = []) {
    const fences = fencedCodeRanges(text);
    const code = [...fences, ...rangesMatching(text, inlineCode, fences)].sort(([a], [b]) => a - b);
    const ranges = [...code, ...rangesMatching(text, protectedText, code)];
    for (const term of terms) {
        if (!term.trim()) continue;
        const escaped = term.replace(/[.*+?^${'}()|[\]\\]/g, '\\$&');
        const word = '[\\p{Script=Latin}\\p{M}\\p{N}_]';
        for (const match of text.matchAll(new RegExp('(?<!' + word + ')' + escaped + '(?!' + word + ')', 'giu'))) {
            ranges.push([match.index, match.index + match[0].length]);
        }
    }
    return ranges;
}

export function overlapsProtected(start, end, ranges) {
    return ranges.some(([from, to]) => start < to && end > from);
}

export function replaceChecked(text, review) {
    if (text.slice(review.start, review.end) !== review.original) return null;
    return text.slice(0, review.start) + review.replacement + text.slice(review.end);
}

export function maskProtected(text, terms) {
    if (text.includes('[[EOS_TERM_')) return null;
    const ranges = [];
    for (const range of protectedRanges(text, terms).sort(([a], [b]) => a - b)) {
        const last = ranges.at(-1);
        if (last && range[0] < last[1]) last[1] = Math.max(last[1], range[1]);
        else ranges.push(range);
    }
    const tokens = ranges.map(([start, end]) => text.slice(start, end));
    const parts = [];
    let end = 0;
    ranges.forEach(([start, nextEnd], index) => {
        parts.push(text.slice(end, start), '[[EOS_TERM_' + index + ']]');
        end = nextEnd;
    });
    parts.push(text.slice(end));
    return { text: parts.join(''), tokens };
}

export function restoreProtected(text, tokens) {
    const seen = new Set();
    let valid = true;
    const restored = text.replace(/\[\[EOS_TERM_(\d+)\]\]/g, (_, raw) => {
        const index = Number(raw);
        if (String(index) !== raw || index >= tokens.length || index !== seen.size) valid = false;
        seen.add(index);
        return tokens[index] ?? '';
    });
    const gaps = text.replace(/\[\[EOS_TERM_\d+\]\]/g, '');
    if (!valid || seen.size !== tokens.length || gaps.includes('[[EOS_TERM_') || /\p{N}/u.test(gaps)) return null;
    return restored;
}
