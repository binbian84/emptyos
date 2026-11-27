"""check_mobile_shapes.py refuses what the daemon would refuse, and passes what it would publish."""
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("check_mobile_shapes", ROOT / "scripts/check_mobile_shapes.py")
checker = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(checker)

LIST = """
[provides.mobile]
kind = "list"
path = "/api/list"
title_field = "text"
"""


def _app(root, app_id, mobile, source, folder=None, prefix=None):
    directory = root / "apps" / (folder or f"public/standard/{app_id}")
    directory.mkdir(parents=True)
    (directory / "manifest.toml").write_text(
        f'[app]\nid = "{app_id}"\nname = "{app_id.title()}"\n\n[provides.web]\nprefix = "/{prefix or app_id}"\n{mobile}',
        encoding="utf-8")
    (directory / "app.py").write_text(source, encoding="utf-8")
    return directory


GET_LIST = 'class A:\n    @web_route("GET", "/api/list")\n    async def api_list(self, request):\n        return []\n'


def _only(findings):
    assert len(findings) == 1, findings
    return findings[0]


def test_healthy_tree_is_clean_and_actually_read_declarations():
    # The shipped apps only: a private app on this machine is not this test's business.
    accepted, findings = checker.check_tree(ROOT, "apps/public")
    assert findings == []
    # A clean run that read nothing would prove nothing: the shipped apps declare both kinds.
    kinds = {entry["entry"]["kind"] for entry in accepted}
    assert {"list", "native"} <= kinds
    assert {"task", "reader"} <= {entry["app"] for entry in accepted}


def test_a_list_over_a_registered_route_is_accepted(tmp_path):
    _app(tmp_path, "notes", LIST, GET_LIST)
    accepted, findings = checker.check_tree(tmp_path)
    assert findings == []
    assert accepted[0]["entry"]["path"] == "/notes/api/list"


@pytest.mark.parametrize("source, reason", [
    ("class A:\n    pass\n", "not registered"),                                   # no such route
    (GET_LIST.replace('"GET"', '"POST"'), "not registered"),                       # wrong method
    (GET_LIST.replace('"/api/list")', '"/api/list", operator=True)'), "user route"),  # operator-only
    (GET_LIST.replace("/api/list", "/api/other"), "not registered"),               # another path
])
def test_a_list_the_phone_could_not_fetch_is_a_finding(tmp_path, source, reason):
    _app(tmp_path, "notes", LIST, source)
    accepted, findings = checker.check_tree(tmp_path)
    assert accepted == []
    assert reason in _only(findings)["error"]
    assert _only(findings)["app"] == "notes"


def test_the_route_may_live_in_a_helper_module(tmp_path):
    directory = _app(tmp_path, "notes", LIST, "class A:\n    pass\n")
    (directory / "listing.py").write_text(GET_LIST, encoding="utf-8")
    assert checker.check_tree(tmp_path)[1] == []


@pytest.mark.parametrize("mobile, reason", [
    ('\n[provides.mobile]\nkind = "kanban"\n', "kind"),
    ('\n[provides.mobile]\nkind = "native"\nentry = "reader"\n', "belongs to"),
    (LIST.replace('"text"', '"../text"'), "title_field"),
    (LIST.replace("/api/list", "https://elsewhere.example/x"), "same-app"),
])
def test_a_declaration_the_daemon_would_refuse_is_a_finding(tmp_path, mobile, reason):
    _app(tmp_path, "notes", mobile, GET_LIST)
    assert reason in _only(checker.check_tree(tmp_path)[1])["error"]


def test_an_unparseable_manifest_that_declares_a_shape_is_a_finding_not_a_silent_pass(tmp_path):
    directory = _app(tmp_path, "notes", LIST, GET_LIST)
    (directory / "manifest.toml").write_text('[app]\nid = "notes"\n[provides.mobile]\nkind = "list\n', encoding="utf-8")
    assert "not valid TOML" in _only(checker.check_tree(tmp_path)[1])["error"]


