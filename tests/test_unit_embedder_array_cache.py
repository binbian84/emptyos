"""The shared embedding cache holds float32 arrays, not lists of Python floats.

A list costs ~33 KB per 1,024-dim bge-m3 vector (a 24-byte float object plus an
8-byte pointer per element); an array("f") costs ~4 KB. On a copy of the live
store (40,871 vectors, 2026-11-28) the cache held 1,613 MiB resident as lists
and 189 MiB as arrays, and nothing ever evicts a vector. This machine has run
out of Windows commit charge before, so that difference matters.

These tests pin the representation, its size, the restart round trip (a vector
must read the same before and after a restart), the legacy JSON paths that
cannot take an array as-is, and the search sweep's zero-vector check.

Daemon-free: the embedding API is replaced with a fake client.
"""
from __future__ import annotations

import array
import asyncio
import json
import random
import tracemalloc

import pytest

import emptyos.sdk.embeddings as E
from emptyos.sdk.embeddings import STORE_MAGIC, Embedder, _decode_store, _encode_record, _sig
from helpers import load_app_module

indexer = load_app_module("search", "indexer")

# 0.1 is not a float32 value, so it shows whether a vector is held at float32
# or at the provider's float64.
F32_TENTH = array.array("f", [0.1])[0]


class _Item:
    def __init__(self, vec):
        self.embedding = vec


class _Resp:
    def __init__(self, vecs):
        self.data = [_Item(v) for v in vecs]


class _Client:
    """Each text embeds to [0.1, len(text)] as float64, like a JSON API."""

    def __init__(self, fail=False):
        self.fail = fail
        self.embeddings = self

    def create(self, model, input):
        if self.fail:
            raise RuntimeError("upstream down")
        return _Resp([[0.1, float(len(t))] for t in input])


