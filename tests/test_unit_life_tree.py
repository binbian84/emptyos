"""Unit tests for the life-tree core (``scripts/build_life_tree.py``).

Daemon-free and vault-free: every case builds its own tiny graph, so these run in
CI without :9000 and without touching anyone's notes.

The validator is the reason this file exists. A checker sitting at zero findings
on a healthy tree has proved nothing until it has been watched going red for each
shape it claims to cover, so every validation case below asserts the *red*
direction, not just that a good graph passes.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))


def _core():
    spec = importlib.util.spec_from_file_location(
        "_life_tree_core", REPO / "scripts" / "build_life_tree.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


core = _core()

CFG = {
    "fade_months": 6,
    "now": "2026-08-17",
    "eras": [{"id": "past"}, {"id": "now"}],
    "palaces": [{"id": "a"}, {"id": "b"}],
}


def node(nid, **kw):
    base = {
        "id": nid, "title": nid.title(), "palace": "a", "era": "now", "status": "",
        "date": "", "requires": [], "forecloses": [], "ref": "", "evidence": "",
        "inner": "", "touched": "", "body": "", "_file": Path(f"{nid}.md"),
    }
    base.update(kw)
    return base


def states(nodes, cfg=CFG):
    return {k: v["state"] for k, v in core.compute_states(nodes, cfg).items()}


# ── state derivation ─────────────────────────────────────────────────────────


def test_available_when_every_prerequisite_is_done():
    s = states([node("a", status="done"), node("b", requires=["a"])])
    assert s["b"] == "available"


def test_locked_while_any_prerequisite_is_unmet():
    s = states([node("a", status="done"), node("x"), node("b", requires=["a", "x"])])
    assert s["b"] == "locked"


def test_active_prerequisite_does_not_unlock():
    """`active` means in progress, not acquired — it must not open what it gates."""
    s = states([node("a", status="active"), node("b", requires=["a"])])
    assert s["b"] == "locked"


def test_a_fired_choice_forecloses_its_targets():
    s = states([node("a", status="done", forecloses=["b"]), node("b")])
    assert s["b"] == "foreclosed"


def test_an_unfired_choice_forecloses_nothing():
    """The option being *available* must not pre-emptively close what it would."""
    s = states([node("a", forecloses=["b"]), node("b")])
    assert s["a"] == "available" and s["b"] != "foreclosed"


def test_foreclosure_outranks_done():
    """Spending an asset un-acquires it; the other precedence hid that entirely."""
    s = states([node("spend", status="done", forecloses=["fund"]),
                node("fund", status="done")])
    assert s["fund"] == "foreclosed"


def test_enables_is_the_reverse_of_requires():
    st = core.compute_states([node("a", status="done"), node("b", requires=["a"])], CFG)
    assert st["a"]["enables"] == ["b"]
    assert st["b"]["closed_by"] == []


# ── 熏習 decay ───────────────────────────────────────────────────────────────


def test_done_node_fades_once_unreinforced_past_the_threshold():
    s = states([node("skill", status="done", touched="2026-01")])   # ~7.5mo
    assert s["skill"] == "fading"


def test_recently_touched_node_does_not_fade():
    s = states([node("skill", status="done", touched="2026-07")])   # ~1.5mo
    assert s["skill"] == "done"


def test_decay_needs_an_explicit_touch_stamp():
    """A finished past event is not 'unpractised' — a place lived never fades."""
    s = states([node("place", status="done", date="1984")])
    assert s["place"] == "done"


# ── scenario ─────────────────────────────────────────────────────────────────


def test_scenario_reports_what_a_choice_opens_and_closes():
    nodes = [node("gate", forecloses=["kept"]), node("kept"), node("after", requires=["gate"])]
    d = core.scenario_delta(nodes, CFG, ["gate"])
    assert [r["id"] for r in d["closed"]] == ["kept"]
    assert [r["id"] for r in d["opened"]] == ["after"]


def test_scenario_never_mutates_the_caller_s_nodes():
    """It answers a hypothetical; a projection must not become recorded fact."""
    nodes = [node("gate", forecloses=["kept"]), node("kept")]
    core.scenario_delta(nodes, CFG, ["gate"])
    assert nodes[0]["status"] == "" and nodes[1]["status"] == ""


def test_scenario_excludes_the_taken_nodes_from_the_delta():
    nodes = [node("gate"), node("after", requires=["gate"])]
    d = core.scenario_delta(nodes, CFG, ["gate"])
    assert "gate" not in [r["id"] for r in d["moved"]]


# ── validation: every case asserts the RED direction ─────────────────────────


def _findings(nodes, vault=None):
    return core.validate(nodes, CFG, vault or REPO)


def test_healthy_graph_is_silent():
    assert _findings([node("a", status="done"), node("b", requires=["a"])]) == []


@pytest.mark.parametrize(
    "bad, expect",
    [
        (node("b", requires=["ghost"]), "dangling edge"),
        (node("b", forecloses=["ghost"]), "dangling edge"),
        (node("b", palace="nope"), "unknown palace"),
        (node("b", era="nope"), "unknown era"),
        (node("b", status="banana"), "unknown status"),
        (node("b", status="available"), "is derived"),
        (node("b", date="March-ish"), "unparseable date"),
        (node("b", ref="no/such/file.md"), "ref does not resolve"),
    ],
)
def test_validator_catches_each_authoring_mistake(bad, expect):
    hits = [f for f in _findings([bad]) if expect in f]
    assert hits, f"validator stayed silent on {expect!r}"


def test_validator_catches_a_cycle():
    nodes = [node("a", requires=["b"]), node("b", requires=["a"])]
    assert any("cycle" in f for f in _findings(nodes))


def test_validator_catches_a_duplicate_id():
    assert any("duplicate id" in f for f in _findings([node("a"), node("a")]))


# ── layout ───────────────────────────────────────────────────────────────────


def test_nodes_in_one_cell_get_distinct_slots():
    """Overlapping slots stack nodes on top of each other in every renderer."""
    st = core.layout(core.compute_states([node("a"), node("b"), node("c")], CFG), CFG)
    slots = sorted(s["pos"]["slot"] for s in st.values())
    assert slots == [0, 1, 2]


def test_layout_separates_distinct_palaces_into_distinct_lanes():
    st = core.layout(core.compute_states([node("a"), node("b", palace="b")], CFG), CFG)
    assert st["a"]["pos"]["lane"] != st["b"]["pos"]["lane"]


# ── frontmatter coercion ─────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "raw, want",
    [
        (["x", "y"], ["x", "y"]),
        ("x, y", ["x", "y"]),
        ("", []),
        ("[]", []),          # an empty YAML list reads back as the string "[]"
        (None, []),
        ([" x ", ""], ["x"]),
    ],
)
def test_list_fields_coerce_at_the_boundary(raw, want):
    assert core._as_list(raw) == want


def test_prose_drops_what_the_panel_renders_from_its_own_fields():
    body = "---\n---\n# Title\n\nReal prose.\n\nSource: [[a/b.md]]\n"
    assert core._prose(core.strip_frontmatter(body)) == "Real prose."


# ── "now" is today unless the config pins a date ─────────────────────────────
# A pinned `now` in _tree.md froze fading on that day. With no pin, fading must
# follow the calendar, and the payload says which date it used.


@pytest.fixture
def today_is(monkeypatch):
    import datetime as _dt

    def _set(y, m, d):
        class _Day(_dt.date):
            @classmethod
            def today(cls):
                return _dt.date(y, m, d)
        monkeypatch.setattr(core, "date", _Day)
    return _set


def test_with_no_pin_fading_follows_today(today_is):
    cfg = {k: v for k, v in CFG.items() if k != "now"}
    nodes = [node("a", status="done", touched="2026-01")]
    today_is(2026, 5, 1)
    assert states(nodes, cfg)["a"] == "done", "4 months untouched: not yet fading"
    today_is(2026, 11, 10)
    assert states(nodes, cfg)["a"] == "fading", "10 months untouched: fading"


def test_a_pinned_now_still_wins_and_the_payload_names_the_date(today_is):
    today_is(2030, 1, 1)
    nodes = [node("a", status="done", touched="2026-01")]
    assert states(nodes)["a"] == "fading"  # CFG pins 2026-08-17: 7 months > 6
    assert core.graph_payload({}, CFG, [])["as_of"] == "2026-08-17"
    cfg = {k: v for k, v in CFG.items() if k != "now"}
    assert core.graph_payload({}, cfg, [])["as_of"] == "2030-01-01"


# ── clock: links a node to one register row ──────────────────────────────────


def _register_vault(tmp_path, table):
    (tmp_path / "30_Resources" / "EmptyOS").mkdir(parents=True)
    (tmp_path / core.VAULT_MAP_REL).write_text(
        '[life-plan]\nclock_register = "reg.md"\n', encoding="utf-8")
    (tmp_path / "reg.md").write_text(table, encoding="utf-8")
    return tmp_path


# Neutral rows. Every trap is a place a clock string sits that must NOT count:
# a non-clock column (来源), a table under an unrelated heading, a separator.
REGISTER = (
    "## 截止型时钟\n\n| 最晚动手 | 截止 | 时钟（说明） | 来源 |\n| --- | --- | --- | --- |\n"
    "| 2031-01-01 | 2031-02-01 | **提交表格**；同日复盘 | [[note]] 提交表格 · 年检 |\n"
    "| 2031-03-01 | 2031-03-15 | 年检 [[car\\|车辆]] 预约 | — |\n"
    "| 2031-04-01 | 2031-04-30 | [[ref|样本]] 提交 | — |\n"
    "| 2031-05-01 | 2031-05-10 | 甲 \\| 乙 | — |\n\n"
    "## 预算型时钟\n\n| 预算 | 额度 | 状态 |\n|--|--|--|\n"
    "| **外出**天数 | ≤30 天 | — |\n\n"
    "## 归档\n\n| 时钟 | 截止 |\n| --- | --- |\n"
    "| 提交表格 | 2020-01-01 |\n"
)


def test_a_clock_naming_one_row_is_clean(tmp_path):
    vault = _register_vault(tmp_path, REGISTER)
    nodes = [node("form", clock="提交表格"), node("away", clock="外出天数"),
             node("car", clock="年检 车辆"), node("alias", clock="样本 提交")]
    assert core._clock_findings(nodes, vault) == []


def test_only_the_clock_columns_of_the_two_sections_are_read(tmp_path):
    vault = _register_vault(tmp_path, REGISTER)
    assert core.register_clocks(vault) == [
        "提交表格；同日复盘", "年检 车辆 预约", "样本 提交", "甲 | 乙", "外出天数"]


def test_a_clock_naming_no_row_or_several_rows_is_a_finding(tmp_path):
    vault = _register_vault(tmp_path, REGISTER)
    got = core._clock_findings([node("none", clock="护照"), node("many", clock="提交")], vault)
    assert got == ["none: clock '护照' matches no register row",
                   "many: clock '提交' matches 2 register rows"], got


def test_a_register_that_will_not_decode_is_a_finding_not_a_crash(tmp_path):
    vault = _register_vault(tmp_path, "")
    (vault / "reg.md").write_bytes(b"\xff\xfe\x00bad")
    assert core._clock_findings([node("a", clock="x")], vault) == [
        "1 node(s) set clock: but the vault map names no readable clock_register"]


def test_clock_without_a_register_is_one_finding(tmp_path):
    got = core._clock_findings([node("a", clock="x"), node("b", clock="y")], tmp_path)
    assert got == ["2 node(s) set clock: but the vault map names no readable clock_register"]


def test_validate_reports_clock_findings(tmp_path):
    vault = _register_vault(tmp_path, REGISTER)
    n = node("lodge", clock="nothing like it")
    assert "lodge: clock 'nothing like it' matches no register row" in core.validate([n], CFG, vault)
