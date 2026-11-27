"""rooms `panel_recent_rooms` rows must carry a field the plain-list renderer reads.

UI audit 2026-11-28: the panel emitted `{text, href}`, while both plain-list
renderers (the shared one in eos-hub-renderers.js and hub-life's copy) read
`title`, then `label`, then `name`. Every recent-room row drew blank on
hub-life. Calls the handler directly with a fake `self` (no daemon).
"""
from __future__ import annotations

import asyncio
import importlib
from types import SimpleNamespace

rooms_core = importlib.import_module("apps.rooms.rooms_core")

# The renderer's lookup order (eos-hub-renderers.js `pick(r, 'title', 'label', 'name')`).
RENDERER_TITLE_KEYS = ("title", "label", "name")


def _fake(tmp_path, rooms):
    hist = tmp_path / "history"
    hist.mkdir()
    for rid in rooms:
        (hist / f"{rid}.json").write_text("[]", encoding="utf-8")
    return SimpleNamespace(
        data_dir=tmp_path,
        _load_agent=lambda rid: rooms.get(rid),
        _room_kind=lambda room: room.get("kind", "agent"),
    )


def _rendered_title(row):
    for k in RENDERER_TITLE_KEYS:
        if row.get(k):
            return row[k]
    return ""


def test_every_row_has_a_title_the_renderer_draws(tmp_path):
    self = _fake(tmp_path, {
        "solo": {"name": "Solo Room"},
        "team": {"name": "Team Room", "kind": "group"},
    })
    rows = asyncio.run(rooms_core.panel_recent_rooms(self))
    assert rows, "the panel returned nothing for two rooms with history"
    assert sorted(_rendered_title(r) for r in rows) == ["Solo Room", "Team Room"]
    assert all(r["href"].startswith("/rooms/#") for r in rows)


def test_a_group_room_is_marked_by_its_icon_not_its_title(tmp_path):
    self = _fake(tmp_path, {"team": {"name": "Team Room", "kind": "group"}})
    row = asyncio.run(rooms_core.panel_recent_rooms(self))[0]
    assert row["title"] == "Team Room"
    assert row.get("icon") == "👥"


def test_a_plain_room_carries_no_icon(tmp_path):
    self = _fake(tmp_path, {"solo": {"name": "Solo Room"}})
    row = asyncio.run(rooms_core.panel_recent_rooms(self))[0]
    assert "icon" not in row
