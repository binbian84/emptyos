"""No two loaded apps claim the same CLI command name — daemon-free.

The CLI registers app commands into one dict keyed by name
(`emptyos/cli/main.py`, `kernel.apps.get_cli_commands()`), so when two apps
declare the same name the one loaded last wins and the other's command can
never be reached, with no warning. `writing-editor` and `music-studio` both
declared `compose` until 2026-11-24, and `eos compose` ran the music
generator; music-studio's command is `song` now.

Walks the same folders the loader does (`iter_app_dirs`), so it sees
`apps/personal/` where it exists and skips `_retired/` and `_example/`.
"""

from __future__ import annotations

import tomllib
from collections import defaultdict
from pathlib import Path

from emptyos.sdk.app_layout import iter_app_dirs

APPS = Path(__file__).resolve().parent.parent / "apps"


def _claims() -> dict[str, list[str]]:
    claims: dict[str, list[str]] = defaultdict(list)
    # include_personal: the runtime loader loads apps/personal/ (release
    # tooling is what leaves it out), and music-studio lives there.
    for app_id, app_dir in iter_app_dirs(APPS, include_personal=True):
        with open(app_dir / "manifest.toml", "rb") as f:
            manifest = tomllib.load(f)
        for name in (manifest.get("provides", {}).get("cli", {}) or {}).get("commands", []) or []:
            claims[name].append(app_id)
    return claims


def test_the_walk_sees_the_command_declaring_apps():
    claims = _claims()
    assert len(claims) > 50, f"only {len(claims)} commands found; is the walk reading the manifests?"
    assert claims.get("compose") == ["writing-editor"], claims.get("compose")


def test_no_two_apps_claim_one_cli_command():
    clashes = {name: ids for name, ids in _claims().items() if len(ids) > 1}
    assert not clashes, f"CLI commands claimed by more than one app: {clashes}"
