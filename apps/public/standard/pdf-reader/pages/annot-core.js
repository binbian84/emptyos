/* PDF Reader — annotation geometry and text helpers (pure; no DOM).
 *
 * Loaded by the reader page before pdf-reader.js, and by
 * tests/js/pdf_reader_annot.test.mjs under `node --test`. One global,
 * PDFR_GEOM. Every box is [x, y, w, h] as fractions of the page, the shape
 * the companion note stores, so a highlight lands on the same words at any
 * zoom.
 */
(function (root) {
  "use strict";

  var COLORS = ["y", "g", "b", "p", "r", "o"];
  var COLOR_NAME = { y: "Yellow", g: "Green", b: "Blue", p: "Purple", r: "Red", o: "Orange" };
  // Two boxes are one line when they share at least half the shorter one's
  // height; a selection's rects repeat (span box + text box) and overlap.
  var LINE_OVERLAP = 0.5;
  // ...and sit within this many line-heights of each other side by side, so a
  // selection that crosses a column gutter stays two boxes, not one wide one.
  var LINE_GAP = 1.5;
  var MIN_PX = 1;          // a rect thinner than a pixel is a caret, not text
  var DIGITS = 1e4;        // 4 decimals: 0.08 px on an 800 px page, keeps the bullet short

  function round(v) { return Math.round(v * DIGITS) / DIGITS; }

  /** Viewport client rects + the page's client box → one box per line, as
   *  page fractions. Rects outside the page are clipped away. */
  function lineRects(rects, box) {
    if (!box || !(box.width > 0) || !(box.height > 0)) return [];
    var parts = [];
    for (var i = 0; i < (rects || []).length; i++) {
      var r = rects[i];
      var l = Math.max(r.left, box.left), t = Math.max(r.top, box.top);
      var rr = Math.min(r.right, box.left + box.width), b = Math.min(r.bottom, box.top + box.height);
      if (rr - l >= MIN_PX && b - t >= MIN_PX) parts.push({ l: l, t: t, r: rr, b: b });
    }
    parts.sort(function (a, c) { return a.t - c.t || a.l - c.l; });
    var lines = [];
    parts.forEach(function (p) {
      var hit = null;
      for (var j = 0; j < lines.length && !hit; j++) {
        var L = lines[j];
        var overlap = Math.min(L.b, p.b) - Math.max(L.t, p.t);
        var height = Math.min(L.b - L.t, p.b - p.t);
        var gap = Math.max(L.l, p.l) - Math.min(L.r, p.r);
        if (overlap >= LINE_OVERLAP * height && gap <= LINE_GAP * height) hit = L;
      }
      if (hit) {
        hit.l = Math.min(hit.l, p.l); hit.t = Math.min(hit.t, p.t);
        hit.r = Math.max(hit.r, p.r); hit.b = Math.max(hit.b, p.b);
      } else {
        lines.push({ l: p.l, t: p.t, r: p.r, b: p.b });
      }
    });
    return lines.map(function (L) {
      return [round((L.l - box.left) / box.width), round((L.t - box.top) / box.height),
              round((L.r - L.l) / box.width), round((L.b - L.t) / box.height)];
    });
  }

  /** The annotation drawn on top at (x, y) on ``page`` — the newest wins —
   *  or null. ``pad`` widens each box a little so a thin underline is hittable. */
  function hitTest(anns, page, x, y, pad) {
    pad = pad || 0;
    for (var i = (anns || []).length - 1; i >= 0; i--) {
      var a = anns[i];
      if (a.page !== page || !a.rects) continue;
      for (var k = 0; k < a.rects.length; k++) {
        var q = a.rects[k];
        if (x >= q[0] - pad && x <= q[0] + q[2] + pad && y >= q[1] - pad && y <= q[1] + q[3] + pad) return a;
      }
    }
    return null;
  }

  /** Reading order: page, then top of the first line, then its left edge.
   *  A page-level annotation (no boxes) sorts to the top of its page. */
  function compare(a, b) {
    var ra = (a.rects && a.rects[0]) || [0, 0], rb = (b.rects && b.rects[0]) || [0, 0];
    return (a.page || 0) - (b.page || 0) || ra[1] - rb[1] || ra[0] - rb[0];
  }

  /** Selected text → one clean line. A word hyphenated across a line break
   *  keeps its hyphen (it may be a real one: "well-known"). */
  function cleanQuote(text) {
    return String(text == null ? "" : text)
      .replace(/­/g, "")
      .replace(/(\w)-[ \t]*\r?\n\s*(\w)/g, "$1-$2")
      .replace(/\s+/g, " ")
      .trim();
  }

  /** "safety, #gaps  turns" → ["safety", "gaps", "turns"]; duplicates dropped. */
  function parseTags(text) {
    var seen = {}, out = [];
    String(text == null ? "" : text).split(/[\s,]+/).forEach(function (t) {
      t = t.replace(/^#+/, "").replace(/["#]/g, "");
      if (t && !seen[t.toLowerCase()]) { seen[t.toLowerCase()] = true; out.push(t); }
    });
    return out;
  }

  root.PDFR_GEOM = {
    COLORS: COLORS, COLOR_NAME: COLOR_NAME,
    lineRects: lineRects, hitTest: hitTest, compare: compare,
    cleanQuote: cleanQuote, parseTags: parseTags,
  };
})(this);
