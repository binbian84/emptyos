"""Every Pillow requirement in pyproject.toml excludes the vulnerable releases.

Pillow 13.0.0 (2026-10-16) fixes two critical bugs (stale native image storage
after mode transitions; an FPX JPEG decoder overflow, reachable when olefile is
installed) and many high-severity JPEG, TIFF, JPEG 2000 and WMF ones. Advisory
GHSA-78g4-xqwv-q3g8 (the bundled OpenJPEG) lists 11.1.0 to 12.3.0 as affected
and reachable from ``Image.open(fp); im.load()``. Gallery, MarkItUp, Devices and
scene_stage all open images, and five extras each declare Pillow on their own,
so a new extra copied from an old line would quietly allow a vulnerable release.

The check asks what each requirement would let pip install, not what its
lower bound says: a marker can make the line apply nowhere, an upper bound can
make it unsatisfiable, and a fork such as pillow-simd provides ``PIL`` under
another name.

Release notes: https://pillow.readthedocs.io/en/stable/releasenotes/13.0.0.html
Advisory: https://github.com/python-pillow/Pillow/security/advisories/GHSA-78g4-xqwv-q3g8
"""

from __future__ import annotations

import tomllib
from pathlib import Path

from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parents[1]
# Releases a requirement must refuse: the floor before, the advisory's range,
# and its last affected version.
VULNERABLE = ["10.0.0", "10.4.0", "11.1.0", "11.3.0", "12.0.0", "12.3.0"]
# Fixed releases, as probes: a requirement must admit at least one, or it can
# never be installed (``Pillow>=13,<13``).
FIXED = ["13.0.0", "13.0.1", "13.1.0", "14.0.0", "15.0.0"]
# Distributions that are not Pillow but install the PIL package.
PIL_FORKS = {"pillow-simd"}


def _requirements() -> list[tuple[str, Requirement]]:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = data["project"]
    groups: dict[str, list] = {"dependencies": project.get("dependencies", [])}
    groups.update(project.get("optional-dependencies", {}))
    for name, specs in data.get("dependency-groups", {}).items():
        groups[f"dependency-groups.{name}"] = [s for s in specs if isinstance(s, str)]
    return [(group, Requirement(spec)) for group, specs in groups.items() for spec in specs]


def _pillow_requirements() -> list[tuple[str, Requirement]]:
    return [(g, r) for g, r in _requirements() if r.name.lower() == "pillow"]


def test_pillow_is_declared_in_each_image_extra():
    groups = {group for group, _ in _pillow_requirements()}
    assert {"desktop", "gallery", "scene", "devices", "pdf"} <= groups, groups


def test_every_pillow_requirement_refuses_the_vulnerable_releases():
    found = _pillow_requirements()
    assert found, "no Pillow requirement found in pyproject.toml"
    bad = []
    for group, req in found:
        if req.marker is not None:
            bad.append(f"{group}: {req} (a marker can make the floor apply nowhere)")
            continue
        allowed = [v for v in VULNERABLE if req.specifier.contains(v, prereleases=True)]
        if allowed:
            bad.append(f"{group}: {req} allows {allowed}")
        if not any(req.specifier.contains(v, prereleases=True) for v in FIXED):
            bad.append(f"{group}: {req} admits no fixed release (probed {FIXED})")
    assert not bad, bad


def test_no_pil_fork_is_declared():
    forks = [f"{g}: {r}" for g, r in _requirements() if r.name.lower() in PIL_FORKS]
    assert not forks, f"a Pillow fork installs PIL without the 13.0.0 fixes: {forks}"
