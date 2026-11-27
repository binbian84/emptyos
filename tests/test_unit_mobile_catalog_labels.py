"""An app's own translations of the labels it sends the phone ([i18n.<language>]), in the catalog."""
import asyncio
import os
from types import SimpleNamespace

import pytest

from emptyos.web import mobile_catalog as mc


def _manifest(tmp_path, app_id, i18n_toml="", mobile_toml=""):
    folder = tmp_path / app_id
    folder.mkdir(exist_ok=True)
    (folder / "manifest.toml").write_text(f'[app]\nid = "{app_id}"\n{mobile_toml}\n{i18n_toml}', encoding="utf-8")
    return SimpleNamespace(id=app_id, name=app_id, version="1", path=folder, parked=False,
                           provides={"web": {"prefix": f"/{app_id}"}}, raw={})


def _build(tmp_path, manifests, *, live=None, errored=frozenset(), operator=True):
    live = live or mc.LiveDeclarations()

    async def ensure(_app_id):
        return "not used"

    return asyncio.run(mc.assemble_catalog(
        manifests, live=live, instances={}, ensure_mounted=ensure, failed_loads={},
        data_dir=tmp_path / "data", is_operator=operator, logged={}, warn=lambda _m: None, errored=errored))


EXIT = '[i18n.zh]\n"🔴 Wilting %s" = "🔴 正在枯萎 %s"\n"Plant health" = "植物状况"\n'


def test_an_app_with_no_phone_screen_still_sends_its_labels(tmp_path):
    catalog = _build(tmp_path, [_manifest(tmp_path, "garden-log", EXIT)])
    assert catalog["apps"] == []
    assert catalog["labels"] == {"garden-log": {"zh": {"🔴 Wilting %s": "🔴 正在枯萎 %s", "Plant health": "植物状况"}}}
    assert catalog["errors"] == []


def test_labels_change_the_version_and_a_pc_without_any_serves_the_same_document(tmp_path):
    plain = _build(tmp_path, [_manifest(tmp_path, "task")])
    assert "labels" not in plain
    assert plain["version"] == mc.build_catalog([], [], None)["version"], "unchanged for a PC that declares none"
    with_labels = _build(tmp_path, [_manifest(tmp_path, "garden-log", EXIT)])
    assert with_labels["version"] != plain["version"]


def test_an_edited_table_is_served_without_a_restart(tmp_path):
    live = mc.LiveDeclarations()
    app = _manifest(tmp_path, "garden-log", EXIT)
    assert _build(tmp_path, [app], live=live)["labels"]["garden-log"]["zh"]["Plant health"] == "植物状况"
    path = app.path / "manifest.toml"
    path.write_text(path.read_text(encoding="utf-8").replace("植物状况", "植物还好吗"), encoding="utf-8")
    later = path.stat().st_mtime_ns + 5_000_000_000
    os.utime(path, ns=(later, later))
    assert _build(tmp_path, [app], live=live)["labels"]["garden-log"]["zh"]["Plant health"] == "植物还好吗"


def test_a_half_saved_manifest_keeps_the_last_good_labels(tmp_path):
    live = mc.LiveDeclarations()
    app = _manifest(tmp_path, "garden-log", EXIT)
    _build(tmp_path, [app], live=live)
    path = app.path / "manifest.toml"
    path.write_text('[app]\nid = "garden-log"\n[i18n.zh\n', encoding="utf-8")  # mid-save, not TOML
    later = path.stat().st_mtime_ns + 5_000_000_000
    os.utime(path, ns=(later, later))
    catalog = _build(tmp_path, [app], live=live)
    assert catalog["labels"]["garden-log"]["zh"]["Plant health"] == "植物状况"
    assert any("cannot be read" in e["error"] for e in catalog["errors"])


@pytest.mark.parametrize("table, why", [
    ('[i18n.zh]\n"Label %s" = "标签"\n', "keep the label's %s gaps"),
    ('[i18n.zh]\n"%s" = "%s"\n', "words besides its gaps"),
    ('[i18n.zh]\n" Padded" = "有空格"\n', "no surrounding spaces"),
    ('[i18n.zh]\n"Bent" = "\\u202E反"\n', "plain text"),
    ('[i18n.zh]\n"Split" = "分\\n行"\n', "plain text"),
    ('[i18n.zh]\n"Number" = 3\n', "must be text"),
    ('[i18n.chinese]\n"Label" = "标签"\n', "two- or three-letter code"),
    ('[i18n.en]\n"Label" = "Another label"\n', "written in English"),
    ('[i18n]\nzh = "标签"\n', "table of label = translation"),
])
def test_one_bad_entry_withholds_the_apps_whole_table(tmp_path, table, why):
    good = '"Plant health" = "植物状况"\n'
    text = table if table.startswith("[i18n]") else table + good
    catalog = _build(tmp_path, [_manifest(tmp_path, "garden-log", text)])
    assert "labels" not in catalog, "half a table is never sent"
    assert any(why in e["error"] for e in catalog["errors"]), catalog["errors"]


def test_a_table_too_long_is_refused(tmp_path):
    rows = "".join(f'"Label {chr(97 + i % 26)}{chr(97 + i // 26)}" = "标签"\n' for i in range(mc._MAX_LABELS + 1))
    catalog = _build(tmp_path, [_manifest(tmp_path, "big", "[i18n.zh]\n" + rows)])
    assert "labels" not in catalog and "more than" in catalog["errors"][0]["error"]


def test_each_apps_words_are_kept_apart_so_one_cannot_relabel_another(tmp_path):
    first = _manifest(tmp_path, "alpha", '[i18n.zh]\n"Delete" = "删除"\n')
    second = _manifest(tmp_path, "beta", '[i18n.zh]\n"Delete" = "归档"\n')
    catalog = _build(tmp_path, [second, first])
    assert catalog["labels"] == {"alpha": {"zh": {"Delete": "删除"}}, "beta": {"zh": {"Delete": "归档"}}}
    assert catalog["errors"] == [], "two apps meaning different things by one word is not an error"


def test_an_app_that_failed_to_start_sends_no_labels(tmp_path):
    catalog = _build(tmp_path, [_manifest(tmp_path, "garden-log", EXIT)], errored=frozenset({"garden-log"}))
    assert "labels" not in catalog


def test_outside_operator_posture_the_reason_is_withheld(tmp_path):
    catalog = _build(tmp_path, [_manifest(tmp_path, "garden-log", '[i18n.zh]\n"Label %s" = "标签"\n')], operator=False)
    assert catalog["errors"] == [{"app": "garden-log", "error": "not available"}]
