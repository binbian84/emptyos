"""`eos app info` names an app's optional dependencies, not only its hard ones.

Moving a guarded integration from `[requires] apps` to `optional_apps` made it
vanish from the self-documentation (CLAUDE.md Principle 7): `eos app info`
printed only `apps`. Driven with a complete fake kernel, so no daemon and no
kernel boot. The command must run to its end (its last line, "Export:", is
asserted), so a crash after the new line cannot pass for a missing section.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from rich.console import Console


def _info(monkeypatch, tmp_path: Path, requires: dict) -> str:
    from emptyos.cli import main

    m = SimpleNamespace(id="demo", name="Demo", version="1.0", description="d",
                        requires=requires, provides={}, path=tmp_path)
    instance = SimpleNamespace(get_web_methods=lambda: [], get_cli_methods=lambda: [])

    async def load(app_id):
        return instance

    kernel = SimpleNamespace(apps=SimpleNamespace(manifests={"demo": m}, load=load))
    monkeypatch.setattr(main, "_get_kernel", lambda: kernel)
    con = Console(record=True, width=200)
    monkeypatch.setattr(main, "console", con)
    main.app_info("demo")
    out = con.export_text()
    assert "Export:       no" in out, out  # the whole command ran
    return out


def test_optional_apps_are_listed_apart_from_hard_ones(monkeypatch, tmp_path):
    out = _info(monkeypatch, tmp_path, {"apps": ["projects"], "optional_apps": ["journal", "git"]})
    assert "Depends on:   projects" in out
    assert "Works with:   journal, git (optional)" in out


def test_no_optional_line_without_optional_apps(monkeypatch, tmp_path):
    out = _info(monkeypatch, tmp_path, {"apps": ["projects"]})
    assert "Depends on:   projects" in out
    assert "Works with" not in out