@pytest.fixture()
def make(tmp_path, monkeypatch):
    monkeypatch.setenv("EOS_EMBED_PROVIDER", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    monkeypatch.setenv("EOS_EMBED_DIM", "2")

    def _make(client=None):
        e = Embedder(cache_path=tmp_path / "shared.json")
        e._client = client or _Client()
        return e
    return _make


def _embed(e, texts):
    return asyncio.run(e.embed_many(texts))


def _is_f32(vec) -> bool:
    return isinstance(vec, array.array) and vec.typecode == "f"


# ── representation ─────────────────────────────────────────────────────


def test_decoded_store_holds_float32_arrays():
    data = STORE_MAGIC + _encode_record("a", [0.1, 2.0]) + _encode_record("b", [3.0])
    out, good, ok = _decode_store(data)
    assert (good, ok) == (len(data), True)
    assert set(out) == {"a", "b"}
    assert all(_is_f32(v) for v in out.values())
    assert list(out["a"]) == [F32_TENTH, 2.0]


def test_fresh_embeddings_are_cached_and_returned_as_float32_arrays(make):
    e = make()
    [vec] = _embed(e, ["hello"])
    assert _is_f32(vec)
    assert _is_f32(e.cache[_sig("hello")])
    assert list(vec) == [F32_TENTH, 5.0]


def test_a_hit_returns_the_cached_object_not_a_copy(make):
    """A copy per hit would rebuild the memory this change removes, once per
    search, for every candidate."""
    e = make()
    _embed(e, ["hello"])
    [vec] = _embed(e, ["hello"])
    assert vec is e.cache[_sig("hello")]


def test_misses_and_failures_are_float32_zero_vectors(make):
    e = make(_Client(fail=True))
    [failed] = _embed(e, ["boom"])
    assert _is_f32(failed) and list(failed) == [0.0, 0.0]
    assert _is_f32(e.cache[_sig("boom")])


def test_unavailable_provider_returns_float32_zero_vectors(make, monkeypatch):
    e = make()
    [kept] = _embed(e, ["kept"])
    monkeypatch.delenv("OPENAI_API_KEY")
    hit, miss = _embed(e, ["kept", "never embedded"])
    assert _is_f32(miss) and list(miss) == [0.0, 0.0]
    assert hit is kept, "a hit was copied while the provider was down"


def test_a_cached_vector_costs_float32_bytes_not_python_floats():
    """The point of the change: ~4 KB per 1,024-dim vector, not ~33 KB."""
    rng = random.Random(7)
    n, dim = 200, 1024
    data = STORE_MAGIC + b"".join(
        _encode_record(f"s{i}", [rng.random() for _ in range(dim)]) for i in range(n))
    tracemalloc.start()
    try:
        before = tracemalloc.get_traced_memory()[0]
        out, _, _ = _decode_store(data)
        held = tracemalloc.get_traced_memory()[0] - before
    finally:
        tracemalloc.stop()
    assert len(out) == n
    per_vector = held / n
    assert per_vector < 2 * 4 * dim, f"{per_vector:.0f} bytes per vector"


# ── restart round trip ─────────────────────────────────────────────────


def test_a_vector_reads_the_same_before_and_after_a_restart(make):
    e = make()
    [before] = _embed(e, ["hello"])
    # A failing client: if the restart did not read the vector from disk, it
    # would come back as zeros, not as the same value re-embedded.
    again = make(_Client(fail=True))
    [after] = _embed(again, ["hello"])
    assert list(after) == list(before) == [F32_TENTH, 5.0]
    assert E.cosine(before, after) == pytest.approx(1.0)


def test_a_legacy_json_vector_reads_the_same_before_and_after_migration(make):
    """The JSON cache held float64; the store it migrates into holds float32.
    The first load must already hand out the float32 value."""
    e = make()
    e.cache_path.write_text(json.dumps({"old": [0.1, 1.0]}), encoding="utf-8")
    e.append_path.write_text(json.dumps(["logged", [0.1, 2.0]]) + "\n", encoding="utf-8")
    first = e.cache
    assert all(_is_f32(v) for v in first.values())
    assert e.store_path.exists(), "migration did not run"
    reloaded = make().cache
    for sig in ("old", "logged"):
        assert list(first[sig]) == list(reloaded[sig])
    assert list(first["old"]) == [F32_TENTH, 1.0]


def test_a_bad_legacy_entry_is_skipped_and_the_rest_kept(make, caplog):
    e = make()
    e.cache_path.write_text(
        json.dumps({"good": [1.0, 2.0], "words": ["a", "b"], "empty-map": {},
                    "nested": {"a": 1}, "huge-int": [10**400, 0]}),
        encoding="utf-8")
    e.append_path.write_text(
        "".join(json.dumps(x) + "\n" for x in (
            ["logged", [3.0, 4.0]], ["bad", [None, 1.0]], ["not-a-list", {}])),
        encoding="utf-8")
    with caplog.at_level("WARNING", logger="emptyos.sdk.embeddings"):
        cache = e.cache
    assert set(cache) == {"good", "logged"}
    assert list(cache["good"]) == [1.0, 2.0]
    assert list(cache["logged"]) == [3.0, 4.0]
    # words, empty-map, nested, huge-int, bad, not-a-list
    assert "skipped 6 unreadable legacy embedding(s)" in caplog.text


def test_the_legacy_append_log_still_takes_array_vectors(make, monkeypatch):
    """While a failed migration keeps a JSON cache live, new vectors go to the
    JSON append log. json.dumps cannot serialise an array."""
    e = make()
    e.cache_path.write_text(json.dumps({"old": [1.0, 1.0]}), encoding="utf-8")
    monkeypatch.setattr(Embedder, "_migrate", lambda self, cache: None)
    _embed(e, ["new"])
    assert not e.store_path.exists()
    lines = e.append_path.read_text(encoding="utf-8").splitlines()
    assert [json.loads(x)[0] for x in lines] == [_sig("new")]
    reloaded = make().cache
    assert list(reloaded[_sig("new")]) == [F32_TENTH, 3.0]


# ── consumers ──────────────────────────────────────────────────────────


def test_search_sweep_tells_a_real_vector_from_a_failed_batch(make):
    """indexer._has_vector decides what the hourly sweep re-embeds."""
    e = make(_Client(fail=True))
    _embed(e, ["failed"])
    e._client = _Client()
    _embed(e, ["fine"])
    cache = make().cache
    assert indexer._has_vector(cache, _sig("fine")) is True
    assert indexer._has_vector(cache, _sig("failed")) is False
    assert indexer._has_vector(cache, "absent") is False


def test_an_index_over_array_vectors_ranks_by_cosine(make):
    e = make()
    items = ["a", "abcdefgh"]
    index = asyncio.run(E.build_index(e, items, text_fn=lambda s: s))
    assert all(_is_f32(v) for v in index.embeddings)
    hits = index.search_with_embedding(array.array("f", [0.1, 8.0]), top_k=2)
    assert [it for it, _ in hits] == ["abcdefgh", "a"]
