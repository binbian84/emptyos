"""What a vault note's embedding covers: its body head, never its frontmatter.

The embed search cut every note at 1,500 raw characters, and on KB notes the
frontmatter used 650-850 of them, so the sections that answer a question were
never embedded (rag-eval 2026-11-28: two of four KB cases missed by every
method). These tests pin the helper, both places that build embed text (the
query-time walk and the background sweep), and the sweep's re-embedding of
entries built from the old text.
"""
from __future__ import annotations

import asyncio
import types

from helpers import load_app_module

search_app = load_app_module("search", "app")
shared = load_app_module("search", "shared")
indexer = load_app_module("search", "indexer")
semantic = load_app_module("search", "semantic")

FM = "---\n" + "".join(f"key_{i}: {'v' * 60}\n" for i in range(12)) + "---\n"
ANSWER = "## The pin\nConductor AC resistance is evaluated at the maximum temperature."
NOTE = FM + "# Title\n\n" + ("filler sentence. " * 50) + "\n\n" + ANSWER + "\n"
LIMIT = search_app.SearchApp._EMBED_TEXT_LIMIT


def test_text_version_names_the_limit():
    # Changing the limit changes every vector; the version must change with it,
    # or the sweep never re-embeds notes whose mtime and size are unchanged.
    assert f"-{LIMIT}" in shared.EMBED_TEXT_VERSION


class TestEmbedText:
    def test_frontmatter_is_not_embedded(self):
        out = shared.embed_text(NOTE, LIMIT)
        assert "key_0:" not in out and not out.startswith("---")

    def test_section_past_the_raw_cut_reaches_the_vector(self):
        # The real-world shape: the answer sits past 1,500 raw characters but
        # inside 1,500 characters of body.
        assert NOTE.index(ANSWER) > LIMIT
        assert ANSWER in shared.embed_text(NOTE, LIMIT)

    def test_cut_applies_to_the_body(self):
        long_body = FM + "x" * 5000
        assert shared.embed_text(long_body, LIMIT) == ("\n" + "x" * 5000)[:LIMIT]

    def test_frontmatter_only_note_keeps_its_raw_head(self):
        only = FM
        assert shared.embed_text(only, LIMIT) == only[:LIMIT]

    def test_note_without_frontmatter_is_unchanged(self):
        plain = "# Plain\n" + "y" * 3000
        assert shared.embed_text(plain, LIMIT) == plain[:LIMIT]


def _fake_app(tmp_path, **extra):
    app = types.SimpleNamespace(_EMBED_TEXT_LIMIT=LIMIT, **extra)
    app._vault_path = lambda: str(tmp_path)
    app._read_changed = types.MethodType(indexer._read_changed, app)
    return app


class TestReadChanged:
    def test_sweep_reads_body_text(self, tmp_path):
        (tmp_path / "n.md").write_text(NOTE, encoding="utf-8")
        app = _fake_app(tmp_path)
        [(rel, text)] = app._read_changed(tmp_path, ["n.md"], 10)
        assert rel == "n.md"
        assert text == shared.embed_text(NOTE, LIMIT)
        assert ANSWER in text


class TestWalkPath:
    def test_query_time_walk_embeds_body_text(self, tmp_path):
        (tmp_path / "n.md").write_text(NOTE, encoding="utf-8")
        seen = {}

        class _Index:
            async def search(self, query, top_k, min_score):
                return []

        async def embedding_index(items, text_fn):
            seen["texts"] = [text_fn(it) for it in items]
            return _Index()

        app = _fake_app(
            tmp_path,
            embeddings_available=True,
            _MAX_EMBED_NOTES=100,
            _EMBED_MIN_SCORE=0.30,
            app_config=lambda key, default=None: default,
            _background_index_on=lambda: False,
            embedding_index=embedding_index,
        )
        asyncio.run(semantic._embed_search(app, "q", top=5))
        assert seen["texts"] == [shared.embed_text(NOTE, LIMIT)]


class _Embedder:
    """Mirrors Embedder.embed_many: embeds only sigs not already cached, and on
    a failed batch caches zero vectors for them (emptyos/sdk/embeddings.py)."""

    def __init__(self, cache, fail=False):
        self.cache = cache
        self.fail = fail
        self.embedded: list[str] = []

    async def embed_many(self, texts):
        for t in texts:
            sig = indexer._sig(t)
            if sig in self.cache:
                continue
            self.embedded.append(t)
            self.cache[sig] = [0.0, 0.0] if self.fail else [1.0, 0.5]


