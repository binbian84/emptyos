/* PDF Reader — the home list grouped by vault folder (pure; no DOM).
 *
 * Loaded by the reader page before pdf-reader.js, and by
 * tests/js/pdf_reader_groups.test.mjs under `node --test`. One global,
 * PDFR_GROUPS. A PDF is filed under its top folder, then the folder below
 * that; one sitting directly in a top folder goes in that folder's "(this
 * folder)" group. Nothing is configured: it follows where the files live.
 */
(function (root) {
  "use strict";

  // in brackets, so a real folder named "Top level" is not mistaken for it
  var TOP_LEVEL = "(this folder)";
  var VAULT_ROOT = "Vault root";

  /** "10_Projects" → "Projects": the vault's one- or two-digit ordering
   *  prefix is for sorting, not reading. A year ("2024 Tax") is part of the
   *  name and stays; a name that is only a prefix keeps it. */
  function folderLabel(name) {
    if (!name) return VAULT_ROOT;
    return name.replace(/^\d{1,2}[_\- ]+/, "") || name;
  }

  function byName(a, b) {
    a = a.toLowerCase(); b = b.toLowerCase();
    return a < b ? -1 : a > b ? 1 : 0;
  }

  /** PDFs → [{key, name, label, count, subs: [{key, label, top, count, items}]}].
   *  Top folders sort by their own name (so a numbered vault keeps its
   *  order), the vault root last; within one, "(this folder)" first, then the
   *  sub-folders by name. Items keep the order they came in (newest first). */
  function group(pdfs) {
    var tops = {};
    (pdfs || []).forEach(function (p) {
      var parts = String(p.path || "").split("/");
      var top = parts.length > 1 ? parts[0] : "";
      var sub = parts.length > 2 ? parts[1] : "";
      var t = tops[top] || (tops[top] = { key: top, name: top, label: folderLabel(top), count: 0, subs: {} });
      var s = t.subs[sub] || (t.subs[sub] = {
        key: top + "/" + sub, label: sub || TOP_LEVEL, top: !sub, count: 0, items: [],
      });
      t.count++; s.count++;
      s.items.push(p);
    });
    return Object.keys(tops).sort(function (a, b) {
      if (!a !== !b) return a ? -1 : 1;  // the vault root last
      return byName(a, b);
    }).map(function (k) {
      var t = tops[k];
      t.subs = Object.keys(t.subs).map(function (s) { return t.subs[s]; }).sort(function (a, b) {
        return (b.top - a.top) || byName(a.label, b.label);
      });
      return t;
    });
  }

  root.PDFR_GROUPS = { group: group, folderLabel: folderLabel, TOP_LEVEL: TOP_LEVEL, VAULT_ROOT: VAULT_ROOT };
})(this);
