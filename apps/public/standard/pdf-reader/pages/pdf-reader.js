/* PDF Reader page — home list + full-screen reader.
 *
 * One global, PDFR. Two views share one URL scheme, the one the companion
 * notes already link to: `/pdf-reader/?path=<vault path>[&page=N][&a=<id>]`.
 * A query (not a hash) because those links are written into vault notes and
 * must stay stable; history.pushState + popstate give the same bookmarkable
 * URL and working Back button that EOS_UI.hashRoute gives a hash page.
 * `page` and `a` are one-shot: once applied they are dropped from the URL, so
 * a refresh resumes from the saved position rather than the old link.
 *
 * The reader is PDF.js's own viewer component (continuous scroll, text layer,
 * find), loaded from cdnjs on first open — same version EOS_PDF uses. ONE
 * viewer is built and reused for every document: PDFViewer attaches observers
 * to its container that it never removes, so a viewer per open would pile up.
 * Every open carries a generation number; anything that resolves after the
 * user moved on compares it and stops.
 */
(function () {
  "use strict";

  var PDFJS = "https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/";
  // PDF.js's own viewer constants (web/ui_utils.js: DEFAULT_SCALE_DELTA,
  // MIN_SCALE, MAX_SCALE), so the buttons zoom like its reference viewer.
  var ZOOM_STEP = 1.1, ZOOM_MIN = 0.1, ZOOM_MAX = 10;
  var SAVE_DELAY_MS = 1500;      // save once the reader settles on a page, not on every page flicked past
  // Cards drawn per open folder before "Show all" (chosen: about a dozen rows
  // of three; one attachments folder holds 464 PDFs, which drawn at once
  // stalls typing on a phone).
  var FOLDER_LIMIT = 40;
  // A search matching more than this many PDFs leaves folders closed:
  // three full folders' worth, and the old flat list stopped at 60.
  var SEARCH_OPEN_MAX = 120;
  var OPEN_KEY = "pdf-reader.open-folders";  // which folders this viewer left open
  var THUMB_WIDTH = 120;         // px, matches .pr-thumb canvas in the CSS
  var THEMES = ["light", "sepia", "dark"];
  var THEME_LABEL = { light: "Light", sepia: "Sepia", dark: "Dark" };
  var PRESET_SCALES = ["auto", "page-width", "page-fit", "page-actual"];

  var $ = function (id) { return document.getElementById(id); };
  var esc = function (s) { return EOS_UI.esc(s == null ? "" : String(s)); };

  var S = {
    pdfs: null,          // home list (null = not fetched yet)
    folders: {},         // folder key → its group, for drawing cards on open
    openFolders: {},     // folder keys this viewer left open (localStorage)
    query: "",
    prefs: { page_theme: "light" },
    gen: 0,              // bumped by every open/close; stale async work checks it
    path: "", task: null, doc: null, pages: 0, page: 1, firstPage: 1,
    viewer: null, eventBus: null, linkService: null,
    saveTimer: null, thumbObserver: null, warnedSave: false, openedFromHome: false,
    lastSave: null,      // the newest position save in flight (apiSafe never rejects)
    anns: [],            // this PDF's annotations, read from its companion note
    popAnn: null,        // the annotation whose pop-up is open, if any
    flash: null,         // {id, until}: briefly outline the annotation jumped to
    dragging: false,     // a selection is being dragged with the mouse: no pop-up yet
    pendingParts: null,  // the selection the open pop-up was shown for
    annSeq: 0,           // bumped by every annotation change (see changed())
  };

  // ── small helpers ──────────────────────────────────────────────────

  function params() { return new URLSearchParams(location.search); }

  function loadScript(src) {
    return new Promise(function (resolve, reject) {
      var s = document.createElement("script");
      s.src = src; s.onload = resolve;
      s.onerror = function () { reject(new Error("could not load " + src)); };
      document.head.appendChild(s);
    });
  }

  var _pdfjs = null;
  function loadPdfjs() {
    if (_pdfjs) return _pdfjs;
    var css = document.createElement("link");
    css.rel = "stylesheet"; css.href = PDFJS + "pdf_viewer.min.css";
    document.head.appendChild(css);
    _pdfjs = loadScript(PDFJS + "pdf.min.js")
      .then(function () {
        window.pdfjsLib.GlobalWorkerOptions.workerSrc = PDFJS + "pdf.worker.min.js";
        return loadScript(PDFJS + "pdf_viewer.min.js");
      })
      .catch(function (e) { _pdfjs = null; throw e; });
    return _pdfjs;
  }

  function enc(path) { return encodeURIComponent(path); }
  function fileUrl(path) { return "/api/vault/file?path=" + enc(path); }

  function fmtSize(bytes) {
    if (bytes >= 1048576) return (bytes / 1048576).toFixed(1) + " MB";
    return Math.max(1, Math.round(bytes / 1024)) + " KB";
  }

  function folderOf(path) { var i = path.lastIndexOf("/"); return i < 0 ? "" : path.slice(0, i); }

  // ── home ───────────────────────────────────────────────────────────

  function card(p) {
    var pr = p.progress;
    var badges = [];
    if (pr) badges.push({ label: "p. " + pr.page + " of " + pr.pages, variant: "status-active" });
    if (p.companion) badges.push({ label: "notes", variant: "neutral" });
    var meta = '<span class="pr-path">' + esc(folderOf(p.path) || "vault root") + "</span> · " + esc(fmtSize(p.size));
    var body = "";
    if (pr) {
      body = '<div class="eos-bar" aria-hidden="true"><div class="eos-bar-fill" style="width:' +
        (Math.min(1, pr.page / pr.pages) * 100).toFixed(1) + '%"></div></div>';
    }
    return EOS_UI.entityCard({
      title: p.title || p.name.replace(/\.pdf$/i, ""), meta: meta, body: body, badges: badges,
      onClick: "PDFR.open(" + JSON.stringify(p.path) + ")",
    });
  }

  function renderHome() {
    var list = $("pr-all"), cont = $("pr-continue");
    if (S.pdfs === null) {
      EOS_UI.loading("pr-all");
      return;
    }
    if (S.pdfs.error) {
      list.innerHTML = EOS_UI.errorState({ message: "Could not list the vault's PDFs: " + S.pdfs.error });
      return;
    }
    var q = S.query.trim().toLowerCase();
    var rows = S.pdfs.filter(function (p) {
      // the ".pdf" every path ends in is not a match: "p" or "pdf" would hit all
      return !q || p.path.toLowerCase().replace(/\.pdf$/, "").indexOf(q) >= 0 ||
        (p.title || "").toLowerCase().indexOf(q) >= 0;
    });
    var reading = rows.filter(function (p) { return p.progress; })
      .sort(function (a, b) { return b.progress.updated - a.progress.updated; }).slice(0, 6);
    $("pr-continue-wrap").hidden = !reading.length;
    cont.innerHTML = reading.map(card).join("");
    // a search opens the folders it matches only when few enough to draw at
    // once; otherwise they stay closed, like the unsearched list
    var opens = !!q && rows.length <= SEARCH_OPEN_MAX;
    $("pr-all-label").textContent = !q ? "All PDFs by folder (" + rows.length + ")"
      : rows.length + " matching PDF" + (rows.length === 1 ? "" : "s") +
        (opens ? "" : " — open a folder, or type more to narrow");
    S.folders = {};
    if (!S.pdfs.length) {
      list.innerHTML = EOS_UI.emptyState({ message: "No PDFs in the vault yet — add one to any vault folder and it shows up here." });
    } else if (!rows.length) {
      list.innerHTML = EOS_UI.emptyState({ message: "No PDF matches “" + S.query + "”." });
    } else {
      list.innerHTML = PDFR_GROUPS.group(rows).map(function (g) { return folderHtml(g, opens); }).join("");
    }
  }

  // One top folder: its sub-folders, or its cards straight away when every
  // PDF in it sits at its top level. Cards are drawn when a folder opens (or
  // a small search opens it), FOLDER_LIMIT at a time.
  function folderHtml(g, searching) {
    var flat = g.subs.length === 1 && g.subs[0].top;
    var open = searching || !!S.openFolders[g.key];
    var body;
    if (flat) {
      // the folder opens under its own key; its "Show all" names the group's
      S.folders[g.key] = S.folders[g.subs[0].key] = g.subs[0];
      body = '<div class="pr-folder-cards">' + (open ? folderCards(g.subs[0], false) : "") + "</div>";
    } else {
      body = g.subs.map(function (s) {
        S.folders[s.key] = s;
        var subOpen = searching || !!S.openFolders[s.key];
        return '<details class="pr-sub" data-key="' + EOS_UI.escAttr(s.key) + '"' + (subOpen ? " open" : "") + ">" +
          '<summary aria-label="' + EOS_UI.escAttr(s.label + ", " + pdfCount(s.count)) + '">' + esc(s.label) +
          ' <span class="pr-count">' + s.count + "</span></summary>" +
          '<div class="pr-folder-cards">' + (subOpen ? folderCards(s, false) : "") + "</div></details>";
      }).join("");
    }
    return '<details class="pr-group" data-key="' + EOS_UI.escAttr(g.key) + '"' + (open ? " open" : "") + ">" +
      '<summary title="' + EOS_UI.escAttr(g.name || "the vault's top level") + '" aria-label="' +
        EOS_UI.escAttr(g.label + ", " + pdfCount(g.count)) + '">' +
      '<span class="pr-group-name">' + esc(g.label) + '</span> <span class="pr-count">' + g.count + "</span></summary>" +
      '<div class="pr-group-body">' + body + "</div></details>";
  }

  function pdfCount(n) { return n + " PDF" + (n === 1 ? "" : "s"); }

  function folderCards(f, all) {
    var items = all ? f.items : f.items.slice(0, FOLDER_LIMIT);
    var html = '<div class="pr-list">' + items.map(card).join("") + "</div>";
    if (items.length < f.items.length) {
      html += '<button type="button" class="eos-btn eos-btn-sm pr-show-all" data-key="' + EOS_UI.escAttr(f.key) +
        '">Show all ' + f.count + "</button>";
    }
    return html;
  }

  // a folder opened or closed: draw its cards the first time, remember it
  function onFolderToggle(e) {
    var d = e.target;
    if (!d.matches || !d.matches("details.pr-group, details.pr-sub")) return;
    var key = d.dataset.key, box = d.querySelector(":scope > .pr-folder-cards, :scope > .pr-group-body > .pr-folder-cards");
    if (d.open && box && !box.firstChild && S.folders[key]) box.innerHTML = folderCards(S.folders[key], false);
    if (S.query.trim()) return;  // a search opens folders; it is not the viewer's choice
    if (d.open) S.openFolders[key] = true; else delete S.openFolders[key];
    try { localStorage.setItem(OPEN_KEY, JSON.stringify(Object.keys(S.openFolders))); } catch (err) { /* private window */ }
  }

  function onShowAll(e) {
    var b = e.target.closest(".pr-show-all");
    if (!b || !S.folders[b.dataset.key]) return;
    var box = b.parentNode;
    box.innerHTML = folderCards(S.folders[b.dataset.key], true);
    // the button is gone: keep keyboard focus here, on the first new card
    var next = box.querySelectorAll(".eos-entity-card")[FOLDER_LIMIT];
    if (next) {
      if (!next.hasAttribute("tabindex")) next.tabIndex = -1;
      next.focus();
    }
  }

  async function loadHome() {
    renderHome();  // the last list (or a spinner) while the fresh one loads
    // the position saved on the way out (Back) must land before the list is
    // read, or "Continue reading" shows the page from before
    if (S.lastSave) await S.lastSave;
    var r = await EOS.apiSafe("/pdf-reader/api/pdfs");
    S.pdfs = r.error ? { error: r.error } : (r.pdfs || []);
    if ($("pr-reader").hidden) renderHome();
  }

  // ── reader: one viewer, reused ─────────────────────────────────────

  function setStatus(html) { $("pr-status").innerHTML = html || ""; }

  function ensureViewer() {
    if (S.viewer) return;
    var V = window.pdfjsViewer;
    S.eventBus = new V.EventBus();
    S.linkService = new V.PDFLinkService({
      eventBus: S.eventBus,
      // a web link inside a PDF opens a new tab instead of navigating the reader away
      externalLinkTarget: V.LinkTarget ? V.LinkTarget.BLANK : 2,
      externalLinkRel: "noopener noreferrer nofollow",
    });
    var find = new V.PDFFindController({ eventBus: S.eventBus, linkService: S.linkService });
    var editorTypes = window.pdfjsLib.AnnotationEditorType || {};
    S.viewer = new V.PDFViewer({
      container: $("pr-container"), viewer: $("pr-viewer"), eventBus: S.eventBus,
      linkService: S.linkService, findController: find, removePageBorders: true,
      // PDF.js's own annotation editor is not used (annotations live in the
      // companion note), and in 3.11.174 its teardown throws on the second
      // setDocument — which left the previous PDF attached on every switch.
      annotationEditorMode: editorTypes.DISABLE !== undefined ? editorTypes.DISABLE : -1,
    });
    S.linkService.setViewer(S.viewer);
    wireEvents();
  }

  function syncPage(n) {
    S.page = n;
    $("pr-page").value = String(n);
    markCurrentThumb();
  }

  function wireEvents() {
    var bus = S.eventBus;
    bus.on("pagesinit", function () {
      // "auto" fits the width but caps the zoom, so a wide screen does not
      // blow a page up to 400 %; the fit button gives the full width
      S.viewer.currentScaleValue = "auto";
      if (S.firstPage > 1 && S.firstPage <= S.pages) S.viewer.currentPageNumber = S.firstPage;
      // PDF.js sends no pagechanging when a new document starts on page 1,
      // so read the page back rather than trust the previous document's
      syncPage(S.viewer.currentPageNumber);
      $("pr-container").focus({ preventScroll: true });
    });
    bus.on("pagechanging", function (e) {
      if (!S.pages) return;
      syncPage(e.pageNumber);
      scheduleSave();
    });
    bus.on("scalechanging", function (e) {
      $("pr-fit").textContent = Math.round(e.scale * 100) + "%";
    });
    // PDF.js empties a page box when it re-renders it (zoom), so the
    // annotation layer goes back on after every render
    bus.on("pagerendered", function (e) { if (e.source && e.source.div) drawPage(e.pageNumber, e.source.div); });
    bus.on("updatefindmatchescount", function (e) { showFindCount(e.matchesCount); });
    bus.on("updatefindcontrolstate", function (e) {
      if (e.state === 1) $("pr-find-count").textContent = "Not found";
      else showFindCount(e.matchesCount);
    });
  }

  function closeReader() {
    if (S.path && S.pages) saveProgress(true);  // flush the position before forgetting it
    clearTimeout(S.saveTimer);
    S.gen++;
    // Detach the viewer BEFORE destroying the document: the viewer's own
    // teardown touches the pages, which no longer exist once it is destroyed.
    // Each step is guarded so closing always finishes — a half-closed reader
    // would keep the home list hidden.
    var steps = [
      function () { if (S.eventBus) S.eventBus.dispatch("findbarclose", { source: null }); },
      function () { if (S.viewer && S.viewer.pdfDocument) S.viewer.setDocument(null); },
      function () { if (S.linkService) S.linkService.setDocument(null, null); },
      function () { if (S.task) S.task.destroy(); },   // also cancels a load still in flight
      function () { if (S.thumbObserver) S.thumbObserver.disconnect(); },
    ];
    steps.forEach(function (step) {
      try { step(); } catch (e) { console.warn("pdf-reader: close step failed", e); }
    });
    S.task = null; S.thumbObserver = null;
    S.doc = null; S.path = ""; S.pages = 0; S.page = 1; S.firstPage = 1;
    $("pr-page").value = "1"; $("pr-pages").textContent = "/ –"; $("pr-fit").textContent = "–";
    $("pr-toc").innerHTML = ""; $("pr-thumbs").innerHTML = ""; $("pr-find-count").textContent = "";
    renderNotesLink("");
    hidePop();
    S.anns = []; S.flash = null;
    renderNotebook();
    setStatus("");
  }

  function renderNotesLink(note) {
    var el = $("pr-notes");
    el.hidden = !note;
    el.innerHTML = note ? EOS.noteActions(note, "Notes") : "";
  }

  async function openReader(path, wantPage, wantAnn) {
    closeReader();
    var gen = S.gen;
    S.path = path;
    $("pr-home").hidden = true; $("pr-reader").hidden = false;
    $("pr-title").textContent = path.split("/").pop().replace(/\.pdf$/i, "");
    document.title = $("pr-title").textContent + " — PDF Reader";
    applyTheme();
    EOS_UI.loading("pr-status");
    if (wantPage || wantAnn) history.replaceState(null, "", "?path=" + enc(path));
    try {
      var info = await EOS.apiSafe("/pdf-reader/api/doc?path=" + enc(path));
      if (gen !== S.gen) return;
      if (info.error) throw new Error(info.error);
      renderNotesLink(info.companion);
      setAnnotations(info.annotations);
      if (info.title) {
        $("pr-title").textContent = info.title;
        document.title = info.title + " — PDF Reader";
      }
      var first = wantPage > 0 ? wantPage : 0;
      if (!first && wantAnn) {
        var hit = (info.annotations || []).filter(function (a) { return a.id === wantAnn; })[0];
        if (hit && hit.page > 0) first = hit.page;
      }
      if (!first) {
        var pr = await EOS.apiSafe("/pdf-reader/api/progress?path=" + enc(path));
        if (gen !== S.gen) return;
        if (pr.warning) warnOnce(pr.warning);
        first = (pr.progress && pr.progress.page) || 1;
      }
      S.firstPage = first;
      await loadPdfjs();
      if (gen !== S.gen) return;
      ensureViewer();
      // isEvalSupported:false closes CVE-2024-4367 in this PDF.js version: a
      // crafted font could otherwise run script in the page (fixed upstream
      // in 4.2.67). Any vault PDF may come from anywhere.
      S.task = window.pdfjsLib.getDocument({ url: fileUrl(path), isEvalSupported: false });
      var doc = await S.task.promise;
      if (gen !== S.gen) return;   // closeReader already destroyed the task
      S.doc = doc; S.pages = doc.numPages;
      S.viewer.setDocument(doc);
      S.linkService.setDocument(doc, null);
      $("pr-page").max = String(S.pages);
      $("pr-pages").textContent = "/ " + S.pages;
      renderToc(doc, gen);
      renderThumbs(doc, gen);
      setStatus("");
    } catch (e) {
      if (gen !== S.gen) return;  // a failure of a PDF the user already left
      setStatus(EOS_UI.errorState({ message: "Could not open this PDF: " + (e && e.message || e) }));
    }
  }

  // ── progress ───────────────────────────────────────────────────────

  function warnOnce(msg) {
    if (S.warnedSave) return;
    S.warnedSave = true;
    EOS_UI.toast(msg, false);
  }

  function saveProgress(keepalive) {
    if (!S.path || !S.pages || S.page < 1 || S.page > S.pages) return;
    S.lastSave = EOS.apiSafe("/pdf-reader/api/progress", {
      method: "POST", headers: { "Content-Type": "application/json" }, keepalive: !!keepalive,
      body: JSON.stringify({ path: S.path, page: S.page, pages: S.pages }),
    }).then(function (r) {
      if (r && r.error && !keepalive) warnOnce("Reading position not saved: " + r.error);
    });
  }

  function scheduleSave() {
    clearTimeout(S.saveTimer);
    S.saveTimer = setTimeout(function () { saveProgress(false); }, SAVE_DELAY_MS);
  }

  // ── navigation, zoom, colours, full screen ─────────────────────────

  function goPage(n) {
    if (!S.viewer || !S.pages) return;
    S.viewer.currentPageNumber = Math.max(1, Math.min(S.pages, n));
  }

  function onPageInput(e) {
    var n = Number(e.target.value);
    if (Number.isInteger(n) && n >= 1 && n <= S.pages) goPage(n);
    e.target.value = String(S.page);  // junk or out of range: show where you really are
  }

  function zoom(factor) {
    if (!S.viewer || !S.pages) return;
    S.viewer.currentScale = Math.max(ZOOM_MIN, Math.min(ZOOM_MAX, S.viewer.currentScale * factor));
  }

  function refit() {
    // a fit-to-window zoom is relative to the container, so re-apply it
    // after the container changes size (resize, rotation, full screen)
    if (S.viewer && S.pages && PRESET_SCALES.indexOf(S.viewer.currentScaleValue) >= 0) {
      S.viewer.currentScaleValue = S.viewer.currentScaleValue;
    }
  }

  function applyTheme() {
    var t = THEMES.indexOf(S.prefs.page_theme) >= 0 ? S.prefs.page_theme : "light";
    var r = $("pr-reader");
    THEMES.forEach(function (x) { r.classList.toggle("pr-theme-" + x, x === t); });
    $("pr-theme").textContent = THEME_LABEL[t];
  }

  function cycleTheme() {
    var i = THEMES.indexOf(S.prefs.page_theme);
    S.prefs.page_theme = THEMES[(i + 1) % THEMES.length];
    applyTheme();
    EOS.apiSafe("/settings/api/set", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ key: "pdf-reader.page_theme", value: S.prefs.page_theme }),
    }).then(function (r) { if (r && r.error) EOS_UI.toast("Page colours not saved: " + r.error, false); });
  }

  async function loadPrefs() {
    var prefs = await EOS.apiSafe("/pdf-reader/api/prefs");
    if (!prefs.error) S.prefs = prefs;
    applyTheme();
  }

  function toggleSide(show) {
    var r = $("pr-reader");
    var hidden = typeof show === "boolean" ? !show : !r.classList.contains("pr-side-hidden");
    r.classList.toggle("pr-side-hidden", hidden);
    $("pr-side-toggle").setAttribute("aria-pressed", hidden ? "false" : "true");
    refit();
  }

  function toggleFull() {
    // the whole page, not just the reader: settings panels, dialogs and
    // toasts are mounted on <body> and would be invisible otherwise
    if (document.fullscreenElement) document.exitFullscreen();
    else document.documentElement.requestFullscreen();
  }

  // ── sidebar: contents ──────────────────────────────────────────────

  async function renderToc(doc, gen) {
    var box = $("pr-toc");
    var outline;
    try { outline = await doc.getOutline(); } catch (e) { return; }  // document closed meanwhile
    if (gen !== S.gen) return;
    if (!outline || !outline.length) {
      box.innerHTML = EOS_UI.emptyState({ message: "This PDF has no table of contents — use Pages or Search." });
      return;
    }
    var items = [];
    function build(nodes) {
      return "<ul>" + nodes.map(function (n) {
        var i = items.push(n) - 1;
        return '<li><button class="pr-toc-item" data-i="' + i + '" title="Go to this section">' + esc(n.title) + "</button>" +
          (n.items && n.items.length ? build(n.items) : "") + "</li>";
      }).join("") + "</ul>";
    }
    box.innerHTML = build(outline);
    box.onclick = function (e) {
      var b = e.target.closest(".pr-toc-item");
      if (!b) return;
      var n = items[+b.dataset.i];
      if (n.dest) S.linkService.goToDestination(n.dest);
      else if (n.url) window.open(n.url, "_blank", "noopener");
    };
  }

  // ── sidebar: page thumbnails (rendered as they scroll into view) ───

  function renderThumbs(doc, gen) {
    var box = $("pr-thumbs");
    var html = '<div class="pr-thumbs-grid">';
    for (var i = 1; i <= doc.numPages; i++) {
      html += '<button class="pr-thumb" data-page="' + i + '" title="Go to page ' + i + '">' +
        '<div class="pr-thumb-blank"></div><span>' + i + "</span></button>";
    }
    box.innerHTML = html + "</div>";
    box.onclick = function (e) {
      var b = e.target.closest(".pr-thumb");
      if (b) goPage(+b.dataset.page);
    };
    S.thumbObserver = new IntersectionObserver(function (entries) {
      entries.forEach(function (en) {
        if (!en.isIntersecting) return;
        S.thumbObserver.unobserve(en.target);
        drawThumb(doc, gen, en.target);
      });
    }, { root: $("pr-side"), rootMargin: "200px" });
    box.querySelectorAll(".pr-thumb").forEach(function (b) { S.thumbObserver.observe(b); });
    markCurrentThumb();
  }

  async function drawThumb(doc, gen, btn) {
    try {
      var page = await doc.getPage(+btn.dataset.page);
      var base = page.getViewport({ scale: 1 });
      var vp = page.getViewport({ scale: THUMB_WIDTH * (window.devicePixelRatio || 1) / base.width });
      var c = document.createElement("canvas");
      c.width = Math.floor(vp.width); c.height = Math.floor(vp.height);
      await page.render({ canvasContext: c.getContext("2d"), viewport: vp }).promise;
      page.cleanup();
      if (gen !== S.gen) return;
      var blank = btn.querySelector(".pr-thumb-blank");
      if (blank) btn.replaceChild(c, blank);
    } catch (e) { /* the document was closed while drawing */ }
  }

  function markCurrentThumb() {
    var cur = $("pr-thumbs").querySelector(".pr-thumb.current");
    if (cur) cur.classList.remove("current");
    var next = $("pr-thumbs").querySelector('.pr-thumb[data-page="' + S.page + '"]');
    if (next) next.classList.add("current");
  }

  // ── sidebar: search ────────────────────────────────────────────────

  function runFind(again, previous) {
    if (!S.eventBus || !S.pages) return;
    var q = $("pr-find-q").value.trim();
    if (!q) {
      S.eventBus.dispatch("findbarclose", { source: null });  // drop the old highlights too
      $("pr-find-count").textContent = "";
      return;
    }
    S.eventBus.dispatch("find", {
      source: null, type: again ? "again" : "", query: q, phraseSearch: true, caseSensitive: false,
      entireWord: false, highlightAll: true, findPrevious: !!previous, matchDiacritics: false,
    });
  }

  function showFindCount(m) {
    if (!m || !m.total) { $("pr-find-count").textContent = ""; return; }
    $("pr-find-count").textContent = m.current + " of " + m.total;
  }

  function showTab(name) {
    document.querySelectorAll(".pr-tabs .eos-tab").forEach(function (t) {
      t.classList.toggle("active", t.dataset.tab === name);
    });
    document.querySelectorAll(".pr-pane").forEach(function (p) { p.hidden = p.dataset.pane !== name; });
    if (name === "find") $("pr-find-q").focus();
    if (name === "thumbs") {
      var cur = $("pr-thumbs").querySelector(".pr-thumb.current");
      if (cur) cur.scrollIntoView({ block: "center" });
    }
  }

  // ── annotations: drawn from, and saved to, the companion note ──────

  var G = window.PDFR_GEOM;
  var TYPE_LABEL = { hl: "Highlight", ul: "Underline", note: "Sticky note", ink: "Drawing" };
  var FLASH_MS = 1600;
  // page fraction ≈ 3 px on an 800 px page: makes a 2 px underline clickable
  var HIT_PAD = 0.004;

  function annUrl(id) { return "/pdf-reader/api/annotations/" + encodeURIComponent(id); }
  // a colour letter from the note, only ever one of the six known inks
  function inkOf(a) { return G.COLORS.indexOf(a.color) >= 0 ? a.color : "y"; }

  function setAnnotations(list) {
    S.anns = (list || []).slice().sort(G.compare);
    redrawAll();
    renderNotebook();
  }

  function pageDiv(n) {
    var pv = S.viewer && S.pages ? S.viewer.getPageView(n - 1) : null;
    return pv && pv.div;
  }

  function redrawAll() {
    for (var n = 1; n <= S.pages; n++) {
      var div = pageDiv(n);
      if (div) drawPage(n, div);
    }
  }

  function drawPage(n, div) {
    var layer = div.querySelector(":scope > .pr-annots");
    if (!layer) {
      layer = document.createElement("div");
      layer.className = "pr-annots";
      layer.setAttribute("aria-hidden", "true");
      div.appendChild(layer);
    }
    var flashing = S.flash && Date.now() < S.flash.until ? S.flash.id : "";
    layer.innerHTML = S.anns.filter(function (a) {
      return a.page === n && (a.type === "hl" || a.type === "ul") && a.rects && a.rects.length;
    }).map(function (a) {
      var cls = "pr-mark pr-" + a.type + " pr-c-" + inkOf(a) + (a.id === flashing ? " pr-flash" : "");
      return a.rects.map(function (r) {
        return '<div class="' + cls + '" data-id="' + EOS_UI.escAttr(a.id) + '" style="left:' + r[0] * 100 + "%;top:" +
          r[1] * 100 + "%;width:" + r[2] * 100 + "%;height:" + r[3] * 100 + '%"></div>';
      }).join("");
    }).join("");
  }

  // Selected text, one part per page it touches. Text comes from the text
  // layer's own nodes: Range.toString() drops PDF.js's line-break <br>s and
  // would glue the last word of one line to the first of the next.
  function rangeText(range, root) {
    var out = "", walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT);
    for (var node = walker.nextNode(); node; node = walker.nextNode()) {
      if (!range.intersectsNode(node)) continue;
      if (node.nodeType === 3) {
        var a = node === range.startContainer ? range.startOffset : 0;
        var b = node === range.endContainer ? range.endOffset : node.data.length;
        out += node.data.slice(a, b);
      } else if (node.tagName === "BR") {
        out += "\n";
      }
    }
    return out;
  }

  function selectionRange() {
    var sel = window.getSelection();
    if (!sel || sel.isCollapsed || !sel.rangeCount) return null;
    var r = sel.getRangeAt(0);
    return $("pr-viewer").contains(r.commonAncestorContainer) ? r : null;
  }

  function selectionParts() {
    var range = selectionRange();
    if (!range) return [];
    var parts = [];
    $("pr-viewer").querySelectorAll(".page").forEach(function (div) {
      var tl = div.querySelector(".textLayer");
      if (!tl || !range.intersectsNode(tl)) return;
      var sub = document.createRange();
      if (tl.contains(range.startContainer)) sub.setStart(range.startContainer, range.startOffset);
      else sub.setStart(tl, 0);
      if (tl.contains(range.endContainer)) sub.setEnd(range.endContainer, range.endOffset);
      else sub.setEnd(tl, tl.childNodes.length);
      var quote = G.cleanQuote(rangeText(sub, tl));
      var rects = G.lineRects(sub.getClientRects(), div.getBoundingClientRect());
      if (!quote || !rects.length) return;
      // character offsets into the page's text layer: a second way to find
      // the words again if the boxes ever stop matching
      var pre = document.createRange();
      pre.setStart(tl, 0); pre.setEnd(sub.startContainer, sub.startOffset);
      var start = pre.toString().length;
      parts.push({ page: +div.dataset.pageNumber, quote: quote, rects: rects,
                   offsets: [start, start + sub.toString().length] });
    });
    return parts;
  }

  // The backend's caps on one annotation (app.py MAX_TEXT, MAX_RECTS):
  // checked here first, so an over-long selection is kept for the user to
  // trim instead of being cleared and then refused.
  var MAX_QUOTE = 4000, MAX_LINES = 200;

  // Where a save belongs: the PDF open when the action started. A dialog can
  // stay open while the user goes Back to another PDF, and the save must
  // still go to the note it was written for.
  function here() { return { gen: S.gen, path: S.path }; }

  // Every annotation change bumps this, before and after its request, so a
  // re-read of the note that started earlier cannot paint over it.
  function changed() { S.annSeq++; }

  async function createFromSelection(type, color, thenEdit, fromPop) {
    var parts = selectionParts();
    // a tap on the pop-up can clear a touch selection before the click
    // lands; the pop-up remembers what it was opened for
    if (!parts.length && fromPop && S.pendingParts) parts = S.pendingParts;
    if (!parts.length) { EOS_UI.toast("Select some text on a page first.", false); return; }
    var big = parts.filter(function (p) { return p.quote.length > MAX_QUOTE || p.rects.length > MAX_LINES; })[0];
    if (big) {
      EOS_UI.toast("That selection is too long for one highlight (" + big.quote.length + " characters on page " +
        big.page + "; " + MAX_QUOTE + " at most). Select less and try again.", false);
      return;  // the selection stays, so it can be shortened
    }
    window.getSelection().removeAllRanges();
    hidePop();
    var ctx = here(), made = [], failed = [];
    changed();
    for (var i = 0; i < parts.length; i++) {
      var body = Object.assign({ path: ctx.path, type: type, color: color || S.prefs.default_color }, parts[i]);
      var r = await EOS.apiSafe("/pdf-reader/api/annotations", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
      });
      if (r.error) { failed.push("page " + parts[i].page + ": " + r.error); continue; }
      made.push(Object.assign({ sub_notes: 0 }, r.annotation));
      if (ctx.gen === S.gen) renderNotesLink(r.companion);
    }
    changed();
    if (failed.length) {
      EOS_UI.toast((made.length ? "Saved " + made.length + " of " + parts.length + " pages. " : "") +
        "Not saved — " + failed.join("; "), false);
    }
    if (!made.length || ctx.gen !== S.gen) return;
    setAnnotations(S.anns.concat(made));
    if (thenEdit) openEditor(made[0]);
  }

  async function patchAnn(a, changes, ctx) {
    ctx = ctx || here();
    changed();
    var r = await EOS.apiSafe(annUrl(a.id), {
      method: "PATCH", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(Object.assign({ path: ctx.path }, changes)),
    });
    changed();
    if (r.error) { EOS_UI.toast("Not saved: " + r.error, false); return; }
    if (ctx.gen !== S.gen) { EOS_UI.toast("Saved to the note of the PDF you left"); return; }
    setAnnotations(S.anns.map(function (x) {
      return x.id === a.id ? Object.assign({ sub_notes: x.sub_notes }, r.annotation) : x;
    }));
  }

  async function deleteAnn(a) {
    hidePop();
    var ctx = here();
    var msg = "Delete this " + (TYPE_LABEL[a.type] || "annotation").toLowerCase() + " from the PDF's note?";
    if (a.sub_notes) {
      msg += "\n\nThe " + a.sub_notes + " indented line" + (a.sub_notes === 1 ? "" : "s") +
        " under it in the note will be deleted with it.";
    }
    if (!await EOS_UI.confirm({ message: msg, action: "Delete", danger: true })) return;
    changed();
    var r = await EOS.apiSafe(annUrl(a.id) + "?path=" + enc(ctx.path), { method: "DELETE" });
    changed();
    if (r.error) { EOS_UI.toast("Not deleted: " + r.error, false); return; }
    if (ctx.gen !== S.gen) { EOS_UI.toast("Deleted from the note of the PDF you left"); return; }
    setAnnotations(S.anns.filter(function (x) { return x.id !== a.id; }));
    EOS_UI.toast("Deleted from the note");
  }

  function openEditor(a) {
    hidePop();
    var ctx = here();
    var fields = [
      { key: "comment", label: "Note", type: "textarea", value: a.comment || "", placeholder: "Your thoughts on this passage" },
      { key: "tags", label: "Tags", type: "text", value: (a.tags || []).join(" "), placeholder: "Separate tags with spaces or commas" },
    ];
    if (a.type === "hl" || a.type === "ul") {
      fields.push({ key: "color", label: "Colour", type: "select", value: a.color,
        options: G.COLORS.map(function (c) { return { value: c, label: G.COLOR_NAME[c] }; }) });
      fields.push({ key: "type", label: "Style", type: "select", value: a.type,
        options: [{ value: "hl", label: "Highlight" }, { value: "ul", label: "Underline" }] });
    }
    EOS_UI.formModal({
      title: a.page > 0 ? "Note on page " + a.page : "Note", fields: fields, submitLabel: "Save to note",
      onSubmit: function (v) {
        var changes = { comment: v.comment, tags: G.parseTags(v.tags) };
        if (v.color) changes.color = v.color;
        if (v.type) changes.type = v.type;
        patchAnn(a, changes, ctx);
      },
    });
  }

  function findAnn(id) { return S.anns.filter(function (a) { return a.id === id; })[0] || null; }

  // Bring an annotation into view and outline it for a moment.
  function goToAnn(a) {
    var div = a.page > 0 ? pageDiv(a.page) : null;
    if (!div) { EOS_UI.toast("This note names no page in the PDF.", false); return; }
    var box = $("pr-container");
    if (a.rects && a.rects.length) {
      var top = div.getBoundingClientRect().top - box.getBoundingClientRect().top + a.rects[0][1] * div.clientHeight;
      box.scrollTop += top - box.clientHeight / 3;
      S.flash = { id: a.id, until: Date.now() + FLASH_MS };
      drawPage(a.page, div);
      setTimeout(function () { var d = pageDiv(a.page); if (d) drawPage(a.page, d); }, FLASH_MS + 50);
    } else {
      goPage(a.page);  // a page-level note: no boxes to point at
    }
    if (window.matchMedia("(max-width: 900px)").matches) toggleNotebook(false);
  }

  // ── the pop-up: over a selection, or over a clicked highlight ──────

  function swatches(current, verb) {
    return G.COLORS.map(function (c) {
      var name = G.COLOR_NAME[c];
      return '<button type="button" class="pr-swatch pr-c-' + c + '" data-act="color" data-color="' + c + '"' +
        ' aria-label="' + verb + " " + name.toLowerCase() + '" title="' + verb + " " + name.toLowerCase() +
        (verb === "Highlight" && c === current ? " (h)" : "") + '"' +
        (current ? ' aria-pressed="' + (c === current) + '"' : "") + "></button>";
    }).join("");
  }

  function showPop(html, label, anchor) {
    var pop = $("pr-pop"), view = $("pr-view").getBoundingClientRect();
    pop.innerHTML = html;
    pop.setAttribute("aria-label", label);
    pop.hidden = false;
    var w = pop.offsetWidth, h = pop.offsetHeight, gap = 8;
    var left = Math.min(Math.max(gap, anchor.left + anchor.width / 2 - w / 2 - view.left), view.width - w - gap);
    var top = anchor.bottom - view.top + gap;
    if (top + h > view.height - gap) top = anchor.top - view.top - h - gap;
    pop.style.left = Math.max(gap, left) + "px";
    pop.style.top = Math.max(gap, top) + "px";
  }

  function hidePop() {
    var pop = $("pr-pop");
    if (pop) { pop.hidden = true; pop.innerHTML = ""; }
    S.popAnn = null; S.pendingParts = null;
  }

  function showSelectionPop() {
    var range = selectionRange();
    if (!range || S.dragging) { if (!S.popAnn) hidePop(); return; }
    var rects = range.getClientRects();
    if (!rects.length) return;
    S.popAnn = null;
    S.pendingParts = selectionParts();
    showPop(swatches(S.prefs.default_color, "Highlight") + '<span class="pr-pop-sep"></span>' +
      '<button type="button" class="eos-btn eos-btn-sm" data-act="ul" title="Underline the selection (u)">Underline</button>' +
      '<button type="button" class="eos-btn eos-btn-sm" data-act="note" title="Highlight it and write a note (n)">Note</button>',
      "Highlight the selection", rects[rects.length - 1]);
  }

  function showAnnPop(a, anchor) {
    S.popAnn = a;
    var other = a.type === "ul" ? "hl" : "ul";
    showPop(swatches(a.color, "Make it") + '<span class="pr-pop-sep"></span>' +
      '<button type="button" class="eos-btn eos-btn-sm" data-act="style" data-type="' + other + '" title="Switch this to ' +
        TYPE_LABEL[other].toLowerCase() + '">' + TYPE_LABEL[other] + "</button>" +
      '<button type="button" class="eos-btn eos-btn-sm" data-act="edit" title="Write a note or tags on it (n)">' +
        (a.comment ? "Edit note" : "Note") + "</button>" +
      '<button type="button" class="eos-btn eos-btn-sm" data-act="del" title="Delete it from the PDF\'s note">Delete</button>',
      TYPE_LABEL[a.type] + " on page " + a.page, anchor);
  }

  function onPopClick(e) {
    var b = e.target.closest("button[data-act]");
    if (!b) return;
    var act = b.dataset.act, a = S.popAnn;
    if (a) {
      if (act === "color") patchAnn(a, { color: b.dataset.color });
      else if (act === "style") patchAnn(a, { type: b.dataset.type });
      else if (act === "edit") openEditor(a);
      else if (act === "del") deleteAnn(a);
      if (act !== "del") hidePop();
      return;
    }
    if (act === "color") createFromSelection("hl", b.dataset.color, false, true);
    else if (act === "ul") createFromSelection("ul", "", false, true);
    else if (act === "note") createFromSelection("hl", "", true, true);
  }

  // A click (not a drag) on a highlight opens its pop-up; anywhere else closes it.
  function onPagePointerUp(e) {
    S.dragging = false;
    if (selectionRange()) { showSelectionPop(); return; }
    var div = e.target.closest && e.target.closest(".pdfViewer .page");
    var hit = null;
    if (div && !e.target.closest("a")) {
      var box = div.getBoundingClientRect();
      hit = G.hitTest(S.anns, +div.dataset.pageNumber,
        (e.clientX - box.left) / box.width, (e.clientY - box.top) / box.height, HIT_PAD);
    }
    if (hit) showAnnPop(hit, { left: e.clientX, top: e.clientY, width: 0, bottom: e.clientY });
    else hidePop();
  }

  // ── notebook ───────────────────────────────────────────────────────

  function renderNotebook() {
    var list = $("pr-nb-list");
    var n = S.anns.length;
    $("pr-nb-label").textContent = n ? "Notebook · " + n : "Notebook";
    $("pr-nb-toggle").textContent = n ? "Notebook (" + n + ")" : "Notebook";
    if (!S.path) { list.innerHTML = ""; return; }
    if (!n) {
      list.innerHTML = EOS_UI.emptyState({
        message: "Select text on a page to highlight it. Every highlight and note is saved in this PDF's note in your vault.",
      });
      return;
    }
    list.innerHTML = S.anns.map(function (a) {
      var kind = a.legacy ? "Page note" : (TYPE_LABEL[a.type] || "Note");
      var color = a.type === "hl" || a.type === "ul" || a.legacy ? " pr-c-" + inkOf(a) : "";
      var where = a.page > 0 ? "p. " + a.page : "page unknown";
      var head = '<span class="pr-nb-meta">' + esc(kind) + " · " + where + "</span>" +
        (a.quote ? '<span class="pr-nb-quote">' + esc(a.quote) + "</span>" : "");
      return '<div class="pr-nb-item' + color + '" data-id="' + EOS_UI.escAttr(a.id) + '">' +
        // an old Library line with no page has nowhere to go to
        (a.page > 0 ? '<button type="button" class="pr-nb-go" data-act="go" title="Go to it in the PDF">' + head + "</button>"
                    : '<div class="pr-nb-go">' + head + "</div>") +
        (a.comment ? '<div class="pr-nb-comment">' + esc(a.comment) + "</div>" : "") +
        (a.tags && a.tags.length ? '<div class="pr-nb-tags">' + a.tags.map(function (t) { return "#" + esc(t); }).join(" ") + "</div>" : "") +
        '<div class="pr-nb-actions">' +
          '<button type="button" class="eos-btn eos-btn-sm" data-act="edit" title="Edit its note and tags">' + (a.comment ? "Edit" : "Add note") + "</button>" +
          '<button type="button" class="eos-btn eos-btn-sm" data-act="del" title="Delete it from the PDF\'s note">Delete</button>' +
        "</div></div>";
    }).join("");
  }

  function onNotebookClick(e) {
    var b = e.target.closest("button[data-act]"), item = e.target.closest(".pr-nb-item");
    var a = item && findAnn(item.dataset.id);
    if (!b || !a) return;
    if (b.dataset.act === "go") goToAnn(a);
    else if (b.dataset.act === "edit") openEditor(a);
    else if (b.dataset.act === "del") deleteAnn(a);
  }

  var NB_KEY = "pdf-reader.notebook";
  function toggleNotebook(show) {
    var r = $("pr-reader");
    var hidden = typeof show === "boolean" ? !show : !r.classList.contains("pr-nb-hidden");
    r.classList.toggle("pr-nb-hidden", hidden);
    $("pr-nb-toggle").setAttribute("aria-pressed", hidden ? "false" : "true");
    refit();
    return hidden;
  }

  // The note may have been edited by hand meanwhile: re-read it on return.
  async function reloadAnnotations() {
    if (!S.path) return;
    var gen = S.gen, seq = S.annSeq;
    var info = await EOS.apiSafe("/pdf-reader/api/doc?path=" + enc(S.path));
    // a highlight saved meanwhile is newer than this read: keep what is shown
    if (gen !== S.gen || seq !== S.annSeq || info.error) return;
    renderNotesLink(info.companion);
    setAnnotations(info.annotations);
  }

  // ── routing ────────────────────────────────────────────────────────

  function route() {
    var p = params(), path = p.get("path");
    if (path) {
      var page = parseInt(p.get("page") || "", 10);
      if (path === S.path) { if (page > 0) goPage(page); return; }
      openReader(path, page > 0 ? page : 0, p.get("a") || "");
    } else {
      closeReader();
      if (document.fullscreenElement) document.exitFullscreen();  // full screen is for reading
      S.openedFromHome = false;
      $("pr-reader").hidden = true; $("pr-home").hidden = false;
      document.title = "PDF Reader";
      loadHome();  // fresh each time: "Continue reading" moves as you read
    }
  }

  function open(path) {
    S.openedFromHome = true;
    history.pushState(null, "", "?path=" + enc(path));
    route();
  }

  function back() {
    // came from the list → real Back, so history does not grow home/A/home/B…
    if (S.openedFromHome) { history.back(); return; }
    history.pushState(null, "", location.pathname);
    route();
  }

  // ── wiring ─────────────────────────────────────────────────────────

  var settings = EOS_UI.settingsPanel({
    id: "pr-settings-panel", title: "PDF Reader settings", app: "pdf-reader",
    onSave: function () { loadPrefs(); },  // the panel and the colour button stay one setting
  });
  $("pr-settings").addEventListener("click", function () { settings.open(); });
  $("pr-settings-home").addEventListener("click", function () { settings.open(); });

  var queryTimer = null;
  $("pr-q").addEventListener("input", function (e) {
    S.query = e.target.value;
    clearTimeout(queryTimer);
    queryTimer = setTimeout(renderHome, 150);  // one redraw per pause in typing, not per key
  });
  // `toggle` does not bubble: listen in the capture phase
  $("pr-all").addEventListener("toggle", onFolderToggle, true);
  $("pr-all").addEventListener("click", onShowAll);
  $("pr-back").addEventListener("click", back);
  $("pr-prev").addEventListener("click", function () { goPage(S.page - 1); });
  $("pr-next").addEventListener("click", function () { goPage(S.page + 1); });
  $("pr-page").addEventListener("change", onPageInput);
  $("pr-zoom-in").addEventListener("click", function () { zoom(ZOOM_STEP); });
  $("pr-zoom-out").addEventListener("click", function () { zoom(1 / ZOOM_STEP); });
  $("pr-fit").addEventListener("click", function () { if (S.viewer && S.pages) S.viewer.currentScaleValue = "page-width"; });
  $("pr-theme").addEventListener("click", cycleTheme);
  if (document.fullscreenEnabled) {
    $("pr-full").addEventListener("click", toggleFull);
  } else {
    $("pr-full").disabled = true;
    $("pr-full").title = "Full screen is not available in this browser";
  }
  $("pr-side-toggle").addEventListener("click", function () { toggleSide(); });
  document.querySelectorAll(".pr-tabs .eos-tab").forEach(function (t) {
    t.addEventListener("click", function () { showTab(t.dataset.tab); });
  });
  $("pr-find-form").addEventListener("submit", function (e) { e.preventDefault(); runFind(true, false); });
  $("pr-find-q").addEventListener("input", function () { runFind(false, false); });
  $("pr-find-next").addEventListener("click", function () { runFind(true, false); });
  $("pr-find-prev").addEventListener("click", function () { runFind(true, true); });

  $("pr-nb-toggle").addEventListener("click", function () {
    var hidden = toggleNotebook();
    try { localStorage.setItem(NB_KEY, hidden ? "hidden" : "shown"); } catch (e) { /* private window */ }
  });
  $("pr-nb-list").addEventListener("click", onNotebookClick);
  var pop = $("pr-pop");
  // keep the text selected while a pop-up button is pressed
  pop.addEventListener("mousedown", function (e) { e.preventDefault(); });
  pop.addEventListener("click", onPopClick);
  var container = $("pr-container");
  // Only a mouse drag holds the pop-up back. A touch selection (long-press,
  // then handles) is followed through selectionchange instead, and a touch
  // pan ends in pointercancel with no pointerup.
  container.addEventListener("pointerdown", function (e) {
    if (e.button === 0 && e.pointerType === "mouse") S.dragging = true;
  });
  container.addEventListener("pointercancel", function () { S.dragging = false; });
  container.addEventListener("pointerup", onPagePointerUp);
  container.addEventListener("scroll", function () {
    if (S.popAnn) hidePop();
    else if (!pop.hidden) showSelectionPop();  // follow the selection as it scrolls
  }, { passive: true });
  // touch selection (long-press, handles) ends with no pointerup on the text
  var selTimer = null;
  document.addEventListener("selectionchange", function () {
    clearTimeout(selTimer);
    selTimer = setTimeout(function () { if (!S.dragging && !S.popAnn) showSelectionPop(); }, 250);
  });
  document.addEventListener("keydown", function (e) { if (e.key === "Escape" && !pop.hidden) hidePop(); });

  function inReader() { return !$("pr-reader").hidden; }
  EOS.keys.register("[", "Previous page (PDF reader)", function () { if (inReader()) goPage(S.page - 1); });
  EOS.keys.register("]", "Next page (PDF reader)", function () { if (inReader()) goPage(S.page + 1); });
  EOS.keys.register("t", "Show or hide the reader sidebar", function () { if (inReader()) toggleSide(); });
  EOS.keys.register("h", "Highlight the selected text (PDF reader)", function () {
    if (inReader() && selectionRange()) createFromSelection("hl", "", false);
  });
  EOS.keys.register("u", "Underline the selected text (PDF reader)", function () {
    if (inReader() && selectionRange()) createFromSelection("ul", "", false);
  });
  EOS.keys.register("n", "Write a note on the selection or the open highlight (PDF reader)", function () {
    if (!inReader()) return;
    if (selectionRange()) createFromSelection("hl", "", true);
    else if (S.popAnn) openEditor(S.popAnn);
  });

  // The reader is fixed-position, so it must start where flowing content
  // starts — under the nav and under any banner the platform inserts (which
  // can appear after load). #pr-anchor sits in the flow at exactly that spot.
  function placeReader() {
    var top = Math.max(0, Math.round($("pr-anchor").getBoundingClientRect().top + window.scrollY));
    $("pr-reader").style.setProperty("--pr-top", top + "px");
  }
  var refitTimer = null;
  function onResize() {
    placeReader();
    clearTimeout(refitTimer);
    refitTimer = setTimeout(refit, 150);
  }
  placeReader();
  window.addEventListener("resize", onResize);
  document.addEventListener("fullscreenchange", function () { setTimeout(refit, 50); });
  if (window.ResizeObserver) new ResizeObserver(placeReader).observe(document.body);

  window.addEventListener("popstate", route);
  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState === "hidden") saveProgress(true);
    else reloadAnnotations();  // pick up edits made to the note meanwhile
  });

  (async function boot() {
    var narrow = window.matchMedia("(max-width: 900px)").matches;
    if (narrow) toggleSide(false);
    var nb = null;
    try { nb = localStorage.getItem(NB_KEY); } catch (e) { /* private window */ }
    // on a narrow screen the notebook would cover the page: start closed,
    // whatever was chosen on a wide one
    toggleNotebook(!narrow && (nb ? nb === "shown" : window.matchMedia("(min-width: 1200px)").matches));
    try {
      (JSON.parse(localStorage.getItem(OPEN_KEY) || "[]") || []).forEach(function (k) {
        if (typeof k === "string") S.openFolders[k] = true;
      });
    } catch (e) { /* private window, or a hand-edited value */ }
    await loadPrefs();
    route();
  })();

  window.PDFR = { open: open, home: back, _state: S };
})();