def _sweep(tmp_path, notes, entries, *, cache=None, fail=False, budget=None, write=True):
    """One sweep over `notes` ({name: text}); `entries(stats)` builds the manifest.

    ``write=False`` sweeps the files as they already are, so a second sweep sees
    the same mtime as the first."""
    for name, text in notes.items():
        if write:
            (tmp_path / name).write_text(text, encoding="utf-8")
    stats = {name: (tmp_path / name).stat() for name in notes}
    files = [(name, st.st_mtime, st.st_size) for name, st in stats.items()]
    saved = {}
    emb = _Embedder(cache if cache is not None else {}, fail=fail)

    async def emit(*a, **k):
        return None

    app = _fake_app(
        tmp_path,
        embeddings_available=True,
        _embedder=lambda: emb,
        _scan_vault_files=lambda skip: list(files),
        _load_index_manifest=lambda: {"entries": entries(stats)},
        _save_index_manifest=lambda e, complete: saved.update(entries=e, complete=complete),
        emit=emit,
    )
    kw = {} if budget is None else {"embed_budget": budget}
    report = asyncio.run(indexer._run_index_sweep(app, **kw))
    return report, saved, emb


def _entry(st, sig, t=None):
    e = {"m": st.st_mtime, "s": st.st_size, "sig": sig}
    if t is not None:
        e["t"] = t
    return e


BODY = shared.embed_text(NOTE, LIMIT)
VERSION = shared.EMBED_TEXT_VERSION


class TestSweepUpgradesOldText:
    def test_entry_from_old_text_is_reembedded_even_when_unchanged(self, tmp_path):
        report, saved, emb = _sweep(
            tmp_path, {"n.md": NOTE}, lambda st: {"n.md": _entry(st["n.md"], "old")}
        )
        assert report["changed"] == 1
        assert emb.embedded == [BODY]
        assert saved["entries"]["n.md"] == {**_entry_fields(tmp_path / "n.md"),
                                            "sig": indexer._sig(BODY), "t": VERSION}

    def test_current_entry_is_left_alone(self, tmp_path):
        report, saved, emb = _sweep(
            tmp_path, {"n.md": NOTE}, lambda st: {"n.md": _entry(st["n.md"], "cur", VERSION)}
        )
        assert report["changed"] == 0
        assert emb.embedded == []
        assert saved["entries"]["n.md"]["sig"] == "cur"

    def test_entry_not_embedded_this_sweep_keeps_its_old_stamp(self, tmp_path):
        # Budget 1, two notes to upgrade: the one left over must stay marked as
        # old text, or no later sweep would ever re-embed it.
        notes = {"a.md": NOTE, "b.md": NOTE.replace("Title", "Other")}
        report, saved, emb = _sweep(
            tmp_path, notes,
            lambda st: {n: _entry(st[n], f"old-{n}") for n in notes}, budget=1,
        )
        assert len(emb.embedded) == 1
        done = [n for n, e in saved["entries"].items() if e.get("t") == VERSION]
        left = [n for n, e in saved["entries"].items() if "t" not in e]
        assert len(done) == 1 and len(left) == 1
        assert saved["entries"][left[0]]["sig"] == f"old-{left[0]}"
        assert report["complete"] is False

    def test_new_note_is_embedded_before_upgrades(self, tmp_path):
        # A note written during a long upgrade must not wait behind it.
        notes = {"a-old.md": NOTE, "b-old.md": NOTE.replace("Title", "B"),
                 "z-new.md": NOTE.replace("Title", "New")}
        report, saved, emb = _sweep(
            tmp_path, notes,
            lambda st: {n: _entry(st[n], f"old-{n}") for n in ("a-old.md", "b-old.md")},
            budget=1,
        )
        assert emb.embedded == [shared.embed_text(notes["z-new.md"], LIMIT)]
        assert saved["entries"]["z-new.md"]["t"] == VERSION

    def test_failed_batch_keeps_the_old_vector_serving(self, tmp_path):
        report, saved, emb = _sweep(
            tmp_path, {"n.md": NOTE}, lambda st: {"n.md": _entry(st["n.md"], "old")}, fail=True,
        )
        assert saved["entries"]["n.md"]["sig"] == "old"
        assert "t" not in saved["entries"]["n.md"]

    def test_cached_zero_vector_is_retried(self, tmp_path):
        # A zero vector left by an earlier failed batch is not a result.
        cache = {indexer._sig(BODY): [0.0, 0.0]}
        report, saved, emb = _sweep(
            tmp_path, {"n.md": NOTE}, lambda st: {"n.md": _entry(st["n.md"], "old")}, cache=cache,
        )
        assert emb.embedded == [BODY]
        assert saved["entries"]["n.md"]["t"] == VERSION
        assert any(cache[indexer._sig(BODY)])


