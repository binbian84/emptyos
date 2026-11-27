"""System app tests: PDF Reader — companion-note API (task R1) and the reader page (task R2).

Acceptance (from the approved plan, 2026-11-09 — `_plans/pdf-reader.md`):
  A1 every vault PDF is listed, at once                  → test_list_includes_a_pdf_added_a_moment_ago
  A2 a PDF with no annotations has no companion yet      → test_doc_before_any_annotation
  A3 the first annotation creates one companion note     → test_first_annotation_creates_companion
  A4 later annotations land in the same note             → test_second_annotation_reuses_companion
  A5 an edit through the API rewrites that bullet only   → test_update_rewrites_only_that_bullet
  A6 a hand edit in the note is what the reader shows    → test_hand_edit_in_note_wins
  A7 delete removes the bullet, nothing else             → test_delete_removes_only_that_bullet
  A8 a Library paper's note is its companion             → test_library_paper_note_is_companion
R2 — the reader page:
  B1 reading progress: per PDF, listed, refused when bogus → TestPdfReaderProgressAPI
  B2 home lists PDFs; the reader replaces it; home stays fresh → test_home_lists_pdf_and_hides_the_reader,
                                                            test_home_refreshes_continue_reading_and_back_is_real_back
  B3 continuous pages with selectable text                → test_text_is_selectable_on_every_page, test_fit_width_page_is_not_clipped
  B4 toolbar, buttons, page box, keys [ ] t, zoom         → test_toolbar_is_not_covered, test_page_buttons_keys_and_zoom,
                                                            test_page_box_ignores_junk
  B5 contents, thumbnails, search                         → test_contents_goes_to_the_chapter,
                                                            test_thumbnails_draw_and_navigate,
                                                            test_search_finds_text_on_a_later_page
  B6 resume where you stopped; links open the right page  → test_reopening_resumes_at_the_last_page,
                                                            test_annotation_link_opens_its_page,
                                                            test_page_link_still_shows_title_and_notes,
                                                            test_switching_pdfs_starts_the_new_one_clean
  B7 page colours persist                                 → test_page_colours_setting_is_read_back, test_page_colours_persist
R3 — highlighting:
  C1 select text → highlight: a bullet in the vault note, a box on the words, kept after reload
                                                          → test_drag_select_and_highlight_writes_the_note
  C2 keys u / n: underline; highlight + note and tags      → test_keys_underline_and_note
  C3 a selection over two pages makes one per page; a line → test_selection_across_pages,
     break in a quote stays a space                          test_quote_over_a_line_break_keeps_the_space
  C4 click a highlight: recolour; delete warns about sub-notes → test_click_highlight_recolour_and_delete
  C5 notebook in reading order; click goes to it           → test_notebook_order_and_go_to
  C6 a hand edit in the note shows on return               → test_hand_edit_shows_on_return
R10 — the home list by folder:
  D1 grouped by top folder, then the next, with counts     → test_home_groups_pdfs_by_folder
  D2 a folder's cards are drawn when it opens; the open    → test_home_groups_pdfs_by_folder,
     ones are remembered                                     test_open_folders_are_remembered
  D3 a search opens the folders that match, and only those → test_search_opens_only_matching_folders
  D4 a big folder shows 40, then "Show all" (with or      → test_a_big_folder_shows_all_on_request,
     without sub-folders); a too-wide search opens nothing   test_show_all_in_a_folder_with_no_sub_folders,
                                                            test_a_search_matching_too_many_opens_nothing
Security: test_pdfs_are_opened_with_eval_off (CVE-2024-4367)
Edge/regression (no AC): test_never_overwrites_an_existing_note, test_refuses_paths_outside_the_vault,
  test_refuses_bad_annotations, test_malformed_requests_are_errors_not_500s,
  test_unknown_annotation_is_an_error_and_changes_nothing
"""

from __future__ import annotations

import json
import time
from contextlib import contextmanager
from urllib.parse import quote, unquote

import pytest

from helpers import TEST_PREFIX, assert_ok, requires_app
from page_helpers import assert_no_js_errors

NOTES_DIR = "30_Resources/Reading"           # the app's default companion folder
PDF_DIR = "30_Resources/EmptyOS/pdf-reader-test"  # deliberately NOT the notes folder


