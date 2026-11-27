"""Search and Listen resolve the same caption rows from saved Video Digests."""

from __future__ import annotations

import importlib
import json
from types import SimpleNamespace

import pytest

from emptyos.runtime.vault_index import VaultIndex


@pytest.fixture
def library(tmp_path):
    mod = importlib.import_module("apps.public.standard.video-digest.app")
    app = object.__new__(mod.VideoDigestApp)
    app.kernel = SimpleNamespace(config=SimpleNamespace(notes_path=tmp_path))
    index = VaultIndex(app.kernel)
    index._vault = tmp_path
    app.kernel.services = SimpleNamespace(get_optional={"vault_index": index}.get)
    app._web_clip_enabled = lambda: True

    async def unexpected_fetch(video_id):
        pytest.fail(f"Unexpected transcript fetch for {video_id}")

    app._fetch_transcript_with_timestamps = unexpected_fetch

    def add(stem, video_id, lines=None, *, cached_video_id=None, article=False):
        path = f"{mod.WEB_CLIPS_DIR}/{stem}.md"
        note = tmp_path / path
        note.parent.mkdir(parents=True, exist_ok=True)
        url = "https://example.com/article" if article else f"https://youtu.be/{video_id}"
        note.write_text(
            f"---\ntitle: {stem}\nsource: {url}\ntype: {'article' if article else 'talk'}\n"
            "clipped: 2026-04-27\ntags: [web-clip]\n---\n",
            encoding="utf-8",
        )
        index.index_file(path)
        if lines is not None:
            (tmp_path / app._transcript_json_path(stem)).write_text(
                json.dumps({"video_id": cached_video_id or video_id, "lines": lines}),
                encoding="utf-8",
            )
        return path

    return app, add


def request(**params):
    return SimpleNamespace(query_params=params)


@pytest.mark.asyncio
async def test_identical_cues_keep_their_video_and_exact_listen_row(library):
    app, add = library
    first, second = "PLAYWRGHTQQ", "PLAYWRGHTRR"
    line = {"text": "Café\n opens ✅", "start": 12.375, "duration": 1.25}
    rows = [{"text": "Café opens ✅"}, {"text": "intro", "start": 0}, line]
    paths = {
        first: add("Video A (source)", first, rows),
        second: add("Video B (source)", second, rows),
    }
    add("Missing", "PLAYWRGHTSS")
    add("Wrong source", "PLAYWRGHTTT", rows, cached_video_id=first)
    add("Article", "PLAYWRGHTUU", rows, article=True)

    response = await app.api_transcript_search(request(q="  CAFE\u0301\tOPENS ✅  "))
    assert (response["total"], response["searched"], response["videos"]) == (2, 2, 4)
    assert {hit["video_id"]: hit["digest_path"] for hit in response["results"]} == paths
    for hit in response["results"]:
        listen = await app.api_listen(request(digest_path=hit["digest_path"]))
        assert listen["video_id"] == hit["video_id"]
        assert hit["index"] == 1
        assert listen["transcript"][hit["index"]] == hit["line"] == line

    empty = await app.api_transcript_search(request(q="intro Café"))
    assert (empty["results"], empty["total"], empty["searched"]) == ([], 0, 2)


@pytest.mark.asyncio
async def test_each_hit_carries_the_link_that_opens_its_own_row(library):
    """Search links a hit straight to Listen, so the link must name this video,
    this row and this caption: two videos with the same line at the same second
    get two different links."""
    shared = importlib.import_module("apps.public.standard.video-digest.shared")
    app, add = library
    line = {"text": "Lanterns drift past the pier.", "start": 12.375, "duration": 1.25}
    add("Video A", "PLAYWRGHTQQ", [{"text": "intro", "start": 0}, line])
    add("Video B", "PLAYWRGHTRR", [line])
    response = await app.api_transcript_search(request(q="lanterns drift"))
    assert response["total"] == 2
    links = {hit["video_id"]: hit["source_url"] for hit in response["results"]}
    assert len(set(links.values())) == 2
    for hit in response["results"]:
        assert hit["source_url"] == shared.transcript_source_url(
            hit["digest_path"], hit["video_id"], hit["line"], hit["index"])
        assert f"v={hit['video_id']}&t=12.375&end=13.625&cue={hit['index']}-" in hit["source_url"]
    assert "cue=1-" in links["PLAYWRGHTQQ"] and "cue=0-" in links["PLAYWRGHTRR"]


@pytest.mark.asyncio
async def test_later_videos_remain_reachable_when_one_video_fills_a_page(library):
    app, add = library
    repeated = {"text": "repeat", "start": 0, "duration": None}
    earlier = add("A", "PLAYWRGHTQQ", [repeated])
    latest = add("Z", "PLAYWRGHTRR", [repeated] * 50)
    first = await app.api_transcript_search(request(q="repeat"))
    assert (first["total"], first["next_offset"]) == (51, 50)
    assert [hit["digest_path"] for hit in first["results"]] == [latest] * 50
    assert [hit["index"] for hit in first["results"]] == list(range(50))
    last = await app.api_transcript_search(request(q="repeat", offset=str(first["next_offset"])))
    assert last["next_offset"] is None
    assert [(hit["digest_path"], hit["index"]) for hit in last["results"]] == [(earlier, 0)]


@pytest.mark.parametrize(("new_source", "videos"), [
    ("https://youtu.be/PLAYWRGHTRR", 1),
    ("https://example.com/article?v=PLAYWRGHTQQ", 0),
])
@pytest.mark.asyncio
async def test_edited_note_source_invalidates_old_hits_before_the_index_updates(library, new_source, videos):
    app, add = library
    old_video = "PLAYWRGHTQQ"
    caption = {"text": "Source-bound caption", "start": 12.375, "duration": 1.25}
    path = add("Remapped source", old_video, [caption])
    original = await app.api_transcript_search(request(q=caption["text"]))
    assert original["results"][0]["video_id"] == old_video

    note = app.vault_root / path
    old_source = f"https://youtu.be/{old_video}"
    note.write_text(note.read_text(encoding="utf-8").replace(old_source, new_source), encoding="utf-8")
    assert app.vault_get_properties(path)["source"] == old_source

    refreshed = await app.api_transcript_search(request(q=caption["text"]))
    assert (refreshed["results"], refreshed["searched"], refreshed["videos"]) == ([], 0, videos)
    old_link = await app.api_listen(request(digest_path=path, v=old_video))
    assert old_link["error"] == "The saved passage belongs to a different video."
