import { Dialect, LocalLinter } from './vendor/harper/dist/index.js';
import { slimBinary } from './vendor/harper/dist/slimBinary.js';
import { englishRuns, overlapsProtected, protectedRanges } from './portal-ime-review.mjs';

const dialect = { au: Dialect.Australian, gb: Dialect.British, us: Dialect.American };
const linter = new LocalLinter({ binary: slimBinary, dialect: dialect.au });

async function check({ text, region, terms }) {
    await linter.setDialect(dialect[region] ?? dialect.au);
    const protectedSpans = protectedRanges(text, terms);
    const findings = [];
    for (const run of englishRuns(text)) {
        const lints = await linter.lint(run.text, { language: 'plaintext' });
        for (const lint of lints) {
            const span = lint.span();
            const original = lint.get_problem_text();
            // harper.js 2.4 converts its Rust spans to JS UTF-16 offsets.
            const { start, end } = span;
            const suggestions = lint.suggestions();
            if (suggestions.length && run.text.slice(start, end) === original &&
                !overlapsProtected(run.start + start, run.start + end, protectedSpans)) {
                const changed = await linter.applySuggestion(run.text, lint, suggestions[0]);
                const suffix = run.text.slice(end);
                if (changed.startsWith(run.text.slice(0, start)) && changed.endsWith(suffix)) {
                    const replacement = changed.slice(start, changed.length - suffix.length);
                    if (replacement !== original) {
                        findings.push({ start: run.start + start, end: run.start + end,
                            original, replacement, reason: lint.message(), kind: lint.lint_kind() });
                    }
                }
            }
            span.free();
            suggestions.forEach(suggestion => suggestion.free());
            lint.free();
        }
    }
    return findings;
}

// Dialect is mutable, so serialize requests in the worker.
let pending = Promise.resolve();
self.onmessage = ({ data }) => {
    pending = pending.then(async () => {
        try {
            self.postMessage({ id: data.id, findings: await check(data) });
        } catch {
            self.postMessage({ id: data.id, error: true });
        }
    });
};
