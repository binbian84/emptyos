"""Both directions for `scripts/check_tier_app_reach.py`.

Every case builds a throwaway repo so each finding is produced on purpose
(`.claude/rules/audits.md` § Failure mode 3: a check green on a healthy tree has
proved nothing until it has been watched to fail). Each suppression case is
built so only the rule under test can be what suppresses it.

`test_exit_code_is_one_on_two_findings` uses two findings on purpose: on a
one-finding fixture `return 1` and `return len(findings)` cannot be told apart,
and the second is not a pass/fail answer (on POSIX it wraps to 0 at 256).
"""

from __future__ import annotations

import importlib.util
import json
import sys
import tomllib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))

_spec = importlib.util.spec_from_file_location(
    "check_tier_app_reach", REPO / "scripts" / "check_tier_app_reach.py")
chk = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(chk)


def _manifest(app_id: str, *, apps=(), optional=()) -> str:
    return (f'[app]\nid = "{app_id}"\n\n[requires]\n'
            f"apps = {json.dumps(list(apps))}\n"
            f"optional_apps = {json.dumps(list(optional))}\n")


def _repo(tmp_path: Path, release: str, apps: dict[str, str], *,
          track: str = "public/standard") -> Path:
    (tmp_path / "release.toml").write_text(release, encoding="utf-8")
    for app_id, manifest in apps.items():
        d = tmp_path / "apps" / Path(track) / app_id
        d.mkdir(parents=True)
        (d / "manifest.toml").write_text(manifest, encoding="utf-8")
    return tmp_path


def test_a_hard_dependency_the_tier_does_not_ship_is_a_finding(tmp_path):
    r = _repo(tmp_path, '[tiers.standard]\napps = ["a", "b"]\n\n[tiers.core]\napps = ["a"]\n',
              {"a": _manifest("a", apps=["b"]), "b": _manifest("b")})
    findings, _ = chk.scan(r)
    assert findings == [{"tier": "core", "app": "a", "dependency": "b"}]


def test_an_extension_track_app_is_read(tmp_path):
    # plekto's code -> repo lived under apps/extension/; a walk that read only
    # apps/public would have been clean.
    r = _repo(tmp_path, '[tiers.plekto]\napps = ["code"]\n',
              {"code": _manifest("code", apps=["repo"])}, track="extension/plekto")
    findings, counts = chk.scan(r)
    assert findings == [{"tier": "plekto", "app": "code", "dependency": "repo"}]
    assert counts["apps"] == 1


def test_the_same_tree_is_clean_once_the_tier_ships_it(tmp_path):
    r = _repo(tmp_path, '[tiers.standard]\napps = ["a", "b"]\n',
              {"a": _manifest("a", apps=["b"]), "b": _manifest("b")})
    findings, counts = chk.scan(r)
    assert findings == []
    assert counts["edges"] == 1  # the edge was read, not skipped


def test_an_optional_dependency_is_never_a_finding(tmp_path):
    r = _repo(tmp_path, '[tiers.standard]\napps = ["a"]\n',
              {"a": _manifest("a", optional=["b"]), "b": _manifest("b")})
    findings, counts = chk.scan(r)
    assert findings == []
    assert counts["edges"] == 0


def test_a_dependency_in_the_parent_tier_satisfies_the_child(tmp_path):
    r = _repo(tmp_path,
              '[tiers.core]\napps = ["b"]\n\n[tiers.standard]\nextends = "core"\napps = ["a"]\n',
              {"a": _manifest("a", apps=["b"]), "b": _manifest("b")})
    assert chk.scan(r)[0] == []


def test_a_dependency_in_the_child_does_not_satisfy_the_parent(tmp_path):
    # task-in-core requiring projects-in-standard: the shape the check exists for.
    r = _repo(tmp_path,
              '[tiers.core]\napps = ["a"]\n\n[tiers.standard]\nextends = "core"\napps = ["b"]\n',
              {"a": _manifest("a", apps=["b"]), "b": _manifest("b")})
    findings, _ = chk.scan(r)
    assert findings == [{"tier": "core", "app": "a", "dependency": "b"}]


def test_a_dependency_with_no_app_on_disk_is_still_a_finding(tmp_path):
    r = _repo(tmp_path, '[tiers.standard]\napps = ["a"]\n', {"a": _manifest("a", apps=["ghost"])})
    findings, _ = chk.scan(r)
    assert findings == [{"tier": "standard", "app": "a", "dependency": "ghost"}]


