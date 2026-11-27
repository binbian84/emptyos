#!/usr/bin/env python3
"""Flag a tier that ships an app whose HARD app dependency the tier does not ship.

`[requires] apps` is the load-time dependency list: the loader loads each one
first, and `_validate_dependencies` only WARNS to syslog when one is missing.
So an app whose hard dependency is absent from its tier still loads, and the
install it ships in has an unmet dependency that nobody sees. Measured
2026-11-23, before this check existed: 58 (tier, app, dependency) triples from
10 apps, with findings in 15 of the 17 tiers. Four of them were in `standard`,
the public release scope: three named a labs or dev-tier app no public clone
contains, and one named `dictionary`, which ships in `englishos` but not in
`standard`. `task` and `quick-action` in `core` named `projects` and `journal`.
Most were integrations already called inside try/except, i.e. `optional_apps`
declared as hard, and `projects -> github-connector` was reached only through a
dynamic dispatch. Two were real holes, both waived in release.toml as open
decisions: `task.add` has no fallback without `projects` (core-only tiers), and
`plekto`'s code workspace reads every file through `repo`, which it does not ship.

A tier member with no app on disk is a finding too. Nothing else catches it:
`check-tier-folder.py` walks folder -> tier for apps and tier -> disk only for
plugins, skills, engines and services.

Sibling of `check_tier_plugin_reach.py`, which asks the same question of an
app's declared PLUGINS and never reads `[requires] apps`.

WHAT COUNTS. Only `[requires] apps`. `optional_apps` is the declared statement
that the app degrades without the target, so it is never a finding; a
`call_app` in source that names an undeclared app is
`tests/test_unit_manifest_deps.py`'s business.

The fix for a finding is one of two, and which one is a reading of the code,
not of this report: if every use is guarded, move the id to `optional_apps`;
if the feature cannot work without it, add it to the tier. A deliberate gap is
waived inside the `[tiers.<name>]` block it applies to, as a whole comment:

    # tier-app-reach: ignore <app> <dependency> — <why>

Exit code 0 when clean, 1 when any finding (or an unreadable manifest).
"""

from __future__ import annotations

import argparse
import sys
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_tier_plugin_reach import _load_app_layout, resolve_tier, waivers  # noqa: E402
from scanner_lib import emit_json  # noqa: E402

REPO = Path(__file__).resolve().parent.parent

_MARKER = "# tier-app-reach: ignore "


class ManifestError(Exception):
    """A manifest this check cannot read. Raised, never skipped: a check that
    passes over what it cannot parse reports a clean tree it never looked at."""


def hard_app_deps(repo: Path) -> dict[str, list[str]]:
    """app id -> its `[requires] apps` list, for every app under `apps/`.

    `personal/` is left out: no tier lists a personal app (it is gitignored and
    never released), and leaving it out keeps the answer identical on this
    machine and on a fresh clone. An untracked scaffold elsewhere under `apps/`
    IS read, so a broken manifest there fails the gate locally only.
    """
    iter_app_dirs = _load_app_layout()
    out: dict[str, list[str]] = {}
    for app_id, app_dir in iter_app_dirs(repo / "apps", include_personal=False):
        mf = app_dir / "manifest.toml"
        try:
            with open(mf, "rb") as f:
                req = tomllib.load(f).get("requires", {})
        except (OSError, tomllib.TOMLDecodeError) as e:
            raise ManifestError(f"{mf}: {e}") from e
        deps = req.get("apps", [])
        if not isinstance(deps, list) or not all(isinstance(d, str) for d in deps):
            raise ManifestError(f"{mf}: [requires] apps must be a list of strings, got {deps!r}")
        out[app_id] = deps
    return out


def scan(repo: Path | None = None) -> tuple[list[dict], dict]:
    """Return (findings, counts). `counts` is the denominator a clean run
    reports, so a run that read nothing cannot pass for a clean one.

    A finding is `{tier, app, dependency}`; `dependency` is None when the tier
    names an app that has no manifest on disk. A waiver that excuses nothing
    (the gap was fixed, or it names a tier that does not exist) is a finding
    too, marked `stale_waiver`, so a closed decision cannot go on reading as
    an open one.
    """
    repo = repo or REPO
    with open(repo / "release.toml", "rb") as f:
        tiers = tomllib.load(f).get("tiers", {})
    waived = waivers(repo, _MARKER)
    deps = hard_app_deps(repo)

    findings: list[dict] = []
    applied: set[tuple[str, str, str]] = set()
    counts = {"tiers": 0, "apps": 0, "edges": 0, "waived": 0, "missing": 0}
    for tier in sorted(tiers):
        members = resolve_tier(tiers, tier, "apps")
        counts["tiers"] += 1
        for app_id in sorted(members):
            if app_id not in deps:
                counts["missing"] += 1
                findings.append({"tier": tier, "app": app_id, "dependency": None})
                continue
            counts["apps"] += 1
            for dep in deps[app_id]:
                counts["edges"] += 1
                if dep in members:
                    continue
                if (tier, app_id, dep) in waived:
                    counts["waived"] += 1
                    applied.add((tier, app_id, dep))
                    continue
                findings.append({"tier": tier, "app": app_id, "dependency": dep})
    for tier, app_id, dep in sorted(waived - applied):
        findings.append({"tier": tier, "app": app_id, "dependency": dep, "stale_waiver": True})
    return findings, counts


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    try:
        findings, counts = scan()
    except ManifestError as e:
        if args.json:
            return emit_json(False, "manifest_error", f"unreadable manifest: {e}")
        print(f"check-tier-app-reach: unreadable manifest: {e}")
        return 1

    read = (f"{counts['edges']} hard app dependencies of {counts['apps']} "
            f"tier memberships across {counts['tiers']} tiers")
    if counts["waived"]:
        read += f", {counts['waived']} waived"
    msg = (f"{len(findings)} tier membership problem(s) ({read})"
           if findings else f"every hard app dependency ships in its tier ({read})")
    if args.json:
        return emit_json(not findings, "tier_app_unreachable", msg,  # envelope() says "ok" when clean
                         {"findings": findings, "counts": counts})

    if not findings:
        print(f"check-tier-app-reach: OK — {msg}.")
        return 0

    print(f"{msg}. The app loads anyway, with an unmet dependency the loader "
          f"only logs.\n")
    by_tier: dict[str, list[dict]] = {}
    for f in findings:
        by_tier.setdefault(f["tier"], []).append(f)
    for tier, rows in by_tier.items():
        print(f"  [{tier}]")
        for r in rows:
            if r.get("stale_waiver"):
                what = f"has a waiver for {r['dependency']} that excuses nothing: delete it"
            elif r["dependency"]:
                what = f"requires {r['dependency']}"
            else:
                what = "is listed but has no app on disk"
            print(f"    {r['app']:22s} {what}")
    print("\nFix: if every use of the dependency is guarded, move it to the app's "
          "`optional_apps`; if the app cannot work without it, add it to the tier. "
          "A member with no app on disk is a typo or a deleted app: fix the tier.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
