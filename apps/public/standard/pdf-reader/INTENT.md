# Intent — PDF Reader

> Living design doc for `apps/public/standard/pdf-reader/`. Edit as the app evolves.
> Birth certificate: approved plan of 2026-11-09 (session plan
> `10_Projects/emptyos/log/_plans/pdf-reader.md`). Changelog:
> `10_Projects/emptyos/log/app-development.md`.

## Why

EmptyOS had no real PDF reader. The shared `EOS_PDF` drawer shows one page at a
time as a picture, so text cannot be selected and highlights had to be typed by
hand as "page + quote". This app reads **any PDF in the vault** full-screen and
copies the workflow of two dedicated readers the user paid for: select-to-highlight,
comments and tags, AI on a selection and daily review of highlights from one, and
excerpts arranged into an outline or mind map beside the PDF from the other.

Every annotation lives in **one companion note per PDF** (`## Highlights`), which
is the source of truth: the API reads annotations out of the note, and a hand
edit to the note shows up on the next read (the page re-reads the note whenever
it is brought back into view). A Library paper's own note is its companion.
Format and rules: `notes.py`.

The page (`pages/`) is PDF.js's own viewer component (continuous scroll,
selectable text, find), loaded from cdnjs on first open — the same version
`EOS_PDF` uses. One URL for both views: `/pdf-reader/` lists the vault's PDFs,
`/pdf-reader/?path=<vault path>[&page=N][&a=<annotation id>]` reads one; the
links written into companion notes use exactly that form. Reading position
(page of pages) is machine bookkeeping in `data/apps/pdf-reader/progress.json`,
not vault content, so turning a page never touches a note.

The home list is grouped by vault folder (`pages/home-groups.js`): top folder,
then the folder below it, each with a count, collapsed until opened. A folder's
cards are drawn when it opens: the first 40, then all of them on "Show all".
Which folders a viewer left open is a per-browser convenience in localStorage.
A search opens every folder with a match when it matches 120 PDFs or fewer
(otherwise the folders stay closed, with their counts), without changing what
was left open; it ignores the ".pdf" every path ends in.

## Relationships

**Calls into** (`self.call_app(...)`):
- (none) — Library papers are found by querying the vault for `local_pdf`, not by
  calling Library, so the reader works when Library is not installed.

**Emits:**
- `pdf-reader:annotation_added` — an annotation was written to a companion note.
- `pdf-reader:annotation_removed` — one was deleted.
- `pdf-reader:companion_created` — the first annotation on a PDF created its note
  (the planned reactor journal line hangs off this one, not off every highlight).

**Listens for** (`@on_event`):
- (none)

## Open questions

- Page links in the note are relative (`/pdf-reader/?path=…&a=…`) so they work
  inside EmptyOS. To make them clickable from an external markdown editor, set
  `[apps.pdf-reader] link_base = "http://<host>:<port>"` in `emptyos.toml`.
- An old Library highlight is recognised only when it opens with `p.<n>` or a
  quote and ends in `(YYYY-MM-DD)`. A Library note typed with neither (no page,
  no quote) stays a plain line the reader does not show.
- Deleting a highlight also removes the indented lines under it (the user's
  sub-notes on it). `GET /api/doc` reports each annotation's `sub_notes`, and
  the delete dialog names how many lines go with it.
- A highlight is stored as one box per line, as fractions of the page, plus
  character offsets into the page's text layer. Only the boxes are used to
  draw it today; the offsets (and the quote) are there to find the words again
  if a PDF is replaced by a re-typeset copy. Nothing re-anchors yet.
- A selection that runs over a page break becomes one highlight per page, so
  each bullet keeps one page link.
- Highlighter inks (`.pr-c-*` in the CSS) are fixed colours, not theme tokens,
  so a highlight looks the same under every app theme; the note records the
  colour by name, not by value.
- Editing an old Library line that names no page writes it back as `p.0`
  (the reader shows it as "page unknown" with nothing to go to). Linking such
  lines properly belongs with the Library work (plan R8).
- The page opts out of the global double-click dictionary (`data-no-dict`):
  double-click selects a word to highlight. Looking a word up belongs to the
  planned "ask AI" pop-up (R4).
- `emptyos/sdk/base_app_vault.py::vault_set_section` splits frontmatter on any
  `---` and rewrites line endings, so this app edits notes through its own
  line-surgical editor (`notes.py`) instead. Fixing the platform helper is a
  separate change.
- PDF.js's built-in annotation editor is switched off
  (`annotationEditorMode: DISABLE`): annotations live in the companion note,
  and in 3.11.174 that editor's teardown throws when a second document is
  opened, which left the previous PDF attached.
- The page needs the network on first open (PDF.js from cdnjs). Vendor
  `pdf.min.js` + worker + `pdf_viewer` into `pages/` if an offline build is
  ever wanted.
- `test_toolbar_is_not_covered` can only go red where a platform banner is
  showing (e.g. "AI offline" on a sandbox with no think provider); on a daemon
  with no banner the reader's measured top equals the nav height either way.

## Future

- R4–R8 of the session plan: ask AI, sticky notes and pen, outline/mind map,
  review, entry points.
- R11: an automatic category per PDF (from its metadata, filename and first
  page) to group or filter by beside folders. Waiting on two choices: the
  category set, and which model may read first-page text.
- At phone width the toolbar wraps to three rows; it wants an overflow menu.
- PDF.js 3.11.174 is used with `isEvalSupported: false` (CVE-2024-4367); moving
  to PDF.js 4.x with SRI hashes is plan task R9.
