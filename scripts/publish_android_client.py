"""Publish the built Android client so installed phones can update themselves.

Copies the debug APK that Gradle built into ``data/mobile-client/`` and writes
``client.json`` beside it (version, size, SHA-256). The daemon reads that file on
every catalog sync, so a published build is offered at the phone's next sync with
no daemon restart. The daemon never builds: build first, then publish.

    python scripts/publish_android_client.py            # publish what is built
    python scripts/publish_android_client.py --dry-run  # show what would be published

A phone installs an update only when its version code is higher than its own and
the package is signed with the same key, so build every published version on the
same machine (or with the same keystore).

Earlier packages stay in ``data/mobile-client/`` (about 13 MB each). Nothing reads
them once ``client.json`` names a newer one; remove them by hand when you like.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from emptyos.runtime.atomic_io import atomic_write_bytes, atomic_write_text  # noqa: E402

BUILD = ROOT / "clients/android/app/build/outputs/apk/debug"
APPLICATION_ID = "net.emptyos.mobile"


def built_release(build_dir: Path) -> tuple[Path, int, str]:
    """The APK Gradle last built, with the version Gradle recorded for it."""
    metadata = build_dir / "output-metadata.json"
    if not metadata.is_file():
        raise SystemExit("No Android build found. Build it first: gradlew :app:assembleDebug")
    data = json.loads(metadata.read_text(encoding="utf-8"))
    if data.get("applicationId") != APPLICATION_ID:
        raise SystemExit("The build output is not the EmptyOS Android client")
    elements = data.get("elements") or []
    if len(elements) != 1:
        raise SystemExit("Expected exactly one APK in the build output")
    code, name, output = elements[0].get("versionCode"), elements[0].get("versionName"), elements[0].get("outputFile")
    if not isinstance(code, int) or isinstance(code, bool) or code <= 0:
        raise SystemExit("The build has no usable version code")
    if not isinstance(name, str) or not re.fullmatch(r"[0-9A-Za-z][0-9A-Za-z.-]*", name):
        raise SystemExit("The build has no usable version name")
    apk = build_dir / str(output)
    if not apk.is_file():
        raise SystemExit("The APK named by the build metadata is missing; rebuild")
    return apk, code, name


def publish(build_dir: Path, target: Path, *, dry_run: bool = False) -> dict:
    apk, code, name = built_release(build_dir)
    content = apk.read_bytes()
    info = {"file": f"emptyos-{name}-{code}.apk", "version_code": code, "version_name": name,
            "sha256": hashlib.sha256(content).hexdigest(), "size": len(content)}
    previous = None
    try:
        previous = json.loads((target / "client.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    different_build = (f"A different build is already published as version code {code}. "
                       "Raise versionCode and rebuild so installed phones receive it")
    published = previous.get("version_code") if isinstance(previous, dict) else None
    if isinstance(published, int) and not isinstance(published, bool):
        if published > code:
            raise SystemExit(f"Version {previous.get('version_name')} (code {published}) is already "
                             f"published; phones never downgrade. Raise versionCode above it and rebuild")
        if published == code and previous.get("sha256") != info["sha256"]:
            # Phones that already hold this version code would never see the difference.
            raise SystemExit(different_build)
    package = target / info["file"]
    already_there = package.is_file() and hashlib.sha256(package.read_bytes()).hexdigest() == info["sha256"]
    if package.exists() and not already_there:
        # Also holds when client.json is missing or unreadable: the package name carries the code.
        raise SystemExit(different_build)
    if dry_run:
        return info
    target.mkdir(parents=True, exist_ok=True)
    # The package lands first; client.json naming it is the switch that makes it current.
    # An identical package is left alone: a phone may be downloading it right now.
    if not already_there:
        atomic_write_bytes(package, content)
    atomic_write_text(target / "client.json", json.dumps(info, indent=2) + "\n")
    return info


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true", help="show what would be published, write nothing")
    args = parser.parse_args()
    info = publish(BUILD, ROOT / "data" / "mobile-client", dry_run=args.dry_run)
    verb = "Would publish" if args.dry_run else "Published"
    print(f"{verb} {info['version_name']} (code {info['version_code']}), {info['size']} bytes, sha256 {info['sha256']}")


if __name__ == "__main__":
    main()