def test_a_tier_member_with_no_app_on_disk_is_a_finding(tmp_path):
    r = _repo(tmp_path, '[tiers.standard]\napps = ["a", "ghost-app"]\n', {"a": _manifest("a")})
    findings, counts = chk.scan(r)
    assert findings == [{"tier": "standard", "app": "ghost-app", "dependency": None}]
    assert counts["missing"] == 1 and counts["apps"] == 1


def test_a_waiver_in_the_tier_block_suppresses_only_that_tier(tmp_path):
    release = (
        '[tiers.core]\napps = ["a"]\n'
        "# tier-app-reach: ignore a b — fixture\n\n"
        '[tiers.labs]\napps = ["a"]\n'
    )
    r = _repo(tmp_path, release, {"a": _manifest("a", apps=["b"]), "b": _manifest("b")})
    findings, counts = chk.scan(r)
    assert findings == [{"tier": "labs", "app": "a", "dependency": "b"}]
    assert counts["waived"] == 1


def test_a_waiver_after_a_commented_table_header_does_not_excuse_the_tier_above(tmp_path):
    release = (
        '[tiers.standard]\napps = ["a"]\n\n'
        "[exclude]  # paths never shipped\n"
        "# tier-app-reach: ignore a b — sits under [exclude], not the tier\n"
        "paths = []\n"
    )
    r = _repo(tmp_path, release, {"a": _manifest("a", apps=["b"]), "b": _manifest("b")})
    findings, counts = chk.scan(r)
    assert findings == [{"tier": "standard", "app": "a", "dependency": "b"}]
    assert counts["waived"] == 0


@pytest.mark.parametrize("header", [
    '[tiers."labs"]',          # a quoted key: valid TOML, not a bare-key header
    "[ targets . x ]",         # spaced dots: valid TOML
    "[[targets.x]]  # array of tables",
])
def test_an_unrecognised_header_closes_the_tier_above(tmp_path, header):
    release = (
        '[tiers.core]\napps = ["a"]\n\n'
        f"{header}\n"
        "# tier-app-reach: ignore a b — sits under another table\n"
    )
    r = _repo(tmp_path, release, {"a": _manifest("a", apps=["b"]), "b": _manifest("b")})
    findings, counts = chk.scan(r)
    assert {"tier": "core", "app": "a", "dependency": "b"} in findings
    assert counts["waived"] == 0


def test_nothing_inside_a_multiline_string_is_a_header_or_a_waiver(tmp_path):
    release = (
        '[tiers.labs]\napps = ["a"]\ndescription = """\n'
        "# tier-app-reach: ignore a b — prose, not a waiver\n"
        "[tiers.core]\n"
        '"""\n\n'
        '[tiers.core]\napps = ["a"]\n'
    )
    r = _repo(tmp_path, release, {"a": _manifest("a", apps=["b"]), "b": _manifest("b")})
    findings, counts = chk.scan(r)
    assert {"tier": "labs", "app": "a", "dependency": "b"} in findings
    assert {"tier": "core", "app": "a", "dependency": "b"} in findings
    assert counts["waived"] == 0


def test_a_waiver_that_excuses_nothing_is_a_finding(tmp_path):
    release = ('[tiers.standard]\napps = ["a", "b"]\n'
               "# tier-app-reach: ignore a b — the gap was since fixed\n")
    r = _repo(tmp_path, release, {"a": _manifest("a", apps=["b"]), "b": _manifest("b")})
    findings, _ = chk.scan(r)
    assert findings == [{"tier": "standard", "app": "a", "dependency": "b", "stale_waiver": True}]


def test_a_waiver_under_a_sub_table_is_reported_not_silently_lost(tmp_path):
    release = ('[tiers.standard]\napps = ["a"]\n\n[tiers.standard.meta]\n'
               "# tier-app-reach: ignore a b — under the wrong header\n")
    r = _repo(tmp_path, release, {"a": _manifest("a", apps=["b"]), "b": _manifest("b")})
    findings, _ = chk.scan(r)
    assert {"tier": "standard", "app": "a", "dependency": "b"} in findings
    assert {"tier": "standard.meta", "app": "a", "dependency": "b", "stale_waiver": True} in findings


def test_the_plugin_checkers_marker_does_not_waive_an_app_finding(tmp_path):
    release = '[tiers.standard]\napps = ["a"]\n# tier-plugin-reach: ignore a b — wrong marker\n'
    r = _repo(tmp_path, release, {"a": _manifest("a", apps=["b"]), "b": _manifest("b")})
    findings, _ = chk.scan(r)
    assert findings == [{"tier": "standard", "app": "a", "dependency": "b"}]