def test_apps_without_a_declaration_and_retired_apps_are_not_reported(tmp_path):
    _app(tmp_path, "plain", "", GET_LIST)
    _app(tmp_path, "old", '\n[provides.mobile]\nkind = "kanban"\n', GET_LIST, folder="_retired/old")
    assert checker.check_tree(tmp_path) == ([], [])


def test_exit_code_follows_findings(tmp_path, monkeypatch, capsys):
    _app(tmp_path, "one", LIST, "class A:\n    pass\n")
    _app(tmp_path, "two", LIST, "class A:\n    pass\n")
    monkeypatch.setattr(checker, "ROOT", tmp_path)
    assert checker.main([]) == 1          # two findings, still exit 1
    assert "2 finding(s)" in capsys.readouterr().out
    (tmp_path / "apps/public/standard/one/app.py").write_text(GET_LIST, encoding="utf-8")
    (tmp_path / "apps/public/standard/two/app.py").write_text(GET_LIST, encoding="utf-8")
    assert checker.main([]) == 0
    assert "2 declaration(s) accepted" in capsys.readouterr().out


@pytest.mark.parametrize("source", [
    # commented out
    'class A:\n    # @web_route("GET", "/api/list")\n    pass\n',
    # operator-only, with a nested call before the flag
    'class A:\n    @web_route("GET", "/api/list", dep=make(), operator=True)\n    async def x(self, r): ...\n',
])
def test_text_that_is_not_a_user_route_does_not_pass_for_one(tmp_path, source):
    _app(tmp_path, "notes", LIST, source)
    assert len(checker.check_tree(tmp_path)[1]) == 1


def test_a_route_in_the_apps_own_tests_folder_is_not_the_apps_route(tmp_path):
    directory = _app(tmp_path, "notes", LIST, "class A:\n    pass\n")
    (directory / "tests").mkdir()
    (directory / "tests" / "test_x.py").write_text(GET_LIST, encoding="utf-8")
    assert "not registered" in _only(checker.check_tree(tmp_path)[1])["error"]


def test_live_check_reads_the_catalog_and_each_list(monkeypatch):
    replies = {
        "/api/mobile/catalog": {"apps": [
            {"id": "good", "mobile": {"kind": "list", "path": "/good/api/list", "title_field": "text"}},
            {"id": "norows", "mobile": {"kind": "list", "path": "/norows/api/list", "title_field": "text"}},
            {"id": "wrong", "mobile": {"kind": "list", "path": "/wrong/api/list", "title_field": "text"}},
            {"id": "notlist", "mobile": {"kind": "list", "path": "/notlist/api/list", "title_field": "text"}},
            {"id": "reader", "mobile": {"kind": "native", "entry": "reader"}},
        ], "errors": [{"app": "bad", "error": "mobile kind must be 'list' or 'native'"}]},
        "/good/api/list": [{"text": "a"}], "/norows/api/list": [],
        "/wrong/api/list": [{"title": "a"}], "/notlist/api/list": {"error": "x"},
    }
    asked = []

    class Reply:
        def __init__(self, body): self.body = body
        def __enter__(self): return self
        def __exit__(self, *exc): return False
        def read(self): return __import__("json").dumps(self.body).encode()

    def urlopen(request, timeout=0):
        asked.append((request.full_url, request.get_header("Authorization")))
        return Reply(replies[request.full_url.removeprefix("http://127.0.0.1:9")])

    monkeypatch.setattr(checker.urllib.request, "urlopen", urlopen)
    findings = {f["app"]: f["error"] for f in checker.check_live("http://127.0.0.1:9", "tok")}
    assert set(findings) == {"bad", "wrong", "notlist"}
    assert "daemon refused" in findings["bad"] and "title field" in findings["wrong"] and "array" in findings["notlist"]
    assert all(header == "Bearer tok" for _, header in asked)
    # A reply that is not a catalog is one finding, not a traceback.
    replies["/api/mobile/catalog"] = ["unexpected"]
    assert len(checker.check_live("http://127.0.0.1:9", "")) == 1