def _entry_fields(path):
    st = path.stat()
    return {"m": st.st_mtime, "s": st.st_size}


class TestEmptyNote:
    """A note emptied after it was embedded (live case: a 0-byte worklog since
    2026-08-18) used to be re-read every sweep, dropped, and so kept the index
    `complete: False` forever while its old vector went on serving."""

    def test_read_changed_reports_an_empty_note_as_read(self, tmp_path):
        (tmp_path / "e.md").write_text("", encoding="utf-8")
        (tmp_path / "w.md").write_text("  \n\t\n", encoding="utf-8")
        app = _fake_app(tmp_path)
        assert app._read_changed(tmp_path, ["e.md", "w.md"], 10) == [("e.md", ""), ("w.md", "")]

    def test_emptied_note_drops_its_old_vector_and_completes(self, tmp_path):
        report, saved, emb = _sweep(
            tmp_path, {"e.md": "", "n.md": NOTE},
            lambda st: {"e.md": {"m": 1.0, "s": 999, "sig": "old-text", "t": VERSION},
                        "n.md": _entry(st["n.md"], "cur", VERSION)},
        )
        assert saved["entries"]["e.md"] == {**_entry_fields(tmp_path / "e.md"), "sig": "", "t": VERSION}
        assert emb.embedded == []
        assert report["complete"] is True and saved["complete"] is True
        assert report["indexed"] == 1          # the empty note is tracked, not searchable

    def test_new_empty_note_settles_in_one_sweep(self, tmp_path):
        # The common case: an empty note that was never embedded and has no entry.
        report, saved, emb = _sweep(tmp_path, {"e.md": ""}, lambda st: {})
        assert saved["entries"]["e.md"] == {**_entry_fields(tmp_path / "e.md"), "sig": "", "t": VERSION}
        assert report["complete"] is True
        first = dict(saved["entries"])
        report2, _saved2, _emb2 = _sweep(tmp_path, {"e.md": ""}, lambda st: first, write=False)
        assert report2["changed"] == 0 and report2["complete"] is True

    def test_failed_batch_does_not_report_complete(self, tmp_path):
        report, saved, emb = _sweep(tmp_path, {"n.md": NOTE}, lambda st: {}, fail=True)
        assert "n.md" not in saved["entries"]
        assert report["complete"] is False and saved["complete"] is False

    def test_note_refilled_after_being_empty_is_embedded(self, tmp_path):
        report, saved, emb = _sweep(
            tmp_path, {"e.md": NOTE},
            lambda st: {"e.md": {"m": 1.0, "s": 0, "sig": "", "t": VERSION}},
        )
        assert emb.embedded == [BODY]
        assert saved["entries"]["e.md"]["sig"] == indexer._sig(BODY)

    def test_unreadable_note_still_keeps_the_index_incomplete(self, tmp_path, monkeypatch):
        # A failed read is not "empty": the next sweep must try it again.
        real = indexer.Path.read_text

        def flaky(self, *a, **k):
            if self.name == "bad.md":
                raise OSError("locked")
            return real(self, *a, **k)

        monkeypatch.setattr(indexer.Path, "read_text", flaky)
        report, saved, emb = _sweep(tmp_path, {"bad.md": NOTE}, lambda st: {})
        assert "bad.md" not in saved["entries"] and report["complete"] is False

    def test_status_counts_only_searchable_entries(self):
        app = types.SimpleNamespace(
            _background_index_on=lambda: True,
            _load_index_manifest=lambda: {"complete": True, "entries": {
                "a.md": {"sig": "x"}, "e.md": {"sig": ""}}},
        )
        out = asyncio.run(indexer.api_embed_index_status(app, None))
        assert out["indexed"] == 1 and out["complete"] is True