def _pdf(pages: list[str], outline: tuple = (), size: int = 18) -> bytes:
    """A valid PDF: the text of each page (a "\\n" starts a new line), in
    Helvetica at ``size`` pt, plus an optional table of contents of (title,
    0-based page index). Built with exact xref offsets."""
    n = len(pages)
    # 1 catalog, 2 pages, 3 font, 4 outlines; then (page, content) pairs; then outline items
    page_obj = [5 + 2 * i for i in range(n)]
    item_obj = [5 + 2 * n + i for i in range(len(outline))]
    cat = b"<< /Type /Catalog /Pages 2 0 R" + (b" /Outlines 4 0 R /PageMode /UseOutlines" if outline else b"") + b" >>"
    objs = [
        cat,
        b"<< /Type /Pages /Kids [" + b" ".join(f"{o} 0 R".encode() for o in page_obj) + b"] /Count " + str(n).encode() + b" >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        (f"<< /Type /Outlines /First {item_obj[0]} 0 R /Last {item_obj[-1]} 0 R /Count {len(outline)} >>"
         if outline else "<< /Type /Outlines /Count 0 >>").encode(),
    ]
    for i, text in enumerate(pages):
        lead = size * 4 // 3  # line spacing: 24 pt at the default 18 pt
        stream = (f"BT /F1 {size} Tf 72 720 Td " + f" 0 -{lead} Td ".join(f"({line}) Tj" for line in text.split("\n"))
                  + " ET").encode()
        objs.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents "
                    + str(page_obj[i] + 1).encode() + b" 0 R /Resources << /Font << /F1 3 0 R >> >> >>")
        objs.append(b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream")
    for i, (title, pidx) in enumerate(outline):
        links = (f" /Prev {item_obj[i - 1]} 0 R" if i else "") + (f" /Next {item_obj[i + 1]} 0 R" if i + 1 < len(outline) else "")
        objs.append(f"<< /Title ({title}) /Parent 4 0 R /Dest [{page_obj[pidx]} 0 R /Fit]{links} >>".encode())
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def _tiny_pdf(text: str) -> bytes:
    return _pdf([text])


def _companion(http_client, rel) -> str:
    try:
        return http_client.get("/pdf-reader/api/doc", params={"path": rel}).json().get("companion") or ""
    except Exception:
        return ""


def _remove_note(daemon_vault, note):
    if note and TEST_PREFIX.lower() in note.lower():
        (daemon_vault / note).unlink(missing_ok=True)


@contextmanager
def _vault_pdf(daemon_vault, http_client, name: str, data: bytes):
    """A fresh PDF in the daemon's vault; removes it and its companion note
    after, whether or not the test got far."""
    rel = f"{PDF_DIR}/{TEST_PREFIX}{name}-{time.time_ns()}.pdf"
    path = daemon_vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    try:
        yield rel
    finally:
        _remove_note(daemon_vault, _companion(http_client, rel))
        path.unlink(missing_ok=True)
        try:
            path.parent.rmdir()  # only if empty; leaves nothing behind in a real vault
        except OSError:
            pass


@pytest.fixture
def fixture_pdf(daemon_vault, http_client):
    with _vault_pdf(daemon_vault, http_client, "reader", _tiny_pdf("Turning left needs a 6 second gap")) as rel:
        yield rel


def _add(http_client, rel, **body):
    payload = {"path": rel, "type": "hl", "page": 1, "quote": "Turning left needs a 6 second gap",
               "comment": "practise this", "tags": ["gaps"], "rects": [[0.1, 0.1, 0.5, 0.03]]}
    payload.update(body)
    data = assert_ok(http_client.post("/pdf-reader/api/annotations", json=payload))
    assert "error" not in data, data
    return data


def _doc(http_client, rel):
    data = assert_ok(http_client.get("/pdf-reader/api/doc", params={"path": rel}))
    assert "error" not in data, data
    return data


@pytest.mark.api
class TestPdfReaderAPI:
    def test_list_includes_a_pdf_added_a_moment_ago(self, http_client, daemon_vault, fixture_pdf):
        # warm whatever a cache would hold, then add a second PDF and list again
        assert_ok(http_client.get("/pdf-reader/api/pdfs"))
        second = fixture_pdf.replace(".pdf", "-b.pdf")
        (daemon_vault / second).write_bytes(_tiny_pdf("second"))
        try:
            paths = [p["path"] for p in assert_ok(http_client.get("/pdf-reader/api/pdfs"))["pdfs"]]
            assert fixture_pdf in paths and second in paths
        finally:
            (daemon_vault / second).unlink(missing_ok=True)

    def test_doc_before_any_annotation(self, http_client, fixture_pdf):
        data = _doc(http_client, fixture_pdf)
        assert (data["path"], data["companion"], data["annotations"]) == (fixture_pdf, "", [])

    def test_first_annotation_creates_companion(self, http_client, daemon_vault, fixture_pdf):
        data = _add(http_client, fixture_pdf)
        note = data["companion"]
        # named after the PDF, in the notes folder, so it keeps the test prefix
        assert note == f"{NOTES_DIR}/{fixture_pdf.rsplit('/', 1)[1][:-4]}.md"
        text = (daemon_vault / note).read_text(encoding="utf-8")
        assert "  - reading-note" in text
        assert f"source_pdf: {fixture_pdf}" in text
        ann = data["annotation"]
        assert ann["id"].startswith("h-") and ann["date"]
        line = [ln for ln in text.splitlines() if f"^{ann['id']}" in ln]
        assert len(line) == 1
        assert line[0].startswith('- 🟨 "Turning left needs a 6 second gap" — practise this · #gaps [p.1]')

    def test_second_annotation_reuses_companion(self, http_client, fixture_pdf):
        first = _add(http_client, fixture_pdf)
        second = _add(http_client, fixture_pdf, type="ul", quote="6 second", color="b")
        assert second["companion"] == first["companion"]
        assert [a["type"] for a in _doc(http_client, fixture_pdf)["annotations"]] == ["hl", "ul"]

    def test_update_rewrites_only_that_bullet(self, http_client, daemon_vault, fixture_pdf):
        a = _add(http_client, fixture_pdf)
        b = _add(http_client, fixture_pdf, quote="second one")
        note = daemon_vault / a["companion"]
        a_line = next(ln for ln in note.read_text(encoding="utf-8").splitlines() if f"^{a['annotation']['id']}" in ln)
        note.write_text(note.read_text(encoding="utf-8").replace(a_line, a_line + "\n    - my sub-note")
                        + "- my own line\n", encoding="utf-8")
        before = note.read_text(encoding="utf-8")
        r = assert_ok(http_client.patch(f"/pdf-reader/api/annotations/{a['annotation']['id']}",
                                        json={"path": fixture_pdf, "comment": "checked", "color": "g"}))
        assert "error" not in r, r
        after = note.read_text(encoding="utf-8")
        changed = [(x, y) for x, y in zip(before.splitlines(), after.splitlines()) if x != y]
        assert len(before.splitlines()) == len(after.splitlines())
        assert len(changed) == 1 and f"^{a['annotation']['id']}" in changed[0][1]
        by_id = {x["id"]: x for x in _doc(http_client, fixture_pdf)["annotations"]}
        assert by_id[a["annotation"]["id"]]["comment"] == "checked"
        assert by_id[a["annotation"]["id"]]["color"] == "g"
        assert by_id[a["annotation"]["id"]]["rects"] == [[0.1, 0.1, 0.5, 0.03]]
        assert by_id[b["annotation"]["id"]]["comment"] == "practise this"

    def test_hand_edit_in_note_wins(self, http_client, daemon_vault, fixture_pdf):
        data = _add(http_client, fixture_pdf)
        note = daemon_vault / data["companion"]
        note.write_text(note.read_text(encoding="utf-8").replace("practise this", "edited by hand"), encoding="utf-8")
        assert _doc(http_client, fixture_pdf)["annotations"][0]["comment"] == "edited by hand"

    def test_delete_removes_only_that_bullet(self, http_client, daemon_vault, fixture_pdf):
        a = _add(http_client, fixture_pdf)
        b = _add(http_client, fixture_pdf, quote="keep me")
        note = daemon_vault / a["companion"]
        note.write_text(note.read_text(encoding="utf-8") + "- my own line\n", encoding="utf-8")
        before = note.read_text(encoding="utf-8")
        r = assert_ok(http_client.delete(f"/pdf-reader/api/annotations/{a['annotation']['id']}",
                                         params={"path": fixture_pdf}))
        assert r == {"ok": True, "lines_removed": 1}
        after = note.read_text(encoding="utf-8")
        gone = [ln for ln in before.splitlines() if ln not in after.splitlines()]
        assert len(gone) == 1 and f"^{a['annotation']['id']}" in gone[0]
        assert f"^{b['annotation']['id']}" in after
        assert _companion(http_client, fixture_pdf) == a["companion"]  # frontmatter still finds it

    @requires_app("library")
    def test_library_paper_note_is_companion(self, http_client, daemon_vault, fixture_pdf):
        paper = assert_ok(http_client.post("/library/api/papers", json={"title": f"{TEST_PREFIX}Reader paper", "year": "2024"}))
        assert "error" not in paper, paper
        citekey, local_pdf = paper["citekey"], ""
        try:
            up = assert_ok(http_client.post(f"/library/api/papers/{citekey}/pdf",
                                            files={"file": ("x.pdf", (daemon_vault / fixture_pdf).read_bytes(), "application/pdf")}))
            assert "error" not in up, up
            local_pdf = up["local_pdf"]
            hl = assert_ok(http_client.post(f"/library/api/papers/{citekey}/highlight",
                                            json={"page": "1", "quote": "typed by hand"}))
            assert "error" not in hl, hl
            data = _add(http_client, local_pdf)
            assert not data["companion"].startswith(NOTES_DIR + "/"), data["companion"]
            assert data["companion"].endswith(f"/{citekey}.md")
            anns = _doc(http_client, local_pdf)["annotations"]
            legacy = [a for a in anns if a["legacy"]]
            assert [(a["quote"], a["page"]) for a in legacy] == [("typed by hand", 1)]
            assert any(not a["legacy"] and a["quote"] == "Turning left needs a 6 second gap" for a in anns)
            # editing the old Library bullet keeps its date
            r = assert_ok(http_client.patch(f"/pdf-reader/api/annotations/{legacy[0]['id']}",
                                            json={"path": local_pdf, "comment": "now edited"}))
            assert "error" not in r, r
            assert r["annotation"]["date"] == legacy[0]["date"] != ""
        finally:
            if local_pdf:  # a broken lookup would have made a reader note instead
                _remove_note(daemon_vault, _companion(http_client, local_pdf))
            http_client.delete(f"/library/api/papers/{citekey}")

    def test_a_bullet_with_no_quote_can_still_be_edited(self, http_client, daemon_vault, fixture_pdf):
        # an old Library line typed with a page but no quote
        note = daemon_vault / _add(http_client, fixture_pdf)["companion"]
        note.write_text(note.read_text(encoding="utf-8").rstrip("\n") + "\n- p.1 — a typed note (2026-01-02)\n",
                        encoding="utf-8")
        old = next(a for a in _doc(http_client, fixture_pdf)["annotations"] if a["legacy"])
        assert (old["quote"], old["rects"]) == ("", [])
        r = assert_ok(http_client.patch(f"/pdf-reader/api/annotations/{old['id']}",
                                        json={"path": fixture_pdf, "comment": "now edited"}))
        assert "error" not in r, r
        assert "now edited" in note.read_text(encoding="utf-8")
        # ...but an edit that itself empties a highlight is still refused
        fresh = next(a for a in _doc(http_client, fixture_pdf)["annotations"] if not a["legacy"] and a["quote"])
        r = assert_ok(http_client.patch(f"/pdf-reader/api/annotations/{fresh['id']}",
                                        json={"path": fixture_pdf, "quote": "", "rects": []}))
        assert r.get("error") == "a highlight needs a quote or a selection", r

    def test_never_overwrites_an_existing_note(self, http_client, daemon_vault, fixture_pdf):
        stem = fixture_pdf.rsplit("/", 1)[1][:-4]
        mine = daemon_vault / NOTES_DIR / f"{stem.lower()}.md"  # same name, other case
        mine.parent.mkdir(parents=True, exist_ok=True)
        mine.write_text("my own note\n", encoding="utf-8")
        try:
            data = _add(http_client, fixture_pdf)
            assert data["companion"] == f"{NOTES_DIR}/{stem} (2).md"
            assert mine.read_text(encoding="utf-8") == "my own note\n"
        finally:
            mine.unlink(missing_ok=True)

    def test_refuses_paths_outside_the_vault(self, http_client, daemon_vault):
        # real PDFs outside the vault, so only the containment check can refuse them
        outside = daemon_vault.parent / f"{TEST_PREFIX}outside-{time.time_ns()}.pdf"
        outside.write_bytes(_tiny_pdf("outside"))
        try:
            for raw in (f"../{outside.name}", str(outside), outside.as_posix()):
                data = assert_ok(http_client.get("/pdf-reader/api/doc", params={"path": raw}))
                assert data.get("error") == "path outside the vault", (raw, data)
            # absolute paths are refused alike on every OS: a Linux path once
            # had its "/" stripped and was read as vault-relative
            for raw in ("/home/runner/x.pdf", "\\\\server\\share\\x.pdf", "C:/x.pdf", "c:\\x.pdf"):
                data = assert_ok(http_client.get("/pdf-reader/api/doc", params={"path": raw}))
                assert data.get("error") == "path outside the vault", (raw, data)
            data = assert_ok(http_client.post("/pdf-reader/api/annotations",
                                              json={"path": f"../{outside.name}", "quote": "q", "page": 1}))
            assert data.get("error") == "path outside the vault", data
        finally:
            outside.unlink(missing_ok=True)
        for raw, why in (("C:/Windows/win.ini", "not a PDF"), ("notes/readme.md", "not a PDF"),
                         ("", "path required"), ("30_Resources/no-such.pdf", "no such PDF")):
            data = assert_ok(http_client.get("/pdf-reader/api/doc", params={"path": raw}))
            assert data.get("error") == why, (raw, data)

    def test_refuses_bad_annotations(self, http_client, fixture_pdf):
        bad = [
            {"type": "zz"}, {"page": 0}, {"page": 1.5}, {"color": "purple"}, {"color": ["y"]},
            {"rects": [[0.1, 0.2, 3.0, 0.1]]}, {"rects": [[0.1, 0.2]]}, {"rects": [[True, 0, 0, 0]]},
            {"type": "ink", "strokes": []}, {"type": "ink", "strokes": [[]]},
            {"type": "ink", "strokes": [[[0.1, 0.1]]] + [[]] * 5000},
            {"quote": "", "rects": []}, {"quote": None},
            {"tags": [1, 2]}, {"tags": ["t"] * 50}, {"offsets": [-1, 2]},
        ]
        for patch in bad:
            payload = {"path": fixture_pdf, "type": "hl", "page": 1, "quote": "q", **patch}
            data = assert_ok(http_client.post("/pdf-reader/api/annotations", json=payload))
            assert "error" in data, patch
        assert _doc(http_client, fixture_pdf)["companion"] == ""  # no empty note left behind

    def test_malformed_requests_are_errors_not_500s(self, http_client, fixture_pdf):
        hdr = {"Content-Type": "application/json"}
        for raw in ("[1]", '"x"', "null", "{not json", "", '{"path": 123}',
                    '{"path": "%s", "quote": "q", "page": Infinity}' % fixture_pdf,
                    '{"path": "%s", "quote": "q", "offsets": [Infinity]}' % fixture_pdf,
                    '{"path": "%s", "quote": "q", "rects": [[1%s, 0, 0, 0]]}' % (fixture_pdf, "0" * 400)):
            r = http_client.post("/pdf-reader/api/annotations", content=raw, headers=hdr)
            assert r.status_code == 200 and "error" in r.json(), (raw[:60], r.status_code, r.text[:200])

    def test_unknown_annotation_is_an_error_and_changes_nothing(self, http_client, daemon_vault, fixture_pdf):
        a = _add(http_client, fixture_pdf)
        before = (daemon_vault / a["companion"]).read_text(encoding="utf-8")
        r = assert_ok(http_client.patch("/pdf-reader/api/annotations/h-nope", json={"path": fixture_pdf, "comment": "x"}))
        assert r.get("error") == "no such annotation"
        r = assert_ok(http_client.delete("/pdf-reader/api/annotations/h-nope", params={"path": fixture_pdf}))
        assert r.get("error") == "no such annotation"
        assert (daemon_vault / a["companion"]).read_text(encoding="utf-8") == before




# ── R2: reading progress + the reader page ─────────────────────────────────

THREE_PAGES = ["alpha page one", "beta page two safe gap", "gamma page three"]
TOC = (("Chapter A", 0), ("Chapter C", 2))
PDFJS_PROBE = "https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/pdf.min.js"


@pytest.fixture
def book_pdf(daemon_vault, http_client):
    """A 3-page PDF with a table of contents."""
    with _vault_pdf(daemon_vault, http_client, "book", _pdf(THREE_PAGES, TOC)) as rel:
        yield rel


@pytest.fixture
def other_pdf(daemon_vault, http_client):
    with _vault_pdf(daemon_vault, http_client, "other", _pdf(["one", "two", "three", "four"])) as rel:
        yield rel


@pytest.fixture(scope="session")
def pdfjs_reachable():
    """The page loads PDF.js from cdnjs; offline, every reader test would time
    out and read as an app bug. Skip with the real reason instead."""
    import httpx
    try:
        ok = httpx.head(PDFJS_PROBE, timeout=5, follow_redirects=True).status_code == 200
    except httpx.HTTPError:
        ok = False
    if not ok:
        pytest.skip("cdnjs (PDF.js) is not reachable from this machine")


@pytest.fixture
def theme_setting(http_client):
    """Restore pdf-reader.page_theme to exactly what was stored (unset stays
    unset), so a test never leaves the user's choice changed."""
    raw = assert_ok(http_client.get("/settings/api/get", params={"key": "pdf-reader.page_theme"}))["value"]
    try:
        yield raw
    finally:
        r = assert_ok(http_client.post("/settings/api/set", json={"key": "pdf-reader.page_theme", "value": raw}))
        assert "error" not in r, r


def _poll(fn, want, timeout=10.0):
    deadline, got = time.time() + timeout, None
    while time.time() < deadline:
        got = fn()
        if got == want:
            return got
        time.sleep(0.25)
    raise AssertionError(f"waited for {want!r}, last saw {got!r}")


def _progress(http_client, rel):
    p = assert_ok(http_client.get("/pdf-reader/api/progress", params={"path": rel}))["progress"]
    return p and p["page"]


@pytest.mark.api
class TestPdfReaderProgressAPI:
    def test_progress_is_kept_per_pdf_and_listed(self, http_client, book_pdf, other_pdf):
        assert _progress(http_client, book_pdf) is None
        for rel, page, pages in ((book_pdf, 2, 3), (other_pdf, 4, 4)):
            r = assert_ok(http_client.post("/pdf-reader/api/progress", json={"path": rel, "page": page, "pages": pages}))
            assert r.get("ok"), r
        assert (_progress(http_client, book_pdf), _progress(http_client, other_pdf)) == (2, 4)
        rows = {p["path"]: p for p in assert_ok(http_client.get("/pdf-reader/api/pdfs"))["pdfs"]}
        assert (rows[book_pdf]["progress"]["page"], rows[book_pdf]["progress"]["pages"]) == (2, 3)
        assert rows[other_pdf]["progress"]["page"] == 4

    def test_progress_refuses_bad_pages_and_paths(self, http_client, book_pdf):
        for body in ({"page": 0, "pages": 3}, {"page": 4, "pages": 3}, {"page": "2", "pages": 3},
                     {"page": True, "pages": 3}, {"page": 2}, {}):
            r = assert_ok(http_client.post("/pdf-reader/api/progress", json={"path": book_pdf, **body}))
            assert "error" in r, body
        for path in ("30_Resources/no-such.pdf", "../outside.pdf", "notes/x.md"):
            r = assert_ok(http_client.post("/pdf-reader/api/progress", json={"path": path, "page": 1, "pages": 1}))
            assert "error" in r, path
        assert _progress(http_client, book_pdf) is None

    def test_page_colours_setting_is_read_back(self, http_client, theme_setting):
        for value in ("sepia", "dark", "light"):
            assert "error" not in assert_ok(http_client.post("/settings/api/set", json={"key": "pdf-reader.page_theme", "value": value}))
            assert assert_ok(http_client.get("/pdf-reader/api/prefs"))["page_theme"] == value
        assert assert_ok(http_client.get("/pdf-reader/api/prefs"))["default_color"] in ("y", "g", "b", "p", "r", "o")


def _open(page, base_url, rel, extra=""):
    page.goto(f"{base_url}/pdf-reader/?path={quote(rel)}{extra}", wait_until="domcontentloaded")
    page.wait_for_selector(".pdfViewer .page .textLayer span", timeout=20000)
    page.wait_for_function("PDFR._state.pages > 0")
    return page


def _at(page, n, timeout=10000):
    """The VIEWER is on page n — not merely the page's own variable."""
    page.wait_for_function(
        f"PDFR._state.viewer.currentPageNumber === {n} && PDFR._state.page === {n} "
        f"&& document.getElementById('pr-page').value === '{n}'", timeout=timeout)


@pytest.mark.interactive
@pytest.mark.usefixtures("pdfjs_reachable")
class TestPdfReaderUI:
    def test_home_lists_pdf_and_hides_the_reader(self, page, base_url, book_pdf, page_errors):
        page.goto(f"{base_url}/pdf-reader/", wait_until="domcontentloaded")
        page.fill("#pr-q", book_pdf.rsplit("/", 1)[1][:-4])
        page.wait_for_selector("#pr-all .eos-entity-card", timeout=10000)
        assert page.locator("#pr-all .eos-entity-card").count() == 1
        # a `display` rule must not defeat [hidden] — the reader stays out of the way
        assert page.evaluate("getComputedStyle(document.getElementById('pr-reader')).display") == "none"
        page.click("#pr-all .eos-entity-card")
        page.wait_for_selector(".pdfViewer .page .textLayer span", timeout=20000)
        assert page.evaluate("getComputedStyle(document.getElementById('pr-home')).display") == "none"
        assert_no_js_errors(page_errors)

    def test_text_is_selectable_on_every_page(self, page, base_url, book_pdf, page_errors):
        _open(page, base_url, book_pdf)
        for n, text in enumerate(THREE_PAGES, 1):
            page.evaluate(f"PDFR._state.viewer.currentPageNumber = {n}")
            sel = f".pdfViewer .page[data-page-number='{n}'] .textLayer span"
            page.wait_for_selector(sel, timeout=10000)
            got = page.evaluate(f"""() => {{ const layer = document.querySelector(".pdfViewer .page[data-page-number='{n}'] .textLayer");
                const r = document.createRange(); r.selectNodeContents(layer);
                const s = getSelection(); s.removeAllRanges(); s.addRange(r); return s.toString(); }}""")
            assert text in got, (n, got)
            assert page.evaluate(f"getComputedStyle(document.querySelector(\"{sel}\")).userSelect") != "none"
        assert_no_js_errors(page_errors)

    def test_fit_width_page_is_not_clipped(self, page, base_url, book_pdf):
        # theme.css caps any `.page` at 900px, which is PDF.js's class too;
        # at full width the canvas must still fit inside its page box
        page.set_viewport_size({"width": 1600, "height": 900})
        _open(page, base_url, book_pdf)
        page.click("#pr-fit")
        page.wait_for_function("PDFR._state.viewer.currentScaleValue === 'page-width'")
        page.wait_for_function("""() => { const p = document.querySelector('.pdfViewer .page');
            const c = p && p.querySelector('canvas'); return !!c && c.offsetWidth > 900; }""", timeout=10000)
        box, canvas = page.evaluate("""() => { const p = document.querySelector('.pdfViewer .page');
            return [p.offsetWidth, p.querySelector('canvas').offsetWidth]; }""")
        assert box + 2 >= canvas, (box, canvas)  # 2px = rounding; the clip bug was 900 vs 1300+

    def test_toolbar_is_not_covered(self, page, base_url, book_pdf):
        _open(page, base_url, book_pdf)
        # left, middle and right of the toolbar: whatever is on top must be the toolbar
        covered = page.evaluate("""() => { const b = document.querySelector('.pr-bar').getBoundingClientRect();
            return [0.03, 0.5, 0.97].map(f => { const el = document.elementFromPoint(b.left + b.width * f, b.top + b.height / 2);
                return !!el && !!el.closest('.pr-bar'); }); }""")
        assert covered == [True, True, True]

    def test_page_buttons_keys_and_zoom(self, page, base_url, book_pdf):
        _open(page, base_url, book_pdf)
        page.click("#pr-next")
        _at(page, 2)
        page.click("#pr-container")
        page.keyboard.press("]")
        _at(page, 3)
        page.keyboard.press("[")
        _at(page, 2)
        page.click("#pr-prev")
        _at(page, 1)
        before = page.evaluate("PDFR._state.viewer.currentScale")
        page.click("#pr-zoom-in")
        page.wait_for_function(f"PDFR._state.viewer.currentScale > {before} * 1.05")
        page.keyboard.press("t")
        assert page.evaluate("document.getElementById('pr-reader').classList.contains('pr-side-hidden')")

    def test_page_box_ignores_junk(self, page, base_url, book_pdf):
        _open(page, base_url, book_pdf)
        page.fill("#pr-page", "3")
        page.press("#pr-page", "Enter")
        _at(page, 3)
        # a number field will not take letters at all; these are what it does take
        for junk in ("", "99", "0", "1.5", "-2"):
            page.fill("#pr-page", junk)
            page.press("#pr-page", "Enter")
            _at(page, 3)

    def test_contents_goes_to_the_chapter(self, page, base_url, book_pdf):
        _open(page, base_url, book_pdf)
        page.wait_for_selector("#pr-toc .pr-toc-item")
        assert page.locator("#pr-toc .pr-toc-item").all_inner_texts() == ["Chapter A", "Chapter C"]
        page.click("#pr-toc .pr-toc-item >> text=Chapter C")
        _at(page, 3)

    def test_thumbnails_draw_and_navigate(self, page, base_url, book_pdf):
        _open(page, base_url, book_pdf)
        page.click(".pr-tabs [data-tab='thumbs']")
        page.wait_for_selector("#pr-thumbs .pr-thumb[data-page='1'] canvas", timeout=10000)
        # drawn, not just created: the page's text leaves dark pixels on white
        dark = page.evaluate("""() => { const c = document.querySelector("#pr-thumbs .pr-thumb[data-page='1'] canvas");
            const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
            let n = 0; for (let i = 0; i < d.length; i += 4) if (d[i + 3] > 0 && d[i] < 128) n++; return n; }""")
        assert dark > 0
        page.click("#pr-thumbs .pr-thumb[data-page='2']")
        _at(page, 2)

    def test_search_finds_text_on_a_later_page(self, page, base_url, book_pdf):
        _open(page, base_url, book_pdf)
        page.click(".pr-tabs [data-tab='find']")
        page.fill("#pr-find-q", "safe gap")
        page.wait_for_function("document.getElementById('pr-find-count').textContent === '1 of 1'", timeout=10000)
        _at(page, 2)
        page.fill("#pr-find-q", "")
        page.wait_for_function("document.querySelectorAll('.textLayer .highlight').length === 0")

    def test_reopening_resumes_at_the_last_page(self, page, base_url, book_pdf, http_client, browser, browser_context_args):
        _open(page, base_url, book_pdf, "&page=3")
        _at(page, 3)
        assert "page=" not in page.url  # one-shot: a refresh resumes from the saved place
        _poll(lambda: _progress(http_client, book_pdf), 3)
        # a fresh browser context: the position must come from the server
        ctx = browser.new_context(**browser_context_args)
        try:
            fresh = ctx.new_page()
            _open(fresh, base_url, book_pdf)
            _at(fresh, 3, timeout=20000)
        finally:
            ctx.close()

    def test_annotation_link_opens_its_page(self, page, base_url, book_pdf, http_client):
        _add(http_client, book_pdf, page=1, quote="alpha page one")
        ann = _add(http_client, book_pdf, page=3, quote="gamma page three")["annotation"]
        _open(page, base_url, book_pdf, f"&a={ann['id']}")
        _at(page, 3, timeout=20000)

    def test_page_link_still_shows_title_and_notes(self, page, base_url, book_pdf, http_client):
        _add(http_client, book_pdf, page=2, quote="beta page two")
        _open(page, base_url, book_pdf, "&page=2")
        _at(page, 2)
        page.wait_for_selector("#pr-notes:not([hidden]) .eos-note-link", timeout=5000)

    def test_switching_pdfs_starts_the_new_one_clean(self, page, base_url, book_pdf, other_pdf, http_client):
        _open(page, base_url, book_pdf, "&page=3")
        _at(page, 3)
        page.click("#pr-back")
        page.wait_for_selector("#pr-home:not([hidden])")
        page.evaluate(f"PDFR.open({json.dumps(other_pdf)})")
        page.wait_for_function(f"PDFR._state.path === {json.dumps(other_pdf)} && PDFR._state.pages === 4", timeout=20000)
        _at(page, 1)
        assert page.inner_text("#pr-pages") == "/ 4"
        page.click("#pr-container")
        page.keyboard.press("]")
        _at(page, 2)
        # the first PDF kept its place; the second was never given the first one's
        _poll(lambda: _progress(http_client, book_pdf), 3)
        _poll(lambda: _progress(http_client, other_pdf), 2)

    def test_pdfs_are_opened_with_eval_off(self, page, base_url, book_pdf, other_pdf):
        # CVE-2024-4367: in this PDF.js version a crafted font runs script in
        # the page unless isEvalSupported is false. Watch the real call.
        _open(page, base_url, book_pdf)
        # pdfjsLib's exports are getter-only, so wrap the namespace, not the function
        page.evaluate("""() => {
            const real = window.pdfjsLib;
            window.__opened = [];
            window.pdfjsLib = new Proxy(real, {get(t, k) {
                if (k !== "getDocument") return t[k];
                return function (src) { window.__opened.push(src); return t.getDocument(src); };
            }});
        }""")
        page.evaluate(f"PDFR.open({json.dumps(other_pdf)})")
        page.wait_for_function("PDFR._state.pages === 4", timeout=20000)
        opened = page.evaluate("window.__opened.map(s => [s.url, s.isEvalSupported])")
        assert len(opened) == 1 and other_pdf.split("/")[-1] in unquote(opened[0][0]), opened
        assert opened[0][1] is False, opened

    def test_home_refreshes_continue_reading_and_back_is_real_back(self, page, base_url, book_pdf, http_client):
        page.goto(f"{base_url}/pdf-reader/", wait_until="domcontentloaded")
        page.wait_for_selector("#pr-all .pr-group", timeout=10000)  # the list has loaded
        length = page.evaluate("history.length")
        page.evaluate(f"PDFR.open({json.dumps(book_pdf)})")
        page.wait_for_function("PDFR._state.pages === 3", timeout=20000)
        page.click("#pr-next")
        _at(page, 2)
        _poll(lambda: _progress(http_client, book_pdf), 2)
        page.click("#pr-back")
        page.wait_for_selector("#pr-home:not([hidden])")
        assert page.evaluate("history.length") == length + 1  # back, not another push
        name = book_pdf.rsplit("/", 1)[1][:-4]
        page.wait_for_function(f"document.getElementById('pr-continue').innerText.includes({json.dumps(name)})", timeout=10000)

    def test_back_right_after_a_page_turn_lists_the_new_page(self, page, base_url, book_pdf):
        # Back before the delayed save fires: the home list must wait for the
        # final save, not race it and show the page from before. The save is
        # held for a moment so the list request would win the race every time.
        def hold_saves(route):
            if route.request.method == "POST":
                time.sleep(1.5)
            route.continue_()
        page.route("**/pdf-reader/api/progress", hold_saves)
        page.goto(f"{base_url}/pdf-reader/", wait_until="domcontentloaded")
        page.wait_for_selector("#pr-all .pr-group", timeout=10000)  # the list has loaded
        page.evaluate(f"PDFR.open({json.dumps(book_pdf)})")
        page.wait_for_function("PDFR._state.pages === 3", timeout=20000)
        page.click("#pr-next")
        _at(page, 2)
        page.click("#pr-back")
        page.wait_for_selector("#pr-home:not([hidden])")
        page.wait_for_function("document.getElementById('pr-continue').innerText.includes('p. 2 of 3')", timeout=8000)
        # and the card's bar is drawn at two thirds, by the shared bar component
        assert page.eval_on_selector("#pr-continue .eos-bar-fill", "e => e.style.width") == "66.7%"

    def test_full_screen_keeps_settings_and_messages_visible(self, page, base_url, book_pdf):
        _open(page, base_url, book_pdf)
        page.click("#pr-full")
        page.wait_for_function("!!document.fullscreenElement", timeout=5000)
        # the whole page is full screen, so panels and toasts mounted on <body>
        # are drawn too — and the reader, not the nav, is what fills the top
        assert page.evaluate("document.fullscreenElement === document.documentElement")
        assert page.evaluate("document.getElementById('pr-reader').contains(document.elementFromPoint(innerWidth / 2, 5))")
        page.click("#pr-settings")
        page.wait_for_selector("#pr-settings-panel", state="visible")
        # drawn on top once it has slid in (outside the full-screen element it never is)
        page.wait_for_function("""() => {
            const p = document.getElementById('pr-settings-panel').getBoundingClientRect();
            return document.getElementById('pr-settings-panel').contains(
                document.elementFromPoint(p.left + p.width / 2, p.top + p.height / 2));
        }""", timeout=3000)
        page.keyboard.press("Escape")
        page.evaluate("document.fullscreenElement && document.exitFullscreen()")

    def test_page_colours_persist(self, page, base_url, book_pdf, http_client, theme_setting):
        assert "error" not in assert_ok(http_client.post("/settings/api/set", json={"key": "pdf-reader.page_theme", "value": "light"}))
        _open(page, base_url, book_pdf)
        page.click("#pr-theme")
        assert page.inner_text("#pr-theme") == "Sepia"
        # saved to the setting the page reads back — not just a class flipped here
        _poll(lambda: assert_ok(http_client.get("/pdf-reader/api/prefs"))["page_theme"], "sepia")
        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector(".pdfViewer .page canvas", timeout=20000)
        assert page.evaluate("document.getElementById('pr-reader').classList.contains('pr-theme-sepia')")
        assert "sepia" in page.evaluate("getComputedStyle(document.querySelector('.pdfViewer .page canvas')).filter")


# ── R3: highlighting ───────────────────────────────────────────────────────

def _note_text(daemon_vault, http_client, rel):
    note = _companion(http_client, rel)
    return (daemon_vault / note).read_text(encoding="utf-8") if note else ""


def _span(page, page_no, text):
    # PDF.js draws a page's text only once the page is near the view
    page.evaluate("n => PDFR._state.viewer.scrollPageIntoView({pageNumber: n})", page_no)
    span = page.locator(f'.page[data-page-number="{page_no}"] .textLayer span', has_text=text).first
    span.wait_for(timeout=10000)
    span.scroll_into_view_if_needed()
    return span


def _drag_select(page, page_no, text):
    """Select a text-layer span with a real mouse drag, as a reader would."""
    box = _span(page, page_no, text).bounding_box()
    y = box["y"] + box["height"] / 2
    page.mouse.move(box["x"] + 1, y)
    page.mouse.down()
    page.mouse.move(box["x"] + box["width"] - 1, y, steps=6)
    page.mouse.up()
    page.wait_for_selector("#pr-pop:not([hidden]) .pr-swatch", timeout=5000)
    return box


def _click_on_page(page, page_no, fx, fy):
    box = page.locator(f'.page[data-page-number="{page_no}"]').bounding_box()
    page.mouse.click(box["x"] + fx * box["width"], box["y"] + fy * box["height"])


def _show_notebook(page):
    if page.evaluate("document.getElementById('pr-reader').classList.contains('pr-nb-hidden')"):
        page.click("#pr-nb-toggle")
    page.wait_for_selector("#pr-nb", state="visible")


@pytest.mark.interactive
@pytest.mark.usefixtures("pdfjs_reachable")
class TestPdfReaderHighlightUI:
    def test_drag_select_and_highlight_writes_the_note(self, page, base_url, book_pdf, http_client, daemon_vault, page_errors):
        _open(page, base_url, book_pdf)
        span = _drag_select(page, 2, "beta page two")
        page.click('#pr-pop [aria-label="Highlight green"]')
        # the vault note holds it: green marker, the quote, a link back, its boxes
        _poll(lambda: "🟩" in _note_text(daemon_vault, http_client, book_pdf), True)
        line = next(l for l in _note_text(daemon_vault, http_client, book_pdf).splitlines() if "🟩" in l)
        assert "page two safe" in line and "p.2](/pdf-reader/?path=" in line and '"r":[[' in line, line
        # drawn on the words that were selected, not somewhere else on the page
        mark = page.locator('.page[data-page-number="2"] .pr-mark.pr-hl.pr-c-g').first
        mark.wait_for(state="attached", timeout=5000)
        m = mark.bounding_box()
        assert span["y"] <= m["y"] + m["height"] / 2 <= span["y"] + span["height"], (m, span)
        overlap = min(m["x"] + m["width"], span["x"] + span["width"]) - max(m["x"], span["x"])
        assert overlap >= 0.8 * span["width"], (m, span)
        assert page.is_hidden("#pr-pop")
        # still there after a reload, on the page and in the notebook
        _open(page, base_url, book_pdf)
        page.wait_for_selector('.page[data-page-number="2"] .pr-mark.pr-c-g', state="attached", timeout=10000)
        _show_notebook(page)
        assert "page two safe" in page.inner_text("#pr-nb-list")
        assert_no_js_errors(page_errors)

    def test_keys_underline_and_note(self, page, base_url, book_pdf, http_client, daemon_vault):
        _open(page, base_url, book_pdf)
        _drag_select(page, 1, "alpha page one")
        page.keyboard.press("u")
        _poll(lambda: "〰️" in _note_text(daemon_vault, http_client, book_pdf), True)
        page.wait_for_selector('.page[data-page-number="1"] .pr-mark.pr-ul', state="attached", timeout=5000)
        _drag_select(page, 3, "gamma page three")
        page.keyboard.press("n")
        page.fill("#eos-form-comment", "wait for the gap")
        page.fill("#eos-form-tags", "#gaps, turns")
        page.click("button:has-text('Save to note')")
        _poll(lambda: "wait for the gap" in _note_text(daemon_vault, http_client, book_pdf), True)
        anns = {a["page"]: a for a in _doc(http_client, book_pdf)["annotations"]}
        assert (anns[1]["type"], anns[3]["type"]) == ("ul", "hl")
        assert anns[3]["comment"] == "wait for the gap" and anns[3]["tags"] == ["gaps", "turns"]
        _show_notebook(page)
        page.wait_for_function("document.getElementById('pr-nb-list').innerText.includes('wait for the gap')")
        assert "#gaps #turns" in page.inner_text("#pr-nb-list")

    def test_selection_across_pages(self, page, base_url, book_pdf, http_client):
        _open(page, base_url, book_pdf)
        page.wait_for_selector('.page[data-page-number="2"] .textLayer span', state="attached", timeout=10000)
        page.evaluate("""() => {
            const a = document.querySelector('.page[data-page-number="1"] .textLayer span').firstChild;
            const b = document.querySelector('.page[data-page-number="2"] .textLayer span').firstChild;
            const r = document.createRange();
            r.setStart(a, a.data.indexOf("page one")); r.setEnd(b, b.data.indexOf(" page two"));
            getSelection().removeAllRanges(); getSelection().addRange(r);
        }""")
        page.keyboard.press("h")
        _poll(lambda: len(_doc(http_client, book_pdf)["annotations"]), 2)
        anns = sorted(_doc(http_client, book_pdf)["annotations"], key=lambda a: a["page"])
        assert [(a["page"], a["quote"]) for a in anns] == [(1, "page one"), (2, "beta")], anns
        assert all(a["rects"] for a in anns)
        # character offsets into each page's text: "alpha page one"[6:14], "beta..."[0:4]
        assert [a["offsets"] for a in anns] == [[6, 14], [0, 4]], anns

    def test_quote_over_a_line_break_keeps_the_space(self, page, base_url, http_client, daemon_vault):
        data = _pdf(["first line ends here\nsecond line starts"])
        with _vault_pdf(daemon_vault, http_client, "lines", data) as rel:
            _open(page, base_url, rel)
            page.wait_for_selector('.page[data-page-number="1"] .textLayer br', state="attached")
            page.evaluate("""() => {
                const spans = document.querySelectorAll('.page[data-page-number="1"] .textLayer span');
                const r = document.createRange();
                r.setStart(spans[0].firstChild, 0);
                const last = spans[spans.length - 1].firstChild;
                r.setEnd(last, last.data.length);
                getSelection().removeAllRanges(); getSelection().addRange(r);
            }""")
            page.keyboard.press("h")
            _poll(lambda: len(_doc(http_client, rel)["annotations"]), 1)
            ann = _doc(http_client, rel)["annotations"][0]
            assert ann["quote"] == "first line ends here second line starts", ann
            assert len(ann["rects"]) == 2, ann  # one box per line

    def test_click_highlight_recolour_and_delete(self, page, base_url, book_pdf, http_client, daemon_vault):
        ann = _add(http_client, book_pdf, page=1, quote="alpha page one", color="y")
        note = daemon_vault / ann["companion"]
        lines = note.read_text(encoding="utf-8").split("\n")
        i = next(n for n, l in enumerate(lines) if ann["annotation"]["id"] in l)
        lines.insert(i + 1, "  - my own sub-note")
        note.write_text("\n".join(lines), encoding="utf-8")
        _open(page, base_url, book_pdf)
        page.wait_for_selector('.page[data-page-number="1"] .pr-mark.pr-c-y', state="attached", timeout=10000)
        _click_on_page(page, 1, 0.35, 0.115)  # inside the box [0.1, 0.1, 0.5, 0.03]
        page.click('#pr-pop [aria-label="Make it blue"]')
        _poll(lambda: _doc(http_client, book_pdf)["annotations"][0]["color"], "b")
        assert "🟦" in note.read_text(encoding="utf-8")
        page.wait_for_selector('.page[data-page-number="1"] .pr-mark.pr-c-b', state="attached", timeout=5000)
        # delete: the dialog says the sub-note goes too; cancel keeps everything
        _click_on_page(page, 1, 0.35, 0.115)
        page.click('#pr-pop button[data-act="del"]')
        page.wait_for_selector("#eos-confirm-no")
        assert "1 indented line" in page.inner_text(".eos-modal")
        page.click("#eos-confirm-no")
        assert len(_doc(http_client, book_pdf)["annotations"]) == 1
        _click_on_page(page, 1, 0.35, 0.115)
        page.click('#pr-pop button[data-act="del"]')
        page.click("#eos-confirm-yes")
        _poll(lambda: len(_doc(http_client, book_pdf)["annotations"]), 0)
        assert "my own sub-note" not in note.read_text(encoding="utf-8")
        page.wait_for_function("!document.querySelector('.pr-mark')", timeout=5000)

    def test_notebook_order_and_go_to(self, page, base_url, book_pdf, http_client):
        # near the bottom of its page, so landing on the page top is not enough
        late = _add(http_client, book_pdf, page=3, quote="gamma page three", rects=[[0.1, 0.93, 0.4, 0.03]])["annotation"]
        early = _add(http_client, book_pdf, page=1, quote="alpha page one")["annotation"]
        _open(page, base_url, book_pdf, "&page=1")
        _show_notebook(page)
        page.wait_for_selector("#pr-nb-list .pr-nb-item")
        assert page.eval_on_selector_all("#pr-nb-list .pr-nb-item", "els => els.map(e => e.dataset.id)") == [early["id"], late["id"]]
        page.click(f'#pr-nb-list .pr-nb-item[data-id="{late["id"]}"] .pr-nb-go')
        _at(page, 3)
        page.wait_for_selector('.page[data-page-number="3"] .pr-mark.pr-flash', state="attached", timeout=5000)
        # scrolled to the highlight itself (near the bottom of page 3), not just to its page
        assert page.evaluate("""() => {
            const m = document.querySelector('.pr-mark.pr-flash').getBoundingClientRect();
            const c = document.getElementById('pr-container').getBoundingClientRect();
            return m.top >= c.top && m.bottom <= c.bottom;
        }""")
        # and the outline goes away again
        page.wait_for_function("!document.querySelector('.pr-mark.pr-flash')", timeout=5000)

    def test_hand_edit_shows_on_return(self, page, base_url, book_pdf, http_client, daemon_vault):
        ann = _add(http_client, book_pdf, page=1, quote="alpha page one", comment="practise this")
        _open(page, base_url, book_pdf)
        _show_notebook(page)
        page.wait_for_function("document.getElementById('pr-nb-list').innerText.includes('practise this')")
        note = daemon_vault / ann["companion"]
        note.write_text(note.read_text(encoding="utf-8").replace("practise this", "check the mirrors"), encoding="utf-8")
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        page.wait_for_function("document.getElementById('pr-nb-list').innerText.includes('check the mirrors')", timeout=10000)

    def test_a_re_read_does_not_paint_over_a_new_highlight(self, page, base_url, book_pdf, http_client):
        _open(page, base_url, book_pdf)
        # the next note re-read reaches the server at once, but its answer
        # lands 2 s later, after the new highlight is saved: a stale read
        page.evaluate("""() => {
            const f = window.fetch;
            window.fetch = function (u, o) {
                const p = f(u, o);
                return String(u).includes('/api/doc')
                    ? p.then(r => new Promise(res => setTimeout(() => res(r), 2000))) : p;
            };
        }""")
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")  # re-read starts
        _drag_select(page, 1, "alpha page one")
        page.click('#pr-pop [aria-label="Highlight purple"]')                 # saved meanwhile
        _poll(lambda: len(_doc(http_client, book_pdf)["annotations"]), 1)
        page.wait_for_timeout(2500)                                           # the old read lands
        assert page.locator(".pr-mark.pr-c-p").count() > 0

    def test_an_edit_still_saves_after_moving_to_another_pdf(self, page, base_url, book_pdf, other_pdf, http_client):
        ann = _add(http_client, book_pdf, page=1, quote="alpha page one", comment="")["annotation"]
        _open(page, base_url, book_pdf)
        _show_notebook(page)
        page.click(f'#pr-nb-list .pr-nb-item[data-id="{ann["id"]}"] button[data-act="edit"]')
        page.wait_for_selector("#eos-form-comment")
        # Back/Forward to another PDF while the editor is still open
        page.evaluate(f"PDFR.open({json.dumps(other_pdf)})")
        page.wait_for_function("PDFR._state.pages === 4", timeout=20000)
        page.fill("#eos-form-comment", "written on the first PDF")
        page.click("button:has-text('Save to note')")
        _poll(lambda: _doc(http_client, book_pdf)["annotations"][0]["comment"], "written on the first PDF")
        assert _doc(http_client, other_pdf)["companion"] == ""

    def test_an_over_long_selection_is_kept_not_half_saved(self, page, base_url, http_client, daemon_vault):
        # 40 lines of 150 characters in small type: ~6 000 characters on one page
        # (PDF.js drops text past the page edge, so one long line cannot do it)
        text = "\n".join(["word " * 30] * 40)
        with _vault_pdf(daemon_vault, http_client, "long", _pdf([text], size=6)) as rel:
            _open(page, base_url, rel)
            # the whole line, however many pieces PDF.js splits it into
            page.evaluate("""() => {
                const spans = document.querySelectorAll('.page[data-page-number="1"] .textLayer span');
                const last = spans[spans.length - 1].firstChild;
                const r = document.createRange();
                r.setStart(spans[0].firstChild, 0); r.setEnd(last, last.data.length);
                getSelection().removeAllRanges(); getSelection().addRange(r);
            }""")
            assert page.evaluate("getSelection().toString().replace(/\\s+/g, ' ').trim().length") > 4000
            page.keyboard.press("h")
            page.wait_for_selector(".eos-toast:has-text('too long')", timeout=5000)
            assert not page.evaluate("getSelection().isCollapsed")   # still there to shorten
            assert _doc(http_client, rel)["companion"] == ""          # nothing half-saved

    def test_pop_up_survives_a_cancelled_touch_and_keeps_its_selection(self, page, base_url, book_pdf, http_client):
        _open(page, base_url, book_pdf)
        # a pan that the browser cancels must not leave the pop-up held back
        page.dispatch_event("#pr-container", "pointerdown", {"button": 0, "pointerType": "mouse"})
        page.dispatch_event("#pr-container", "pointercancel", {"pointerType": "mouse"})
        page.evaluate("""() => {
            const t = document.querySelector('.page[data-page-number="1"] .textLayer span').firstChild;
            const r = document.createRange(); r.setStart(t, 0); r.setEnd(t, 5);
            getSelection().removeAllRanges(); getSelection().addRange(r);
        }""")
        page.wait_for_selector("#pr-pop:not([hidden]) .pr-swatch", timeout=5000)
        # a tap that clears the selection before its click lands still saves it
        page.evaluate("""() => {
            getSelection().removeAllRanges();
            document.querySelector('#pr-pop [aria-label="Highlight blue"]').click();
        }""")
        _poll(lambda: [(a["quote"], a["color"]) for a in _doc(http_client, book_pdf)["annotations"]], [("alpha", "b")])

    def test_notebook_choice_is_kept_except_on_a_narrow_screen(self, page, base_url, book_pdf):
        page.set_viewport_size({"width": 1280, "height": 800})
        _open(page, base_url, book_pdf)
        hidden = "document.getElementById('pr-reader').classList.contains('pr-nb-hidden')"
        assert not page.evaluate(hidden)            # wide: open by default
        page.click("#pr-nb-toggle")
        assert page.evaluate(hidden)
        _open(page, base_url, book_pdf)
        assert page.evaluate(hidden)                # the choice is remembered
        page.click("#pr-nb-toggle")
        page.set_viewport_size({"width": 800, "height": 800})
        _open(page, base_url, book_pdf)
        assert page.evaluate(hidden)                # but never covers the page on a narrow screen

    def test_a_note_with_no_page_has_nowhere_to_go(self, page, base_url, book_pdf, http_client, daemon_vault):
        note = daemon_vault / _add(http_client, book_pdf, page=1, quote="alpha page one")["companion"]
        note.write_text(note.read_text(encoding="utf-8").rstrip("\n") + '\n- "typed without a page" (2026-01-02)\n',
                        encoding="utf-8")
        _open(page, base_url, book_pdf)
        _show_notebook(page)
        item = page.locator("#pr-nb-list .pr-nb-item", has_text="typed without a page")
        item.wait_for()
        assert "page unknown" in item.inner_text()
        assert item.locator('button[data-act="go"]').count() == 0


# ── R10: the home list by folder ───────────────────────────────────────────

RESOURCES, EMPTYOS = "30_Resources", "30_Resources/EmptyOS"   # where PDF_DIR sits


def _home(page, base_url):
    page.goto(f"{base_url}/pdf-reader/", wait_until="domcontentloaded")
    page.wait_for_selector("#pr-all details.pr-group", timeout=10000)


def _counts(http_client):
    """What the page should show: PDFs per top folder and per top/sub folder."""
    tops, subs = {}, {}
    for p in assert_ok(http_client.get("/pdf-reader/api/pdfs"))["pdfs"]:
        parts = p["path"].split("/")
        top = parts[0] if len(parts) > 1 else ""
        sub = f"{top}/{parts[1] if len(parts) > 2 else ''}"
        tops[top] = tops.get(top, 0) + 1
        subs[sub] = subs.get(sub, 0) + 1
    return tops, subs


def _group(page, key, sub=False):
    kind = "pr-sub" if sub else "pr-group"
    return page.locator(f'#pr-all details.{kind}[data-key="{key}"]')


def _count_shown(loc):
    return int(loc.locator(":scope > summary .pr-count").inner_text())


@pytest.fixture
def flat_folder(daemon_vault):
    """Make a new top folder holding ``n`` small PDFs and no sub-folders."""
    made = []

    def make(n, tag="flat"):
        folder = daemon_vault / f"{TEST_PREFIX}{tag}-{time.time_ns()}"
        folder.mkdir()
        made.append(folder)
        for i in range(n):
            (folder / f"{TEST_PREFIX}{tag}-{i:03d}.pdf").write_bytes(_tiny_pdf(f"{tag} {i}"))
        return folder.name

    yield make
    for folder in made:   # only what this fixture created
        for f in folder.glob(f"{TEST_PREFIX}*.pdf"):
            f.unlink(missing_ok=True)
        folder.rmdir()


@pytest.fixture
def many_pdfs(daemon_vault):
    """41 small PDFs in the test folder: one more than a folder shows at first."""
    folder = daemon_vault / PDF_DIR
    folder.mkdir(parents=True, exist_ok=True)
    made = []
    try:
        for i in range(41):
            f = folder / f"{TEST_PREFIX}many-{time.time_ns()}-{i}.pdf"
            f.write_bytes(_tiny_pdf(f"many {i}"))
            made.append(f)
        yield made
    finally:
        for f in made:
            f.unlink(missing_ok=True)


@pytest.mark.interactive
class TestPdfReaderHomeFolders:
    def test_home_groups_pdfs_by_folder(self, page, base_url, book_pdf, other_pdf, http_client, page_errors):
        tops, subs = _counts(http_client)
        _home(page, base_url)
        # every PDF is in exactly one group, and each group says how many
        assert page.locator("#pr-all details.pr-group").count() == len(tops)
        assert sum(_count_shown(_group(page, k)) for k in tops) == sum(tops.values())
        grp = _group(page, RESOURCES)
        assert grp.locator(":scope > summary .pr-group-name").inner_text() == "Resources"  # "30_" dropped
        assert _count_shown(grp) == tops[RESOURCES]
        # a screen reader hears what the number counts
        assert grp.locator(":scope > summary").get_attribute("aria-label") == f"Resources, {tops[RESOURCES]} PDFs"
        # closed, and nothing drawn inside until it opens
        assert not grp.evaluate("e => e.open") and grp.locator(".eos-entity-card").count() == 0
        grp.locator(":scope > summary").click()
        sub = _group(page, EMPTYOS, sub=True)
        assert _count_shown(sub) == subs[EMPTYOS]
        assert sub.locator(".eos-entity-card").count() == 0
        sub.locator(":scope > summary").click()
        sub.locator(".eos-entity-card").first.wait_for(timeout=5000)
        names = sub.inner_text()
        assert book_pdf.rsplit("/", 1)[1][:-4] in names and other_pdf.rsplit("/", 1)[1][:-4] in names
        assert_no_js_errors(page_errors)

    def test_open_folders_are_remembered(self, page, base_url, book_pdf):
        _home(page, base_url)
        _group(page, RESOURCES).locator(":scope > summary").click()
        _group(page, EMPTYOS, sub=True).locator(":scope > summary").click()
        # saved by the toggle handler, a moment after the click: wait for it
        page.wait_for_function(f"(localStorage.getItem('pdf-reader.open-folders') || '').includes({json.dumps(EMPTYOS)})")
        _home(page, base_url)
        assert _group(page, RESOURCES).evaluate("e => e.open")
        sub = _group(page, EMPTYOS, sub=True)
        assert sub.evaluate("e => e.open")
        sub.locator(".eos-entity-card").first.wait_for(timeout=5000)   # and drawn again

    def test_search_opens_only_matching_folders(self, page, base_url, book_pdf):
        _home(page, base_url)
        page.fill("#pr-q", book_pdf.rsplit("/", 1)[1][:-4])
        page.wait_for_function("document.querySelectorAll('#pr-all details.pr-group').length === 1")
        assert _group(page, RESOURCES).evaluate("e => e.open")
        assert page.locator("#pr-all .eos-entity-card").count() == 1
        # a search's open folders are not the viewer's choice: clearing it closes them
        page.fill("#pr-q", "")
        page.wait_for_function("document.querySelectorAll('#pr-all details.pr-group').length > 1")
        assert not _group(page, RESOURCES).evaluate("e => e.open")
        _home(page, base_url)
        assert not _group(page, RESOURCES).evaluate("e => e.open")

    def test_a_big_folder_shows_all_on_request(self, page, base_url, many_pdfs, http_client):
        n = _counts(http_client)[1][EMPTYOS]
        assert n > 40
        _home(page, base_url)
        _group(page, RESOURCES).locator(":scope > summary").click()
        sub = _group(page, EMPTYOS, sub=True)
        sub.locator(":scope > summary").click()
        sub.locator(".eos-entity-card").first.wait_for(timeout=5000)
        assert sub.locator(".eos-entity-card").count() == 40
        sub.locator(f".pr-show-all:has-text('Show all {n}')").click()
        assert sub.locator(".eos-entity-card").count() == n

    def test_show_all_in_a_folder_with_no_sub_folders(self, page, base_url, flat_folder):
        name = flat_folder(41)
        _home(page, base_url)
        grp = _group(page, name)
        grp.locator(":scope > summary").click()
        grp.locator(".eos-entity-card").first.wait_for(timeout=5000)
        assert grp.locator(".eos-entity-card").count() == 40
        grp.locator(".pr-show-all:has-text('Show all 41')").click()
        assert grp.locator(".eos-entity-card").count() == 41
        # the button is gone; keyboard focus moved to the first new card
        assert page.evaluate("document.activeElement.classList.contains('eos-entity-card')")
        assert grp.locator(".eos-entity-card").nth(40).evaluate("e => e === document.activeElement")

    def test_a_search_matching_too_many_opens_nothing(self, page, base_url, flat_folder):
        name = flat_folder(121, tag="wide")
        _home(page, base_url)
        # textContent, not innerText: the label is styled in capitals
        label = "document.getElementById('pr-all-label').textContent"
        page.fill("#pr-q", name)                      # every one of the 121
        page.wait_for_function(f"{label}.startsWith('121 matching')")
        assert "type more to narrow" in page.text_content("#pr-all-label")
        assert not _group(page, name).evaluate("e => e.open")
        assert page.locator("#pr-all .eos-entity-card").count() == 0
        page.fill("#pr-q", f"{TEST_PREFIX}wide-007")   # one of them
        page.wait_for_function(f"{label}.startsWith('1 matching')")
        assert _group(page, name).evaluate("e => e.open")
        assert page.locator("#pr-all .eos-entity-card").count() == 1
