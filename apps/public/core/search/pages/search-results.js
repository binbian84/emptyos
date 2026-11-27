/* Search page — the pure half of its result list.
 *
 * Lifted out of pages/index.html so it can be tested without a browser
 * (tests/js/search_results.test.mjs loads this very file). No DOM, no fetch:
 * every function here is inputs -> a value. The page loads it with a plain
 * <script src> before its own script, and it defines ONE global, SearchResults.
 *
 * The page asks two lanes the same question and gets the same row shape from
 * both ({path, name, folder, size, mtime, is_dir, view, vault_path, openable,
 * match, snippet}):
 *   - the NAME lane  — GET /search/api/files   (file names, every file root)
 *   - the TEXT lane  — GET /search/api/search?rows=1   (what notes say)
 * A third, separate list answers from saved videos' captions:
 *   - the CAPTION lane — GET /video-digest/api/transcript-search (what was said)
 */
var SearchResults = (function () {
  'use strict';

  /* The filter value that means "no filter" (EOS_UI.filterBar's own key). */
  var ANY = 'all';

  /* One identity per file, however the two lanes spell its path. Slashes are
     unified everywhere; case is folded only for a Windows path (a drive letter
     or a share), because elsewhere `Notes/A.md` and `notes/a.md` are two files. */
  function key(path) {
    var p = String(path || '').replace(/\\/g, '/');
    return /^([a-z]:|\/\/)/i.test(p) ? p.toLowerCase() : p;
  }

  function set(v) { return v && v !== ANY ? v : ''; }

  /* The query string both lanes take: q + the filters that are actually set. */
  function params(f) {
    var parts = [['q', f.q || '']];
    ['where', 'kind', 'when', 'sort'].forEach(function (k) {
      if (set(f[k])) parts.push([k, f[k]]);
    });
    if (f.limit) parts.push(['limit', f.limit]);
    return parts.map(function (p) {
      return encodeURIComponent(p[0]) + '=' + encodeURIComponent(p[1]);
    }).join('&');
  }

  /* Whether there is anything to search for at all. */
  function isActive(f) {
    return !!((f.q || '').trim() || set(f.where) || set(f.kind) || set(f.when));
  }

  /* Which lanes can answer. Note text needs words to look for, exists only in
     the vault, and only in notes; file names need the file index. */
  function lanes(f, filesActive) {
    var q = (f.q || '').trim();
    var where = set(f.where), kind = set(f.kind);
    return {
      names: !!filesActive && isActive(f),
      /* kind may name several kinds ("notes,pdf"): notes among them is enough,
         which is the server's rule too (files.py text_lane_root). */
      text: !!q && where !== 'outside' && (kind === '' || kind.split(',').indexOf('notes') >= 0),
    };
  }

  function byNewest(a, b) {
    var am = a.mtime == null, bm = b.mtime == null;
    if (am !== bm) return am ? 1 : -1;          /* an unknown date goes last */
    return am ? 0 : b.mtime - a.mtime;
  }
  function byLargest(a, b) {
    var as = a.size == null, bs = b.size == null;
    if (as !== bs) return as ? 1 : -1;
    return as ? 0 : b.size - a.size;
  }
  function byName(a, b) {
    var x = String(a.name || '').toLowerCase(), y = String(b.name || '').toLowerCase();
    return x < y ? -1 : x > y ? 1 : 0;
  }

  /* One list from the two lanes. A file both lanes found is ONE row: it keeps
     its name-lane place, takes the text lane's snippet, and says match "both".
     sort '' (best match) = name matches in the server's order, then the notes
     that matched only by their text, in the text lane's ranking. */
  function merge(nameRows, textRows, sort) {
    var out = [], seen = {};
    (nameRows || []).forEach(function (r) {
      var k = key(r.path);
      if (seen[k]) return;
      seen[k] = Object.assign({}, r);
      out.push(seen[k]);
    });
    (textRows || []).forEach(function (r) {
      var k = key(r.path), have = seen[k];
      if (have) {
        if (have.match === 'name') have.match = 'both';
        if (!have.snippet) have.snippet = r.snippet || '';
        return;
      }
      seen[k] = Object.assign({}, r);
      out.push(seen[k]);
    });
    var order = sort === 'modified' ? byNewest : sort === 'size' ? byLargest
      : sort === 'name' ? byName : null;
    /* Array.prototype.sort is stable, so ties keep the order built above. */
    return order ? out.slice().sort(order) : out;
  }

  /* Where a row lives, as the card shows it: the vault-relative folder for a
     vault file, the full folder for anything else. */
  function place(r) {
    if (r.vault_path) {
      var i = r.vault_path.lastIndexOf('/');
      return i > 0 ? r.vault_path.slice(0, i) : 'Vault';
    }
    return r.folder || '';
  }

  /* The card's facts line. State is always a word: a folder says "Folder", a
     row that could not be read says so. fmt = {date(seconds), bytes(n)}. */
  function metaParts(r, fmt) {
    var out = [];
    if (r.is_dir === true) out.push('Folder');
    if (r.is_dir == null) out.push('Not readable — moved, deleted or no access');
    if (r.mtime != null) out.push('Modified ' + fmt.date(r.mtime));
    if (r.size != null) out.push(fmt.bytes(r.size));
    return out;
  }

  /* `text` with each word of `query` wrapped in <mark>. The words are found in
     the RAW text and every piece is escaped on its way out, so a file's own
     markup can never come back as markup, and a word can never match inside
     an entity (`amp` in `&amp;`) or inside a tag this function wrote. */
  function highlight(text, query, esc) {
    text = String(text || '');
    var words = String(query || '').split(/\s+/).filter(Boolean)
      .sort(function (a, b) { return b.length - a.length; })       /* longest first */
      .map(function (w) { return w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'); });
    if (!text || !words.length) return esc(text);
    var re = new RegExp(words.join('|'), 'gi'), out = '', last = 0, m;
    while ((m = re.exec(text)) !== null) {
      if (!m[0]) { re.lastIndex++; continue; }
      out += esc(text.slice(last, m.index)) + '<mark>' + esc(m[0]) + '</mark>';
      last = m.index + m[0].length;
    }
    return out + esc(text.slice(last));
  }

  /* The caption lane: what was said in saved videos (Video Digest's timed
     captions). It needs words to look for. Its digests are found by tag,
     wherever they are filed, and carry no file type or date the filters
     could test, so any Where, Type or When filter rules it out. */
  function captionLane(f, installed) {
    return !!installed && !!(f.q || '').trim() && !set(f.where) && !set(f.kind) && !set(f.when);
  }

  /* A caption's start as Listen shows it: m:ss plus the exact fraction. */
  function clock(seconds) {
    var fraction = /^\d+(\.\d+)$/.exec(String(seconds));
    var t = Math.max(0, Math.floor(Number(seconds) || 0));
    var s = t % 60;
    return Math.floor(t / 60) + ':' + (s < 10 ? '0' : '') + s + (fraction ? fraction[1] : '');
  }

  /* Video Digest's answer as cards: each opens its caption row. A hit whose
     link is not a same-site path (or carries a control character a browser
     would drop, turning "/\t/host" into "//host") is left out, not linked. */
  function captionRows(data, limit) {
    var rows = [];
    ((data && data.results) || []).forEach(function (hit) {
      var href = hit && hit.source_url, line = hit && hit.line;
      if (typeof href !== 'string' || !/^\/[^\/\\]/.test(href) || /[\x00-\x20\x7f]/.test(href)) return;
      if (!line || typeof line.text !== 'string') return;
      if (rows.length < limit) {
        /* One line, as Video Digest's own hit list shows the sentence. */
        rows.push({ href: href, title: String(hit.title || ''), clock: clock(line.start),
          text: line.text.replace(/\s+/g, ' ').trim() });
      }
    });
    return { rows: rows, total: Number((data && data.total) || 0) };
  }

  /* The caption section's markup for a lane state ({q, rows, total}); '' while
     pending, empty or failed (a failure is reported in the page's lane notes).
     Each card is a link to its caption row; esc and escAttr are the page's. */
  function captionSection(state, esc, escAttr) {
    if (!state || !state.rows || !state.rows.length) return '';
    var n = state.total;
    var more = n > state.rows.length
      ? '<a class="eos-btn eos-btn-sm" href="/video-digest/?transcript=' + encodeURIComponent(state.q)
        + '">All ' + n + ' in Video Digest</a>'
      : '';
    return '<div class="section-header caption-hits-header"><span class="section-title">Said in your videos</span>'
      + '<span class="section-note">' + n + ' match' + (n === 1 ? '' : 'es') + ' in saved captions</span></div>'
      + '<div class="results-list">' + state.rows.map(function (r) {
        return '<a class="result-card caption-hit" href="' + escAttr(r.href) + '">'
          + '<span class="result-icon" aria-hidden="true">🎬</span>'
          + '<div class="file-hit-info"><span class="result-name">' + esc(r.title) + '</span>'
          + '<span class="result-path">' + esc(r.clock) + '</span>'
          + '<span class="result-snippet">' + highlight(r.text, state.q, esc) + '</span></div></a>';
      }).join('') + '</div>' + more;
  }

  /* The status line under the search box. */
  function status(count, pending, limitHit) {
    var s = count + (limitHit ? '+' : '') + ' result' + (count === 1 ? '' : 's');
    if (pending.names) s += ' · looking up file names…';
    if (pending.text) s += ' · searching note text…';
    return s;
  }

  return {
    ANY: ANY, key: key, params: params, isActive: isActive, lanes: lanes, merge: merge,
    place: place, metaParts: metaParts, highlight: highlight, status: status,
    captionLane: captionLane, clock: clock, captionRows: captionRows, captionSection: captionSection,
  };
})();
