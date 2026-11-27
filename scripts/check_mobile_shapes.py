#!/usr/bin/env python
"""Check every app's `[provides.mobile]` declaration before a phone meets it.

An app reaches the Android client by declaring a mobile shape in its manifest. The
daemon validates the declaration when a phone syncs and refuses a bad one, so the
app simply never appears on the phone. This check finds that on the PC, at the
time the declaration is written:

    python scripts/check_mobile_shapes.py           # every declaration in the tree
    python scripts/check_mobile_shapes.py --live    # also fetch each list route

**One validator.** The rules are not restated here: each declaration goes through
`emptyos.web.mobile_catalog.mobile_entry`, the function the daemon itself uses.
The routes an app registers are read from its source (`@web_route("GET", …)`),
so no daemon is needed for the static half.

**--live** asks the running daemon for its catalog and then fetches each list
route, checking what only a real response can show: the route answers with an
array, and its rows carry the declared title field. It reads, never writes.

Gates on a refused declaration (0 on a healthy tree). A list route whose rows
lack the title field is reported by `--live` only, since it needs data.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from emptyos.web.mobile_catalog import SHAPE_PROTOCOL, mobile_entry  # noqa: E402

# A decorator at the start of a line (so not one inside a comment), read to the end of that
# line: every `@web_route` in the tree is written on one line. `rest` is the whole remainder,
# so `operator=True` is seen even after a nested call.
_ROUTE = re.compile(
    r"""^[ \t]*@web_route\(\s*["'](?P<method>[A-Za-z]+)["']\s*,\s*["'](?P<path>[^"']+)["'](?P<rest>[^\n]*)$""",
    re.MULTILINE)
_NOT_APP_CODE = {"tests", "_retired", "__pycache__"}


class _SourceRoutes:
    """The routes an app's source registers, shaped like a loaded app instance.

    Read from text, so two things can still read as a route that the daemon would not
    mount: a decorator inside a multi-line string, and one in a helper module the app never
    binds. The daemon's own check at sync time is the final word; this one is the early one.
    """

    def __init__(self, app_dir: Path) -> None:
        self._routes: list[dict] = []
        for source in sorted(app_dir.rglob("*.py")):
            if _NOT_APP_CODE.intersection(source.relative_to(app_dir).parts[:-1]):
                continue
            try:
                text = source.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            for match in _ROUTE.finditer(text):
                self._routes.append({
                    "method": match["method"], "path": match["path"],
                    "operator": bool(re.search(r"operator\s*=\s*True", match["rest"])),
                    "idempotent": bool(re.search(r"idempotent\s*=\s*True", match["rest"])),
                })

    def get_web_methods(self):
        return [(route, None) for route in self._routes]


def declarations(root: Path, subtree: str = "apps"):
    """Yield (manifest path, parsed manifest) for every app that declares a mobile shape."""
    for path in sorted((root / subtree).rglob("manifest.toml")):
        if "_retired" in path.parts or "_catalog" in path.parts:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        try:
            data = tomllib.loads(text)
        except tomllib.TOMLDecodeError:
            # Not silently "no declaration": a manifest that mentions one and cannot be
            # parsed is a declaration that will not reach the phone.
            if "[provides.mobile" in text:
                yield path, None
            continue
        provides = data.get("provides")
        if isinstance(provides, dict) and "mobile" in provides and isinstance(data.get("app"), dict):
            yield path, data


def check_tree(root: Path, subtree: str = "apps") -> tuple[list[dict], list[dict]]:
    """Validate every declaration under ``root/subtree``. Returns (accepted entries, findings)."""
    accepted, findings = [], []
    for path, data in declarations(root, subtree):
        if data is None:
            findings.append({"app": path.parent.name, "file": path.relative_to(root).as_posix(),
                             "error": "manifest.toml declares a mobile shape but is not valid TOML"})
            continue
        app = data["app"]
        manifest = SimpleNamespace(id=app.get("id", ""), name=app.get("name", app.get("id", "")),
                                   provides=data["provides"])
        entry, error = mobile_entry(manifest, _SourceRoutes(path.parent))
        where = path.relative_to(root).as_posix()
        if error:
            findings.append({"app": manifest.id, "file": where, "error": error})
        elif entry:
            accepted.append({"app": manifest.id, "file": where, "entry": entry})
    return accepted, findings


def check_live(base_url: str, token: str) -> list[dict]:
    """Ask a running daemon what it publishes and fetch each list route."""
    def get(path: str):
        request = urllib.request.Request(base_url + path, headers={"Authorization": f"Bearer {token}"} if token else {})
        with urllib.request.urlopen(request, timeout=20) as response:
            return json.loads(response.read())

    findings = []
    catalog = get("/api/mobile/catalog")
    if not isinstance(catalog, dict) or not isinstance(catalog.get("apps"), list):
        return [{"app": "-", "error": "the daemon's catalog reply is not in the expected form"}]
    for problem in catalog.get("errors") or []:
        if not isinstance(problem, dict):
            continue
        reason = problem.get("error")
        if reason == "not available":
            reason = "reason withheld (the daemon is not in operator posture; read its system log)"
        findings.append({"app": problem.get("app"), "error": f"daemon refused it: {reason}"})
    for row in catalog["apps"]:
        mobile = row.get("mobile") if isinstance(row, dict) else None
        if not isinstance(mobile, dict) or mobile.get("kind") != "list":
            continue
        # The path is appended to the daemon's address with the token attached, so it must be
        # a plain path and nothing that could redirect the request (such as "@host/…").
        plain_path = isinstance(mobile.get("path"), str) and re.fullmatch(r"/[A-Za-z0-9_/-]+", mobile["path"])
        if not plain_path or not isinstance(mobile.get("title_field"), str):
            findings.append({"app": row.get("id"), "error": "published list entry lacks a path or title field"})
            continue
        try:
            rows = get(mobile["path"])
        except (urllib.error.URLError, ValueError, OSError) as exc:
            findings.append({"app": row.get("id"), "error": f"GET {mobile['path']} failed: {type(exc).__name__}"})
            continue
        if not isinstance(rows, list):
            findings.append({"app": row.get("id"), "error": f"GET {mobile['path']} did not return an array"})
        elif rows and not all(isinstance(item, dict) and mobile["title_field"] in item for item in rows):
            findings.append({"app": row.get("id"),
                             "error": f"rows of {mobile['path']} lack the title field '{mobile['title_field']}'"})
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--live", action="store_true", help="also check against the running daemon")
    parser.add_argument("--base-url", default="", help="daemon address for --live (default: from emptyos.toml)")
    args = parser.parse_args(argv)

    accepted, findings = check_tree(ROOT)
    if args.live:
        config = {}
        try:
            config = tomllib.loads((ROOT / "emptyos.toml").read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError):
            pass
        network = config.get("network") or {}
        base = (args.base_url or f"http://127.0.0.1:{network.get('port', 9000)}").rstrip("/")
        # This machine's token is only ever sent to this machine.
        local = re.fullmatch(r"http://(127\.0\.0\.1|localhost)(:\d+)?", base) is not None
        try:
            findings += check_live(base, str(network.get("auth_token") or "") if local else "")
        except (urllib.error.URLError, ValueError, OSError) as exc:
            findings.append({"app": "-", "error": f"daemon catalog not reachable ({type(exc).__name__}); "
                                                  "is it running a build with /api/mobile/catalog?"})

    for finding in findings:
        print(f"  - {finding.get('app')}: {finding['error']}" + (f"  [{finding['file']}]" if finding.get("file") else ""))
    kinds = sorted({a["entry"]["kind"] for a in accepted})
    print(f"check_mobile_shapes: {len(accepted)} declaration(s) accepted ({', '.join(kinds) or 'none'}), "
          f"{len(findings)} finding(s); shape protocol {SHAPE_PROTOCOL}")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
