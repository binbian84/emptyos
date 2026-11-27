/* Reader — the reading shelf's page logic (plan reading-shelf T6).
 *
 * Pure helpers that turn GET /reader/api/shelf rows into what the home page
 * shows: a "Continue reading" strip across every kind, then one section per
 * kind, filtered by the search box. Kept in a sibling file, loaded before the
 * page's own script, so tests/js can run it without a browser. Everything is
 * under one global, READER_SHELF, so nothing collides with the page's names
 * (.claude/rules/multi-module-apps.md § frontend counterpart).
 */
var READER_SHELF = (function () {
  var CONTINUE_MAX = 6;

  // One section per kind, in this order. `more` links to the app that holds
  // the full collection; `note` explains a kind the web cannot open yet.
  var SECTIONS = [
    { kind: 'book', title: 'Books' },
    { kind: 'original', title: 'Originals',
      note: 'EPUB and TXT books shared from your phone. On the web each opens as text; the first time takes a moment.' },
    { kind: 'pdf', title: 'PDFs you have opened', more: { href: '/pdf-reader/', label: 'All PDFs' } },
    { kind: 'paper', title: 'Papers', more: { href: '/library/', label: 'Library' } },
  ];

  var KIND_WORD = { book: 'Book', pdf: 'PDF', paper: 'Paper' };

  // Title or detail, so a paper is found by its author or year too.
  function matches(row, query) {
    var q = String(query || '').trim().toLowerCase();
    if (!q) return true;
    return (String(row.title || '') + '\n' + String(row.detail || '')).toLowerCase().indexOf(q) >= 0;
  }

  // Rows arrive newest-opened first (the server sorts), so "Continue
  // reading" is the first few that have been opened.
  function group(rows, query) {
    var shown = (rows || []).filter(function (r) { return matches(r, query); });
    return {
      total: shown.length,
      continueRows: shown.filter(function (r) { return !!r.last_opened; }).slice(0, CONTINUE_MAX),
      sections: SECTIONS.map(function (s) {
        return { kind: s.kind, title: s.title, note: s.note || '', more: s.more || null,
                 rows: shown.filter(function (r) { return r.kind === s.kind; }) };
      }),
    };
  }

  function percent(progress) {
    if (typeof progress !== 'number' || !isFinite(progress)) return null;
    return Math.max(0, Math.min(100, Math.round(progress * 100)));
  }

  // The word on the card says what it is (an original says EPUB or TXT), so
  // the kind never rests on colour or position alone.
  // An original's detail starts with its format ("EPUB · ¶ 3 of 40 · 60% on
  // the phone"): the format is its kind word, the rest is meta.
  function kindWord(row) {
    if (row.kind === 'original') return String(row.detail || '').split(' · ')[0] || 'Original';
    return KIND_WORD[row.kind] || row.kind;
  }

  function metaDetail(row) {
    if (row.kind !== 'original') return row.detail || '';
    return String(row.detail || '').split(' · ').slice(1).join(' · ');
  }

  function card(row, now) {
    var esc = EOS_UI.esc;
    var pct = percent(row.progress);
    var meta = [];
    var detail = metaDetail(row);
    if (detail) meta.push(esc(detail));
    var opened = row.last_opened ? Date.parse(row.last_opened) : NaN;
    if (isFinite(opened)) meta.push('opened ' + esc(EOS_UI._fmtAgo(now - opened)));
    var body = pct === null ? '' :
      // The text says it; the bar only shows it, so a screen reader hears it once.
      '<div class="shelf-progress"><span class="shelf-pct">' + pct + '% read</span>' +
      '<div class="eos-bar" aria-hidden="true"><div class="eos-bar-fill" style="width:' + pct + '%"></div></div></div>';
    var opts = {
      title: row.title,
      badges: [{ label: kindWord(row), variant: 'neutral' }],
      body: body,
      meta: meta.join(' · '),
    };
    if (row.href) opts.onClick = 'location.href=' + JSON.stringify(row.href);
    return EOS_UI.entityCard(opts);
  }

  return { CONTINUE_MAX: CONTINUE_MAX, SECTIONS: SECTIONS, group: group, card: card, percent: percent };
})();