def test_an_unreadable_manifest_fails_loudly(tmp_path):
    r = _repo(tmp_path, '[tiers.standard]\napps = ["a"]\n', {"a": '[app]\nid = "a"\n[requires\n'})
    with pytest.raises(chk.ManifestError):
        chk.scan(r)


def test_a_requires_apps_that_is_not_a_list_fails_loudly(tmp_path):
    r = _repo(tmp_path, '[tiers.standard]\napps = ["a"]\n',
              {"a": '[app]\nid = "a"\n\n[requires]\napps = "b"\n'})
    with pytest.raises(chk.ManifestError):
        chk.scan(r)


def test_an_unreadable_manifest_fails_the_gate_in_human_mode(tmp_path, monkeypatch, capsys):
    # The mode preflight runs: no --json.
    r = _repo(tmp_path, '[tiers.standard]\napps = ["a"]\n', {"a": '[app]\nid = "a"\n[requires\n'})
    monkeypatch.setattr(chk, "REPO", r)
    assert chk.main([]) == 1
    assert "unreadable manifest" in capsys.readouterr().out


def test_an_unreadable_manifest_under_json_is_still_one_envelope(tmp_path, monkeypatch, capsys):
    r = _repo(tmp_path, '[tiers.standard]\napps = ["a"]\n', {"a": '[app]\nid = "a"\n[requires\n'})
    monkeypatch.setattr(chk, "REPO", r)
    assert chk.main(["--json"]) == 1
    env = json.loads(capsys.readouterr().out)
    assert env["ok"] is False and env["code"] == "manifest_error"


def test_exit_code_is_one_on_two_findings(tmp_path, monkeypatch, capsys):
    r = _repo(tmp_path, '[tiers.standard]\napps = ["a"]\n',
              {"a": _manifest("a", apps=["b", "c"])})
    monkeypatch.setattr(chk, "REPO", r)
    assert chk.main([]) == 1
    out = capsys.readouterr().out
    assert "requires b" in out and "requires c" in out


def test_json_mode_reports_the_findings_and_fails(tmp_path, monkeypatch, capsys):
    r = _repo(tmp_path, '[tiers.standard]\napps = ["a"]\n', {"a": _manifest("a", apps=["b"])})
    monkeypatch.setattr(chk, "REPO", r)
    assert chk.main(["--json"]) == 1
    env = json.loads(capsys.readouterr().out)
    assert env["ok"] is False and env["code"] == "tier_app_unreachable"
    assert env["data"]["findings"] == [{"tier": "standard", "app": "a", "dependency": "b"}]


def test_clean_json_run_says_ok(tmp_path, monkeypatch, capsys):
    r = _repo(tmp_path, '[tiers.standard]\napps = ["a"]\n', {"a": _manifest("a")})
    monkeypatch.setattr(chk, "REPO", r)
    assert chk.main(["--json"]) == 0
    env = json.loads(capsys.readouterr().out)
    assert env["ok"] is True and env["code"] == "ok"


def test_clean_run_exits_zero_and_prints_its_denominator(tmp_path, monkeypatch, capsys):
    r = _repo(tmp_path, '[tiers.standard]\napps = ["a", "b"]\n',
              {"a": _manifest("a", apps=["b"]), "b": _manifest("b")})
    monkeypatch.setattr(chk, "REPO", r)
    assert chk.main([]) == 0
    assert "1 hard app dependencies of 2 tier memberships across 1 tiers" in capsys.readouterr().out


def test_the_live_tree_is_clean_and_every_membership_was_read():
    """The denominator is computed here a second way — the SDK's own
    `resolve_tier`, the manifests read straight off disk — so a walk that
    silently skips part of the tree cannot pass by also coming back clean."""
    from emptyos.sdk.release_tiers import resolve_tier

    findings, counts = chk.scan(REPO)
    assert findings == [], findings

    tiers = tomllib.loads((REPO / "release.toml").read_text(encoding="utf-8"))["tiers"]
    manifests = {}
    for mf in (REPO / "apps").rglob("manifest.toml"):
        rel = mf.relative_to(REPO / "apps").parts
        if rel[0] in {"personal", "_retired", "_example", "_catalog"} or "_retired" in rel:
            continue
        data = tomllib.loads(mf.read_text(encoding="utf-8"))
        app_id = (data.get("app") or {}).get("id")
        if app_id:
            manifests[app_id] = (data.get("requires") or {}).get("apps", [])
    want_apps = want_edges = 0
    for name in tiers:
        for app_id in resolve_tier(tiers, name, "apps"):
            if app_id in manifests:
                want_apps += 1
                want_edges += len(manifests[app_id])
    assert (counts["tiers"], counts["apps"], counts["edges"]) == (len(tiers), want_apps, want_edges)
