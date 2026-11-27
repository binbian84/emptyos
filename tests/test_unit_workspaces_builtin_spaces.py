"""Unit tests: how built-in Spaces behave in a build that holds some apps back.

The public snapshot drops apps that the built-in Spaces name (English Academy's
speaking apps, Bookmarks, every engineering app). Two rules keep that from
showing a visitor broken Spaces:

* a built-in Space drops a member whose app is absent from the build, while a
  present-but-disabled app keeps its "Not installed" card;
* a built-in Space is listed only with at least two available members.

No daemon: the app is built without its kernel, and the kernel's app registry
is replaced by a small fake.
"""

import asyncio
from types import SimpleNamespace

from helpers import load_app_module

_mod = load_app_module("workspaces", "app")
WorkspacesApp = _mod.WorkspacesApp


def _manifest(app_id):
    return SimpleNamespace(id=app_id, name=app_id.title(), description="",
                           provides={"web": {"prefix": f"/{app_id}"}})


def _app(present, enabled=None):
    """A WorkspacesApp whose build contains ``present`` and enables ``enabled``
    (default: everything present)."""
    app = WorkspacesApp.__new__(WorkspacesApp)
    manifests = {i: _manifest(i) for i in present}
    on = set(present if enabled is None else enabled)
    app.kernel = SimpleNamespace(apps=SimpleNamespace(
        manifests=manifests, enabled_ids=lambda: sorted(on)))
    app.app_config = lambda key, default=None: default
    app._load_overrides = lambda: {}
    return app


def _builtin(slug):
    """A copy of a real built-in space, as `_registry` would produce it."""
    s = next(s for s in _mod.DEFAULT_SPACES if s["slug"] == slug)
    return {**s, "members": list(s["members"]), "_source": "default"}


def _ids(members):
    return [m["id"] for m in members]


def test_builtin_space_drops_a_member_absent_from_the_build():
    # english-academy names speaking, shadowing, improv...; this build has none
    app = _app(present=["learn", "reader", "dictionary"])
    ids = _ids(app._resolve_members(_builtin("english-academy"),
                                    {"learn", "reader", "dictionary"}, app.kernel.apps.manifests))
    assert ids == ["learn", "reader", "dictionary"]


def test_disabled_member_keeps_its_not_installed_card():
    app = _app(present=["learn", "reader", "dictionary"], enabled=["learn", "dictionary"])
    members = app._resolve_members(_builtin("english-academy"), {"learn", "dictionary"},
                                   app.kernel.apps.manifests)
    assert [(m["id"], m["available"]) for m in members] == [
        ("learn", True), ("reader", False), ("dictionary", True)]


def test_member_the_user_added_to_a_builtin_space_is_kept():
    """Only the members the built-in definition names are pruned. An app the
    user added through the editor keeps its card when it later goes missing,
    so it stays visible and removable."""
    app = _app(present=["learn"])
    space = _builtin("english-academy")
    space["members"] = ["learn", "my-own-app"]
    space["_edited"] = True
    assert _ids(app._resolve_members(space, {"learn"}, app.kernel.apps.manifests)) == [
        "learn", "my-own-app"]


def test_builtin_space_with_one_member_in_the_build_is_not_listed(monkeypatch):
    app = _app(present=["daily-brief", "task", "journal"])
    monkeypatch.setattr(app, "_registry", lambda apply_overrides=True: {
        "news": _builtin("news"),
        "plan-your-day": _builtin("plan-your-day"),
    })
    listed = asyncio.run(app.list_spaces())
    assert [s["slug"] for s in listed] == ["plan-your-day"]


def test_builtin_space_with_one_enabled_and_one_disabled_member_is_listed(monkeypatch):
    """A disabled member still counts, so its card stays reachable."""
    app = _app(present=["daily-brief", "bookmarks"], enabled=["daily-brief"])
    monkeypatch.setattr(app, "_registry", lambda apply_overrides=True: {"news": _builtin("news")})
    listed = asyncio.run(app.list_spaces())
    assert [(s["slug"], s["available_count"], s["member_count"]) for s in listed] == [("news", 1, 2)]


def _public_app_ids():
    import tomllib
    from pathlib import Path
    from emptyos.sdk.release_tiers import PUBLIC_TIERS, tier_union
    root = Path(__file__).resolve().parent.parent
    rel = tomllib.loads((root / "release.toml").read_text(encoding="utf-8"))
    return tier_union(rel.get("tiers", rel), PUBLIC_TIERS)


def test_public_build_shows_the_intended_spaces():
    """The public tiers' real app set, run through the real DEFAULT_SPACES."""
    app = _app(present=_public_app_ids())
    listed = {s["slug"]: s for s in asyncio.run(app.list_spaces())}
    assert set(listed) == {"english-academy", "read-research", "plan-your-day", "create-publish"}
    assert _ids(listed["english-academy"]["members"]) == [
        "learn", "reader", "dictionary", "soundcheck", "video-digest"]
    assert all(m["available"] for s in listed.values() for m in s["members"])
    # Folio is held from the public release, so Read & Research drops it there.
    assert "folio" not in _ids(listed["read-research"]["members"])


def test_free_build_does_not_carry_the_paid_academy_name():
    """Without the academy hero app the Space is not the English Academy product."""
    free = _app(present=_public_app_ids())
    full = _app(present=_public_app_ids() | {"academy"})
    title = lambda app: next(s["title"] for s in asyncio.run(app.list_spaces())
                             if s["slug"] == "english-academy")
    assert (title(free), title(full)) == ("Learn English", "English Academy")


def test_a_title_the_user_set_is_kept_without_the_hero(monkeypatch):
    app = _app(present=["learn", "reader"])
    space = _builtin("english-academy")
    space["title"] = "My English"
    monkeypatch.setattr(app, "_registry", lambda apply_overrides=True: {"english-academy": space})
    assert asyncio.run(app.list_spaces())[0]["title"] == "My English"
