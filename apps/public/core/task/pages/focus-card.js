/* Tasks Focus cards — why a task is in the top three, as a word.
 *
 * The cards used to lead with the bare urgency score ("20"), which says
 * nothing to someone who has not read compute_urgency, and showed an overdue
 * task as "Due 2026-11-19". Per .claude/rules/list-card-density.md a summary
 * card names its status in words; this picks that word. Pure, so
 * tests/js/task_focus_card.test.mjs can pin it without a browser.
 *
 * Loaded by pages/index.html before task.js, which calls
 * TaskFocusCard.reason(task, today) when it draws a card.
 */
var TaskFocusCard = {
    // Whole days from today to due, both 'YYYY-MM-DD'; null when either is not a date.
    daysUntil: function(today, due) {
        var a = Date.parse(String(today || '').slice(0, 10) + 'T00:00:00Z');
        var b = Date.parse(String(due || '').slice(0, 10) + 'T00:00:00Z');
        if (isNaN(a) || isNaN(b)) return null;
        return Math.round((b - a) / 86400000);
    },

    // {label, cls}: cls is one of the page's own due-chip classes, picked by
    // how soon the task is due (red overdue, amber today, neutral otherwise);
    // the label carries the meaning without the colour. Overdue days come from
    // the server, as on the list rows, so the two never disagree.
    reason: function(task, today) {
        var t = task || {};
        var overdue = Number(t.overdue_days) || 0;
        if (overdue > 0) return { label: overdue + 'd overdue', cls: 'due-stale' };
        var days = t.due ? TaskFocusCard.daysUntil(today, t.due) : null;
        if (days === 0) return { label: 'Due today', cls: 'due-aging' };
        if (days === 1) return { label: 'Due tomorrow', cls: 'due-future' };
        if (days !== null && days > 1 && days <= 7) return { label: 'Due in ' + days + 'd', cls: 'due-future' };
        if (days !== null) return { label: 'Due ' + String(t.due).slice(0, 10), cls: 'due-future' };
        if (t.actionability === 'next') return { label: 'Next action', cls: 'due-future' };
        // Undated and not #next: it ranked on priority markers or keywords.
        return { label: 'By urgency', cls: 'due-future' };
    },
};
