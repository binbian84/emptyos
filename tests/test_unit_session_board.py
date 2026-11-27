"""scripts/session_board.py — lanes, live-session mapping, and the exact-slug mutations.

Daemon-free: every case builds a throwaway `_next/` + `_plans/` log dir and a fake
home directory for transcripts, so nothing touches the real vault.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import sys
import tempfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import session_board as sb  # noqa: E402

TODAY = datetime.date(2026, 9, 23)


def brief(slug: str, last: str, threads: list[str], extra_fm: str = "") -> str:
    body = "\n".join(f"- {t}" for t in threads)
    return (f"---\ntype: next-session-brief\ntrack: {slug}\nlast_session: {last}\n"
            f"last_session_title: {slug} title\n{extra_fm}---\n\n# Next\n\n"
            f"## Open threads\n{body}\n\n## Recommended starting move\nGo.\n")


@pytest.fixture
def log():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d) / "log"
        (root / "_next").mkdir(parents=True)
        (root / "_plans").mkdir()
        (root / "home").mkdir()
        yield root


def write(log: Path, slug: str, text: str) -> None:
    (log / "_next" / f"{slug}.md").write_text(text, encoding="utf-8")


def board(log: Path) -> dict:
    return sb.scan(log, 120, today=TODAY, home=log / "home")


def lane(b: dict, slug: str) -> str:
    return next(t["lane"] for t in b["tracks"] if t["slug"] == slug)


def ns(**kw) -> argparse.Namespace:
    base = {"apply": False, "reason": "", "disposition": ""}
    base.update(kw)
    return argparse.Namespace(**base)


# ── classification ───────────────────────────────────────────────────────────

def test_decision_kevin_counts_as_waiting_on_kevin(log):
    # dev_tracks.blocked_human matches only [blocked-human]; the board must be wider.
    write(log, "a", brief("a", "2026-09-20", ["**[decision-Kevin]** pick the slug"]))
    assert lane(board(log), "a") == "kevin"


def test_decision_bin_counts_as_waiting_on_the_user(log):
    # The tag's current spelling (2026-11-03); the legacy one above must keep working.
    write(log, "a", brief("a", "2026-09-20", ["**[decision-Bin]** pick the slug"]))
    assert lane(board(log), "a") == "kevin"


@pytest.mark.parametrize("threads,extra,last,want", [
    (["**[blocked-human]** x", "**[open-code]** y"], "", "2026-09-20", "kevin"),
    (["**[open-code]** y"], "", "2026-09-20", "ready"),
    (["plain thread"], "parked: 2026-09-01\n", "2026-09-20", "parked"),
    (["plain thread"], "", "2026-07-01", "dormant"),
    (["plain thread"], "", "2026-09-20", "untagged"),
])
def test_lane_precedence(log, threads, extra, last, want):
    write(log, "t", brief("t", last, threads, extra))
    assert lane(board(log), "t") == want


def test_struck_out_thread_is_resolved_even_with_its_tag_inside(log):
    # Real shape (core-infra brief): the tag sits inside the strike-through.
    write(log, "t", brief("t", "2026-09-20", [
        "~~**`atomic_io.py` mode on POSIX [decision-Kevin].**~~ fixed in abc1234",
        "**[open-code]** still to do"]))
    b = board(log)
    assert lane(b, "t") == "ready"
    assert [th["kind"] for th in b["tracks"][0]["threads"]] == ["ready"]


def test_strike_in_the_middle_of_a_thread_keeps_it_open(log):
    write(log, "t", brief("t", "2026-09-20", ["**[decision-Kevin]** ~~old wording~~ still open"]))
    assert lane(board(log), "t") == "kevin"


def test_claimed_plan_makes_track_live_over_kevin(log):
    write(log, "t", brief("t", "2026-09-20", ["**[decision-Kevin]** q"]))
    (log / "_plans" / "p.md").write_text(
        "---\nplan: p\ntrack: t\nactive_task: T2 2026-09-23\n---\n\n## Tasks\n\n"
        "| id | task | depends_on | status |\n|---|---|---|---|\n"
        "| T1 | a | — | done |\n| T2 | b | T1 | active |\n| T3 | c | — | blocked [decision-kevin] |\n",
        encoding="utf-8")
    b = board(log)
    assert lane(b, "t") == "live"
    assert b["plans"][0]["tasks"] == {"done": 1, "active": 1, "blocked": 1}


def test_plan_rows_are_read_whatever_the_id_prefix(log):
    # The board used to count only `T<n>` ids by column index, so a plan
    # numbered P1..Pn showed no tasks at all. It now shares check_plan_staleness'
    # row parser, which anchors on the status cell.
    (log / "_plans" / "p.md").write_text(
        "---\nplan: p\ntrack: t\nactive_task: \"\"\n---\n\n## Tasks\n\n"
        "| id | task | depends_on | status | session | disposition |\n|---|---|---|---|---|---|\n"
        "| P1 | a `x | y` pipe | — | done | s | shipped |\n| P2 | b | P1 | queued | | |\n",
        encoding="utf-8")
    assert board(log)["plans"][0]["tasks"] == {"done": 1, "queued": 1}


def test_unreadable_and_cut_off_rows_are_counted_not_guessed(log):
    # A row with no status word is "?", not whatever sits in column 3; rows
    # below a wrapped row are "unseen" rather than silently dropped.
    (log / "_plans" / "p.md").write_text(
        "---\nplan: p\ntrack: t\n---\n\n## Tasks\n\n"
        "| id | task | depends_on | status |\n|---|---|---|---|\n"
        "| T1 | a | — | done |\n| T2 | b | — | shipped-ish |\n"
        "| T3 | c starts\nand wraps here | — | queued |\n| T4 | d | — | queued |\n| T5 | e | — | queued |\n",
        encoding="utf-8")
    # T2 has no status word; T3's status wrapped onto the next line. Both are "?".
    assert board(log)["plans"][0]["tasks"] == {"done": 1, "?": 2, "unseen": 2}


def test_live_session_names_track_and_stale_transcript_is_ignored(log):
    write(log, "cable", brief("cable", "2026-09-20", ["**[open-code]** T7"]))
    write(log, "cable-pulling", brief("cable-pulling", "2026-09-20", ["**[open-code]** T7"]))
    proj = log / "home" / ".claude" / "projects" / "D--x"
    proj.mkdir(parents=True)
    lines = [
        # typed by the user — `cable` is a prefix of `cable-pulling` and must not match
        {"type": "user", "message": {"content": "/eos-session-resume cable-pulling"}},
        # merely READ: a tool result listing a brief is not work on that track
        {"type": "user", "message": {"content": [
            {"type": "tool_result", "content": "D:/v/log/_next/cable.md\n"}]}},
        {"type": "ai-title", "aiTitle": "Cable work"},
    ]
    fresh = proj / "s1.jsonl"
    fresh.write_text("".join(json.dumps(o) + "\n" for o in lines), encoding="utf-8")
    old = proj / "s2.jsonl"
    old.write_text(json.dumps({"type": "user", "message": {"content": "session-resume cable"}}) + "\n",
                   encoding="utf-8")
    hours_ago = time.time() - 5 * 3600
    os.utime(old, (hours_ago, hours_ago))
    b = board(log)
    assert [s["title"] for s in b["live"]] == ["Cable work"]
    assert b["live"][0]["tracks"] == ["cable-pulling"]
    assert lane(b, "cable-pulling") == "live" and lane(b, "cable") == "ready"


def test_codex_subthread_is_not_a_session(log):
    day = log / "home" / ".codex" / "sessions" / "2026" / "09" / "23"
    day.mkdir(parents=True)
    main = [{"type": "session_meta", "payload": {"id": "m"}},
            {"type": "event_msg", "payload": {"type": "user_message", "message": "fix the  board"}}]
    sub = [{"type": "session_meta", "payload": {"id": "s", "parent_thread_id": "m"}},
           {"type": "event_msg", "payload": {"type": "user_message", "message": "review this"}}]
    (day / "rollout-main.jsonl").write_text("".join(json.dumps(o) + "\n" for o in main), encoding="utf-8")
    (day / "rollout-sub.jsonl").write_text("".join(json.dumps(o) + "\n" for o in sub), encoding="utf-8")
    assert [s["title"] for s in board(log)["live"]] == ["fix the board"]


def test_edit_of_a_brief_counts_as_working_on_it(log):
    write(log, "career", brief("career", "2026-09-20", ["**[open-code]** x"]))
    proj = log / "home" / ".claude" / "projects" / "D--x"
    proj.mkdir(parents=True)
    (proj / "s.jsonl").write_text(json.dumps({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "name": "Edit",
         "input": {"file_path": "D:\\Vault\\log\\_next\\career.md"}}]}}) + "\n", encoding="utf-8")
    assert board(log)["live"][0]["tracks"] == ["career"]


def test_render_lists_decision_queue(log):
    write(log, "a", brief("a", "2026-09-20", ["**[decision-Kevin]** pick the slug"]))
    out = sb.render(board(log), "2026-09-23 10:00")
    assert "## Decision queue (1)" in out and "pick the slug" in out
    assert "author: ai" in out


# ── mutations ────────────────────────────────────────────────────────────────

def test_park_is_dry_run_until_apply_then_unpark(log):
    write(log, "t", brief("t", "2026-07-01", ["plain"]))
    before = (log / "_next" / "t.md").read_text(encoding="utf-8")
    mode, _ = sb.mutate(ns(cmd="park", slug="t", reason="waits for GPU"), log)
    assert mode == "dry-run"
    assert (log / "_next" / "t.md").read_text(encoding="utf-8") == before
    sb.mutate(ns(cmd="park", slug="t", reason="waits for GPU", apply=True), log)
    assert lane(board(log), "t") == "parked"
    sb.mutate(ns(cmd="unpark", slug="t", apply=True), log)
    assert lane(board(log), "t") == "dormant"


def test_park_requires_reason(log):
    write(log, "t", brief("t", "2026-07-01", ["plain"]))
    with pytest.raises(SystemExit):
        sb.mutate(ns(cmd="park", slug="t", apply=True), log)


def test_close_archives_and_drops_only_the_exact_index_row(log):
    write(log, "cable", brief("cable", "2026-09-20", []))
    write(log, "cable-pulling", brief("cable-pulling", "2026-09-20", []))
    (log / "_next" / "_index.md").write_text(
        "| Track | Last |\n|---|---|\n| [cable](cable.md) | x |\n| [cable-pulling](cable-pulling.md) | y |\n",
        encoding="utf-8")
    sb.mutate(ns(cmd="close", slug="cable", disposition="shipped", apply=True), log)
    assert not (log / "_next" / "cable.md").exists()
    arch = list((log / "_next" / "archive").glob("cable-*.md"))
    assert len(arch) == 1 and "closed_disposition" in arch[0].read_text(encoding="utf-8")
    idx = (log / "_next" / "_index.md").read_text(encoding="utf-8")
    assert "(cable.md)" not in idx and "(cable-pulling.md)" in idx


def test_unknown_or_substring_slug_is_refused(log):
    write(log, "cable-pulling", brief("cable-pulling", "2026-09-20", []))
    with pytest.raises(SystemExit):
        sb.mutate(ns(cmd="close", slug="cable", disposition="x", apply=True), log)
    assert (log / "_next" / "cable-pulling.md").exists()


def test_close_keeps_a_row_fused_onto_the_same_line(log):
    # Real shape (_index.md line 54, 2026-09-23): two rows on one line, joined by `||`.
    write(log, "usecase-audit", brief("usecase-audit", "2026-09-20", []))
    fused = ("| [android-tool](android-tool.md) | 2026-07-22 | Gemini vision. "
             "|| [usecase-audit](usecase-audit.md) | 2026-07-20 | see [[android-tool]] | [[usecase-audit]] |")
    other = "| [career](career.md) | 2026-09-01 | links [[usecase-audit]] in prose | [[career]] |"
    (log / "_next" / "_index.md").write_text(f"| Track |\n|---|\n{fused}\n{other}\n", encoding="utf-8")
    sb.mutate(ns(cmd="close", slug="usecase-audit", disposition="shipped", apply=True), log)
    idx = (log / "_next" / "_index.md").read_text(encoding="utf-8")
    assert "(android-tool.md)" in idx and "(career.md)" in idx
    assert "(usecase-audit.md)" not in idx


def test_second_close_same_day_never_overwrites_the_archive(log):
    write(log, "t", brief("t", "2026-09-20", ["first"]))
    sb.mutate(ns(cmd="close", slug="t", disposition="a", apply=True), log)
    write(log, "t", brief("t", "2026-09-20", ["second"]))
    sb.mutate(ns(cmd="close", slug="t", disposition="b", apply=True), log)
    bodies = sorted(p.read_text(encoding="utf-8") for p in (log / "_next" / "archive").glob("t-*.md"))
    assert len(bodies) == 2 and any("- first" in b for b in bodies) and any("- second" in b for b in bodies)


def test_park_reason_with_quotes_round_trips(log):
    write(log, "t", brief("t", "2026-09-20", ["plain"]))
    sb.mutate(ns(cmd="park", slug="t", reason='waits "GPU" 等 C:\\x', apply=True), log)
    t = next(t for t in board(log)["tracks"] if t["slug"] == "t")
    assert t["parked_reason"] == "waits 'GPU' 等 C:/x"


def test_parking_a_tagged_track_hides_it_and_its_decisions(log):
    write(log, "t", brief("t", "2026-09-20", ["**[decision-Kevin]** q", "**[open-code]** y"]))
    sb.mutate(ns(cmd="park", slug="t", reason="later", apply=True), log)
    b = board(log)
    assert lane(b, "t") == "parked"
    assert "## Decision queue (0)" in sb.render(b, "now")


def test_harness_injected_skill_text_is_not_an_action(log):
    write(log, "career", brief("career", "2026-09-20", ["**[open-code]** x"]))
    proj = log / "home" / ".claude" / "projects" / "D--x"
    proj.mkdir(parents=True)
    (proj / "s.jsonl").write_text(json.dumps(
        {"type": "user", "isMeta": True,
         "message": {"content": "Example: `/eos-session-resume career` opens the career brief"}}) + "\n",
        encoding="utf-8")
    assert board(log)["live"][0]["tracks"] == []


def test_merge_keeps_sub_bullets_and_prose(log):
    write(log, "a", brief("a", "2026-09-20", ["keep A"]))
    (log / "_next" / "b.md").write_text(
        "---\ntrack: b\nlast_session: 2026-09-20\n---\n\n## Open threads\n"
        "- **[open-code]** parent\n  - child detail\n  continued prose\n", encoding="utf-8")
    sb.mutate(ns(cmd="merge", into="a", src="b", apply=True), log)
    text = (log / "_next" / "a.md").read_text(encoding="utf-8")
    assert "- (from b) **[open-code]** parent\n  - child detail\n  continued prose" in text


def test_merge_into_brief_ending_at_the_heading_adds_no_second_heading(log):
    (log / "_next" / "a.md").write_text("---\ntrack: a\n---\n\n## Open threads", encoding="utf-8")
    write(log, "b", brief("b", "2026-09-20", ["from B"]))
    sb.mutate(ns(cmd="merge", into="a", src="b", apply=True), log)
    text = (log / "_next" / "a.md").read_text(encoding="utf-8")
    assert text.count("## Open threads") == 1 and "- (from b) from B" in text


def test_merge_moves_threads_and_archives_source(log):
    write(log, "a", brief("a", "2026-09-20", ["keep A"]))
    write(log, "b", brief("b", "2026-09-20", ["**[open-code]** from B"]))
    sb.mutate(ns(cmd="merge", into="a", src="b", apply=True), log)
    text = (log / "_next" / "a.md").read_text(encoding="utf-8")
    assert "- keep A" in text and "- (from b) **[open-code]** from B" in text
    assert text.index("(from b)") < text.index("## Recommended starting move")
    assert not (log / "_next" / "b.md").exists()
    assert lane(board(log), "a") == "ready"


# ── per-row claims (plan project-session-integration P5) ─────────────────────

def _claimed_plan(log: Path) -> None:
    (log / "_plans" / "p.md").write_text(
        "---\nplan: p\ntrack: t\n---\n\n## Tasks\n\n"
        "| id | task | depends_on | status | session | disposition |\n|---|---|---|---|---|---|\n"
        "| P1 | a | — | active | 2026-09-23 #70b339b6 | |\n"
        "| P2 | b | — | active | 2026-09-23 #efbad179 | |\n"
        "| P3 | c | P1 | queued | | |\n",
        encoding="utf-8")


def test_a_plan_can_hold_two_claims_and_its_track_is_live(log):
    write(log, "t", brief("t", "2026-09-20", ["**[open-code]** x"]))
    _claimed_plan(log)
    b = board(log)
    assert [(c["id"], c["sid"]) for c in b["plans"][0]["claims"]] == [
        ("P1", "70b339b6"), ("P2", "efbad179")]
    assert lane(b, "t") == "live"
    assert "| P1 #70b339b6 (no live session), P2 #efbad179 (no live session) |" in sb.render(b, "now")


def test_live_transcript_is_matched_to_its_claim_by_exact_sid(log):
    write(log, "t", brief("t", "2026-09-20", ["**[open-code]** x"]))
    _claimed_plan(log)
    proj = log / "home" / ".claude" / "projects" / "D--x"
    proj.mkdir(parents=True)
    title = json.dumps({"type": "ai-title", "aiTitle": "Working"}) + "\n"
    # The session never typed the track slug: only the sid ties it to the plan.
    (proj / "70b339b6-4caa-4074-99ca-43760fe62115.jsonl").write_text(title, encoding="utf-8")
    (proj / "70b339b7-0000-0000-0000-000000000000.jsonl").write_text(title, encoding="utf-8")
    live = {s["session_id"][:8]: s for s in board(log)["live"]}
    assert live["70b339b6"]["claims"] == ["p · P1"]
    assert live["70b339b6"]["tracks"] == ["t"]
    assert live["70b339b7"]["claims"] == [] and live["70b339b7"]["tracks"] == []
    held = {c["id"]: c["holder_live"] for c in board(log)["plans"][0]["claims"]}
    assert held == {"P1": True, "P2": False}


def test_an_unstamped_active_row_is_not_a_claim(log):
    # A half-written claim: check_plan_staleness reports it; it must not pin the lane.
    write(log, "t", brief("t", "2026-09-20", ["**[open-code]** x"]))
    (log / "_plans" / "p.md").write_text(
        "---\nplan: p\ntrack: t\n---\n\n## Tasks\n\n"
        "| id | task | depends_on | status | session | disposition |\n|---|---|---|---|---|---|\n"
        "| P1 | a | — | active | | |\n",
        encoding="utf-8")
    b = board(log)
    assert b["plans"][0]["claims"] == [] and lane(b, "t") == "ready"


# ── Projects section (plan project-session-integration P3) ─────────────────

import subprocess  # noqa: E402


@pytest.fixture
def vlog():
    """A log dir with the real vault shape, so `vault_of` finds the projects."""
    with tempfile.TemporaryDirectory() as d:
        vault = Path(d) / "vault"
        root = vault / "10_Projects" / "emptyos" / "log"
        (root / "_next").mkdir(parents=True)
        (root / "_plans").mkdir()
        (root / "home").mkdir()
        yield root


def project(log: Path, pid: str, fm: str, body: str = "") -> None:
    d = log.parents[1] / pid
    d.mkdir(exist_ok=True)
    (d / f"{pid}.md").write_text(f"---\n{fm.strip()}\ntags:\n  - project\n---\n\n{body}",
                                 encoding="utf-8")


PLAN = ("---\nplan: {name}\ntrack: {track}\n---\n\n## Tasks\n\n"
        "| id | task | depends_on | status | session | disposition |\n|---|---|---|---|---|---|\n{rows}")


def plan(log: Path, name: str, rows: str, track: str = "t") -> None:
    (log / "_plans" / f"{name}.md").write_text(PLAN.format(name=name, track=track, rows=rows),
                                               encoding="utf-8")


def vboard(log: Path) -> dict:
    return sb.scan(log, 120, today=TODAY, home=log / "home")


def rows(b: dict) -> dict:
    return {r["id"]: r for r in b["projects"]["rows"]}


def test_vault_is_found_only_for_the_real_log_shape(log, vlog):
    assert sb.vault_of(log) is None
    assert sb.vault_of(vlog) == vlog.parents[2]


def test_projects_sort_by_deadline_and_leave_out_homes_and_finished(vlog):
    project(vlog, "late", "status: active\ndeadline: 2026-10-30")
    project(vlog, "soon", "status: active\ndeadline: 2026-09-25")
    project(vlog, "gone", "status: active\ndeadline: 2026-09-20")
    project(vlog, "undated", "status: active")
    project(vlog, "home", "status: active\nkind: area-home\ndeadline: 2026-09-01")
    project(vlog, "done", "status: completed\ndeadline: 2026-09-01")
    b = vboard(vlog)
    assert [r["id"] for r in b["projects"]["rows"]] == ["gone", "soon", "late", "undated"]
    assert rows(b)["soon"]["days_left"] == 2 and rows(b)["gone"]["days_left"] == -3
    assert b["projects"]["hidden"] == {"completed": 1} and b["projects"]["area_homes"] == 1
    out = sb.render(b, "now")
    assert "⚠ 3d overdue" in out and "Not listed: 1 completed, 1 area homes." in out


def test_progress_counts_plans_boxes_milestone_and_subprojects(vlog):
    body = ("## Milestones\n\n### M1 — first\n- status: closed\n\n### M2 — second\n- status: open\n\n"
            "## Tasks\n- [x] a\n  - milestone: M2\n- [ ] b\n  - milestone: M2\n- [ ] c\n")
    project(vlog, "big", "status: active\nplans:\n  - p", body)
    project(vlog, "kid1", "status: completed\nparent: big")
    project(vlog, "kid2", "status: active\nparent: big")
    plan(vlog, "p", "| P1 | a | — | done | 2026-09-20 | shipped |\n| P2 | b | P1 | queued | | |\n"
                    "| P3 | c | — | queued | | |\n")
    r = rows(vboard(vlog))["big"]
    assert r["sessions"] == (1, 3) and r["tasks"] == (1, 3)
    assert r["milestone"] == "M2 1/2" and r["subprojects"] == (1, 2)
    assert sb._progress(r) == "sessions 1/3 · tasks 1/3 · M2 1/2 · sub 1/2"


def test_next_session_task_waits_for_its_dependencies(vlog):
    project(vlog, "p", "status: active\nplans:\n  - a\n  - b")
    plan(vlog, "a", "| A1 | first | — | active | 2026-09-23 #deadbeef | |\n"
                    "| A2 | needs A1 | A1 | queued | | |\n")
    plan(vlog, "b", "| B1 | free | — | queued | | |\n")
    r = rows(vboard(vlog))["p"]
    assert r["next_session_task"] == "b · B1: free"
    assert r["holders"] == ["a · A1 #deadbeef (no live session)"]


def test_next_session_task_follows_a_satisfied_dependency(vlog):
    project(vlog, "p", "status: active\nplans:\n  - a")
    plan(vlog, "a", "| A1 | first | — | done | 2026-09-20 | shipped |\n"
                    "| A2 | needs A1 | A1 | queued | | |\n| A3 | free | — | queued | | |\n")
    assert rows(vboard(vlog))["p"]["next_session_task"] == "a · A2: needs A1"


def test_flow_style_tags_and_normalised_kind_and_status(vlog):
    # The one frontmatter parser reads `tags: [project]`; the scripts' parser did not.
    d = vlog.parents[1] / "flow"
    d.mkdir()
    (d / "flow.md").write_text("---\nstatus: active\ntags: [project]\n---\n", encoding="utf-8")
    project(vlog, "home2", "status: active\nkind: Area_Home")
    project(vlog, "arch", "status: Archived")
    b = vboard(vlog)
    assert [r["id"] for r in b["projects"]["rows"]] == ["flow"]
    assert b["projects"]["hidden"] == {"archived": 1} and b["projects"]["area_homes"] == 1


def test_closed_and_missing_plans_are_counted_not_dropped(vlog):
    project(vlog, "p", "status: active\nplans:\n  - shipped\n  - typo")
    (vlog / "_plans" / "done").mkdir()
    (vlog / "_plans" / "done" / "shipped.md").write_text(
        PLAN.format(name="shipped", track="t", rows="| S1 | a | — | done | 2026-09-01 | shipped |\n"),
        encoding="utf-8")
    r = rows(vboard(vlog))["p"]
    assert r["sessions"] == (1, 1) and r["missing_plans"] == ["typo"]
    assert sb._progress(r) == "sessions 1/1 · no such plan: typo"


def test_a_milestone_with_no_linked_boxes_is_named_not_zero(vlog):
    project(vlog, "p", "status: active", "## Milestones\n\n### M1 — first\n- status: open\n")
    assert rows(vboard(vlog))["p"]["milestone"] == "M1"


def test_a_live_holder_is_shown_without_the_dead_marker(vlog):
    project(vlog, "p", "status: active\nplans:\n  - a")
    plan(vlog, "a", "| A1 | x | — | active | 2026-09-23 #cafe1234 | |\n")
    _transcript(vlog, "cafe1234-0000", "Working")
    assert rows(vboard(vlog))["p"]["holders"] == ["a · A1 #cafe1234"]


def test_next_personal_task_is_the_first_open_box(vlog):
    project(vlog, "p", "status: active", "## Tasks\n- [x] done one\n- [ ] do this\n- [ ] then that\n")
    assert rows(vboard(vlog))["p"]["next_personal_task"] == "do this"


def test_tracks_map_to_projects_even_when_the_owner_is_not_listed(vlog):
    for slug in ("owned", "retired", "loose", "old"):
        write(vlog, slug, brief(slug, "2026-09-20" if slug != "old" else "2026-01-01", ["x"]))
    project(vlog, "live-one", "status: active\ntracks:\n  - owned")
    project(vlog, "finished", "status: completed\ntracks:\n  - retired")
    b = vboard(vlog)
    by = {t["slug"]: t["projects"] for t in b["tracks"]}
    assert by["owned"] == ["live-one"] and by["retired"] == ["finished"]
    assert sorted(b["unowned"]) == ["loose", "old"]
    out = sb.render(b, "now")
    assert "| [[owned]] | [[live-one]] |" in out
    # Only the non-dormant unowned track is listed by name; the dormant one is counted.
    assert "## Tracks no project owns (2)" in out and "[[loose]]" in out
    assert "Listed: the 1 not dormant or parked; the other 1 are only counted." in out
    unowned_section = out.split("## Tracks no project owns")[1]
    assert unowned_section.rstrip().splitlines()[-1] == "[[loose]]"


def _transcript(log: Path, name: str, title: str, text: str = "hi") -> None:
    proj = log / "home" / ".claude" / "projects" / "D--x"
    proj.mkdir(parents=True, exist_ok=True)
    (proj / f"{name}.jsonl").write_text(
        json.dumps({"type": "user", "message": {"content": text}}) + "\n"
        + json.dumps({"type": "ai-title", "aiTitle": title}) + "\n", encoding="utf-8")


REVIEW = "Review this change for security vulnerabilities.\n\nChanged files: x.py\n/eos-session-resume t"


def test_reviewers_are_not_work_in_progress_and_cannot_make_a_track_live(log):
    write(log, "t", brief("t", "2026-09-20", ["**[open-code]** x"]))
    # A real session whose TITLE says security review is still work.
    _transcript(log, "a1", "Fix security review findings")
    _transcript(log, "a2", "Logout review", REVIEW)
    b = board(log)
    assert [s["title"] for s in b["live"]] == ["Fix security review findings"] and b["wip"] == 1
    assert [s["title"] for s in b["reviewers"]] == ["Logout review"]
    assert lane(b, "t") == "ready"
    assert "Reviewers (1, not counted as work in progress)" in sb.render(b, "now")


def test_a_claim_held_by_any_session_in_the_window_is_live(log):
    # Holder matched against every transcript, reviewers included.
    plan(log, "p", "| P1 | a | — | active | 2026-09-23 #aaaa1111 | |\n"
                   "| P2 | b | — | active | 2026-09-23 #bbbb2222 | |\n")
    _transcript(log, "aaaa1111-0000", "Plain work")
    _transcript(log, "bbbb2222-0000", "Auto", REVIEW)
    held = {c["id"]: c["holder_live"] for c in board(log)["plans"][0]["claims"]}
    assert held == {"P1": True, "P2": True}


def test_codex_subthread_is_a_reviewer(log):
    day = log / "home" / ".codex" / "sessions" / "2026" / "09" / "23"
    day.mkdir(parents=True)
    sub = [{"type": "session_meta", "payload": {"id": "s", "parent_thread_id": "m"}}]
    (day / "rollout-sub.jsonl").write_text("".join(json.dumps(o) + "\n" for o in sub), encoding="utf-8")
    b = board(log)
    assert b["live"] == [] and len(b["reviewers"]) == 1 and b["wip"] == 0


INBOX = ("---\ntags:\n  - project\nkind: area-home\n---\n\n## Tasks\n"
         "- [ ] Buy milk\n- [ ] [JOB] Engineer at X\n- [ ] [missing] thing #dogfood\n"
         "- [ ] 🌱 Growth: fix a loop\n- [x] done human\n")


@pytest.mark.parametrize("line,machine", [
    ("[JOB SCOUT] nothing new tonight", True),
    ("[missing] a thing #dogfood-bug", True),
    ("🌱 Growth (ESCALATION): aged item", True),
    ("🕸️ Connect: wire the orphan", True),
    ("🌿 Root: fix the loop", True),
    ("Write up the dogfooding notes", False),
    ("Ask about the [job] offer letter", False),
    ("Plant a tree — Root: check drainage first", False),
])
def test_machine_markers_are_exact(line, machine):
    assert bool(sb.MACHINE_LINE.search(line)) is machine


def _git(vault: Path, *args: str, date: str | None = None) -> None:
    env = dict(os.environ)
    if date:
        env.update(GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
    env.update(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@x", GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL="t@x")
    subprocess.run(["git", "-C", str(vault), *args], check=True, capture_output=True, env=env)


def test_inbox_splits_machine_lines_and_ages_human_ones_by_blame(vlog):
    vault = vlog.parents[2]
    ib = vault / "10_Projects" / "inbox"
    ib.mkdir()
    (ib / "inbox.md").write_text(INBOX, encoding="utf-8")
    _git(vault, "init", "-q")
    _git(vault, "add", "10_Projects/inbox/inbox.md")
    # 8 days before TODAY (2026-09-23): past the 7-day line.
    _git(vault, "commit", "-q", "-m", "old", date="2026-09-15T12:00:00")
    # 5 days before TODAY, and INSERTED ABOVE the old line, so its final line
    # number differs from the original — blame must be read by the final one.
    (ib / "inbox.md").write_text(INBOX.replace("- [ ] Buy milk\n", "- [ ] Pay rent\n- [ ] Buy milk\n"),
                                 encoding="utf-8")
    _git(vault, "commit", "-q", "-am", "newer", date="2026-09-18T12:00:00")
    # A human task added since the last commit is new, not an orphan.
    text = (ib / "inbox.md").read_text(encoding="utf-8")
    (ib / "inbox.md").write_text(text + "- [ ] Call the plumber\n", encoding="utf-8")
    got = vboard(vlog)["inbox"]
    assert got == {"human_open": 3, "machine_open": 3, "orphans": 1}


def test_inbox_age_is_unknown_without_git(vlog):
    ib = vlog.parents[1] / "inbox"
    ib.mkdir()
    (ib / "inbox.md").write_text(INBOX, encoding="utf-8")
    got = vboard(vlog)["inbox"]
    assert got["orphans"] is None and got["human_open"] == 1
    assert "age unknown" in sb.render(vboard(vlog), "now")


# ── Dispatch (plan project-session-integration P4) ──────────────────────────


def _rows(spec: str) -> list[dict]:
    """`A1:done:, A2:queued:A1` → plan_table rows."""
    table = "\n".join(
        f"| {i} | task {i} | {d or '—'} | {st} | | |"
        for i, st, d in (x.split(":") for x in spec.split(", ")))
    body = ("## Tasks\n\n| id | task | depends_on | status | session | disposition |\n"
            "|---|---|---|---|---|---|\n" + table + "\n")
    return sb.parse_task_table(body, 0)[0]


def test_waves_level_rows_by_their_dependencies():
    ws, stuck = sb.waves(_rows("A1:done:, A2:queued:A1, A3:queued:A2, A4:queued:, A5:queued:A2,A4"))
    assert [[r["id"] for r in w] for w in ws] == [["A2", "A4"], ["A3", "A5"]]
    assert stuck == []


def test_stuck_rows_say_why():
    ws, stuck = sb.waves(_rows("B1:queued:ZZ, B2:queued:B1, C1:queued:C2, C2:queued:C1"))
    why = {r["id"]: r["why"] for r in stuck}
    assert ws == []
    assert why["B1"] == "depends on an unknown id: ZZ"
    assert why["B2"] == "waits on a stuck or blocked row: B1"
    assert why["C1"] == "in a dependency cycle: C2"


def _dispatch_vault(vlog, sessions=()):
    """Two projects, two plans, three tracks; `sessions` = (name, idle_min, first_prompt)."""
    for slug in ("ta", "tb", "tc", "td"):
        write(vlog, slug, brief(slug, "2026-09-20", ["**[open-code]** x"]))
    project(vlog, "later", "status: active\ndeadline: 2026-11-30\nplans:\n  - pa")
    project(vlog, "sooner", "status: active\ndeadline: 2026-10-01\nplans:\n  - pb\ntracks:\n  - tc")
    project(vlog, "loose", "status: active\ndeadline: 2026-12-31", "## Tasks\n- [ ] buy tape\n")
    plan(vlog, "pa", "| A1 | plain work | — | queued | | |\n| A2 | then this | A1 | queued | | |\n", track="ta")
    plan(vlog, "pb", "| B1 | ask [decision-Kevin] first | — | queued | | |\n"
                     "| B2 | deploy it | — | queued | | |\n| B3 | ordinary | — | queued | | |\n", track="tb")
    for name, idle, prompt in sessions:
        _transcript(vlog, name, name, prompt)
        p = vlog / "home" / ".claude" / "projects" / "D--x" / f"{name}.jsonl"
        t = time.time() - idle * 60
        os.utime(p, (t, t))
    return vboard(vlog), sb.open_plan_rows(vlog / "_plans")


def test_roadmap_tags_kevin_steps_and_orders_by_deadline(vlog):
    b, pr = _dispatch_vault(vlog)
    d = sb.dispatch(b, pr, commit_gb=10.0)
    assert [e["project"] for e in d["roadmap"]] == ["sooner", "later", "loose"]
    sooner = {st["id"]: st["kevin"] for st in d["roadmap"][0]["waves"][0]}
    assert sooner == {"B1": True, "B2": True, "B3": False}
    assert d["roadmap"][1]["waves"][1][0]["id"] == "A2"
    assert d["roadmap"][2]["note"] == "no session work; your next task: buy tape"
    # Earliest deadline first, gated steps skipped, one session per track; the
    # project's plan-less track `tc` is offered because its lane is ready.
    assert [(c["track"], c["id"]) for c in d["open_now"]] == [("tb", "B3"), ("tc", ""), ("ta", "A1")]
    # The command names the row, so resume claims exactly this step (its Step 1).
    assert "  /eos-session-resume tb pb:B3   (sooner" in sb.render_dispatch(d)
    assert d["open_now"][0]["command"] == "/eos-session-resume tb pb:B3"


def test_free_slots_count_only_working_claude_sessions(vlog):
    b, pr = _dispatch_vault(vlog, sessions=[
        ("s1aaaaaa-1", 5, "hi"),
        ("s3cccccc-1", 90, "hi"),                        # idle but open: still holds a slot
        ("s4dddddd-1", 5, sb.REVIEWER_PROMPT + " x"),    # auto review
        ("s5eeeeee-1", 5, "hi"),                         # the supervisor, passed below
    ])
    day = vlog / "home" / ".codex" / "sessions" / "2026" / "09" / "23"
    day.mkdir(parents=True)
    (day / "rollout-main.jsonl").write_text(json.dumps(
        {"type": "event_msg", "payload": {"type": "user_message", "message": "codex work"}}) + "\n",
        encoding="utf-8")
    b = vboard(vlog)
    assert any(s["source"] == "codex" for s in b["live"])  # Codex is live, just not counted
    # Full id, upper case, with '#': still recognised as the supervisor.
    d = sb.dispatch(b, pr, commit_gb=10.0, not_counted=("#S5EEEEEE-1",))
    assert sorted(d["working"]) == ["s1aaaaaa", "s3cccccc"] and d["free"] == 2
    assert len(d["open_now"]) == 2


def test_blocked_row_unblocks_nothing_and_active_is_not_done():
    ws, stuck = sb.waves(_rows("A1:blocked:, A2:queued:A1, B1:active:, B2:queued:B1"))
    assert [[r["id"] for r in w] for w in ws] == [["A1", "B1"], ["B2"]]
    assert {r["id"]: r["why"] for r in stuck} == {"A2": "waits on a stuck or blocked row: A1"}


def test_a_cycle_is_named_and_healthy_rows_are_not_blamed():
    ws, stuck = sb.waves(_rows("C1:queued:C2, C2:queued:C1, D1:queued:, D2:queued:D1,C1"))
    why = {r["id"]: r["why"] for r in stuck}
    assert why["C1"] == "in a dependency cycle: C2"
    assert why["D2"] == "waits on a stuck or blocked row: C1"  # D1 is placed; not named
    assert [[r["id"] for r in w] for w in ws] == [["D1"]]


@pytest.mark.parametrize("task,gated", [
    ("ask [decision-Kevin] first", True), ("wait [blocked-human] on login", True),
    # lowercase on purpose: `(?-i:\bBin\b)` would gate "[decision-Bin]" on its own,
    # so only this spelling proves the tag itself is recognised.
    ("ask [decision-bin] first", True),
    ("republish the page", True), ("purchase a licence", True), ("send the email to X", True),
    ("部署到 VPS", True), ("on Kevin's approval", True), ("on Bin's approval", True),
    ("refactor the parser", False), ("add a test for the resender", False),
    ("empty the bin/ cache", False),
])
def test_kevin_gate(task, gated):
    rows = _rows("X1:queued:")
    rows[0]["task"] = task
    assert sb._step("p", "t", rows[0], 1, set())["kevin"] is gated


def test_blocked_open_code_row_is_not_a_kevin_step():
    rows = _rows("X1:blocked:")
    rows[0]["task"] = "[open-code] needs the parser first"
    assert sb._step("p", "t", rows[0], 1, set())["kevin"] is False
    rows[0]["task"] = "needs a login"
    assert sb._step("p", "t", rows[0], 1, set())["kevin"] is True


def test_a_dead_claim_is_not_shown_as_running(vlog):
    b, pr = _dispatch_vault(vlog)
    plan(vlog, "pa", "| A1 | x | — | active | 2026-09-20 #dead0000 | |\n", track="ta")
    d = sb.dispatch(vboard(vlog), sb.open_plan_rows(vlog / "_plans"), commit_gb=10.0)
    out = sb.render_dispatch(d)
    assert "[claimed #dead0000, no live session]" in out and "[running" not in out


def test_broken_links_are_reported_not_turned_into_commands(vlog):
    b, pr = _dispatch_vault(vlog)
    project(vlog, "odd", "status: active\ntracks:\n  - '8'\nplans:\n  - nope")
    d = sb.dispatch(vboard(vlog), sb.open_plan_rows(vlog / "_plans"), commit_gb=10.0)
    out = sb.render_dispatch(d)
    assert "tracks: names '8', which has no brief in _next/" in out
    assert "plans: names 'nope', which is neither open nor in _plans/done/" in out
    assert "/eos-session-resume 8" not in out


def test_cli_takes_json_after_the_subcommand_and_refuses_an_unknown_project(vlog, monkeypatch, capsys):
    _dispatch_vault(vlog)
    monkeypatch.setattr(sb, "commit_charge_gb", lambda: 10.0)
    monkeypatch.setattr(sb.Path, "home", staticmethod(lambda: vlog / "home"))
    monkeypatch.setattr(sys, "argv", ["sb", "--log-dir", str(vlog), "dispatch", "--json"])
    assert sb.main() == 0
    assert json.loads(capsys.readouterr().out)["data"]["free"] == 4
    monkeypatch.setattr(sys, "argv", ["sb", "--log-dir", str(vlog), "dispatch", "--project", "nope"])
    with pytest.raises(SystemExit, match="no listed project named exactly 'nope'"):
        sb.main()


@pytest.mark.skipif(sys.platform != "win32", reason="GetPerformanceInfo is Windows-only")
def test_commit_charge_reads_a_plausible_number_on_windows():
    gb = sb.commit_charge_gb()
    assert gb is not None and 0.5 < gb < 4096


def test_a_live_track_is_never_offered_again(vlog):
    b, pr = _dispatch_vault(vlog, sessions=[("s1aaaaaa-1", 5, "/eos-session-resume tb")])
    d = sb.dispatch(b, pr, commit_gb=10.0)
    assert "tb" not in [c["track"] for c in d["open_now"]]


@pytest.mark.parametrize("gb,hold,free", [(95.0, True, 0), (90.0, True, 0), (89.9, False, 4), (None, False, 4)])
def test_memory_gate_holds_new_sessions(vlog, gb, hold, free):
    b, pr = _dispatch_vault(vlog)
    d = sb.dispatch(b, pr, commit_gb=gb)
    assert d["memory_hold"] is hold and d["free"] == free
    if gb is None:
        assert "Commit charge: unknown." in sb.render_dispatch(d)


def test_slots_only_ever_lower_the_free_count(vlog):
    b, pr = _dispatch_vault(vlog)
    assert sb.dispatch(b, pr, commit_gb=10.0, slots=1)["free"] == 1
    assert sb.dispatch(b, pr, commit_gb=10.0, slots=9)["free"] == 4


def test_project_filter_keeps_one_roadmap(vlog):
    b, pr = _dispatch_vault(vlog)
    d = sb.dispatch(b, pr, project="later", commit_gb=10.0)
    assert [e["project"] for e in d["roadmap"]] == ["later"]
    assert [c["id"] for c in d["open_now"]] == ["A1"]


def test_commit_charge_is_unknown_off_windows(monkeypatch):
    monkeypatch.setattr(sb.sys, "platform", "linux")
    assert sb.commit_charge_gb() is None


# ── P9: open sessions, first prompt past a big head ─────────────────────────


def test_first_prompt_found_past_a_large_queue_operation_line():
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "s.jsonl"
        big = {"type": "queue-operation", "operation": "dequeue", "content": "x" * 400_000}
        user = {"type": "user", "message": {"content": sb.REVIEWER_PROMPT + "\n\nChanged files"}}
        f.write_text(json.dumps(big) + "\n" + json.dumps(user) + "\n", encoding="utf-8")
        assert sb._first_prompt(f).startswith(sb.REVIEWER_PROMPT)
        enq = {"type": "queue-operation", "operation": "enqueue", "content": sb.REVIEWER_PROMPT + " " + "y" * 300_000}
        f.write_text(json.dumps(enq) + "\n", encoding="utf-8")
        assert sb._first_prompt(f).startswith(sb.REVIEWER_PROMPT)


def _registry(home: Path, entries: list[dict]) -> None:
    reg = home / ".claude" / "sessions"
    reg.mkdir(parents=True, exist_ok=True)
    for i, e in enumerate(entries):
        (reg / f"{i}.json").write_text(json.dumps(e), encoding="utf-8")


def test_open_sessions_need_a_running_process_and_doubt_counts_as_open(log):
    me = os.getpid()
    started = sb._process_started(me)
    assert started is not None
    home = log / "home"
    # pid as an int, the way the real registry writes it.
    _registry(home, [
        {"pid": me, "sessionId": "aaaa1111-x", "status": "busy", "procStart": str(started),
         "entrypoint": "cli"},
        {"pid": 4000000000, "sessionId": "cccc3333-x", "status": "idle", "procStart": "1"},
        {"pid": me, "sessionId": "eeee5555-x", "status": "idle"},   # no procStart: live pid counts
        {"sessionId": "dddd4444-x"},                                 # no pid: unreadable -> open
    ])
    reg = home / ".claude" / "sessions"
    (reg / "junk.json").write_text("{not json", encoding="utf-8")   # drifted format -> open
    (reg / "bom.json").write_bytes(b"\xef\xbb\xbf" + json.dumps(
        {"pid": me, "sessionId": "ffff6666-x", "status": "busy"}).encode())
    got = sb.open_claude_sessions(home)
    assert got["aaaa1111"]["status"] == "busy" and "cccc3333" not in got
    assert got["eeee5555"]["status"] == "idle" and got["ffff6666"]["status"] == "busy"
    assert sorted(v["status"] for k, v in got.items() if k.startswith("?")) == ["unreadable", "unreadable"]
    assert sb.open_claude_sessions(log / "nowhere") is None


@pytest.mark.skipif(sys.platform != "win32", reason="start-time and exit-code checks are Windows-only")
def test_a_reused_pid_and_an_exited_process_are_not_open(log):
    me = os.getpid()
    started = sb._process_started(me)
    assert started > 0  # the creation time must actually be read
    import subprocess as sp
    child = sp.Popen([sys.executable, "-c", "pass"])
    child.wait()  # exited, but this process still holds its handle
    assert sb._process_started(child.pid) is None
    home = log / "home"
    _registry(home, [{"pid": me, "sessionId": "bbbb2222-x", "status": "idle", "procStart": str(started + 1)}])
    assert sb.open_claude_sessions(home) == {}


def test_an_open_review_session_is_a_reviewer_whatever_its_age(log):
    home = log / "home"
    _registry(home, [{"pid": os.getpid(), "sessionId": "r1r1r1r1-full-id", "status": "busy"}])
    proj = home / ".claude" / "projects" / "D--x"
    proj.mkdir(parents=True)
    t = proj / "r1r1r1r1-full-id.jsonl"
    t.write_text(json.dumps({"type": "user", "message": {"content": sb.REVIEWER_PROMPT}}) + "\n",
                 encoding="utf-8")
    os.utime(t, (1, 1))  # far outside any live window
    assert sb.open_claude_sessions(home)["r1r1r1r1"]["reviewer"] is True


def test_first_prompt_stops_at_its_line_bound():
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "s.jsonl"
        noise = json.dumps({"type": "summary"}) + "\n"
        user = json.dumps({"type": "user", "message": {"content": "late"}}) + "\n"
        f.write_text(noise * sb.FIRST_PROMPT_LINES + user, encoding="utf-8")
        assert sb._first_prompt(f) == ""
        f.write_text(noise * (sb.FIRST_PROMPT_LINES - 1) + user, encoding="utf-8")
        assert sb._first_prompt(f) == "late"


def test_wip_counts_open_sessions_not_touched_transcripts(vlog):
    b, pr = _dispatch_vault(vlog, sessions=[("s1aaaaaa-1", 5, "hi"), ("s2bbbbbb-1", 5, "hi")])
    reviewer = {"source": "claude", "session_id": "s4dddddd-1", "title": "r", "tracks": []}
    b["reviewers"].append(reviewer)
    opened = {"s1aaaaaa": {"status": "busy"}, "s9zzzzzz": {"status": "idle", "entrypoint": "claude-desktop"},
              "s4dddddd": {"status": "busy"}, "s5eeeeee": {"status": "idle"},
              "s6ffffff": {"status": "busy", "reviewer": True}}   # a review older than the window
    # s2 touched its transcript but has exited; s9 is open but idle past the window.
    d = sb.dispatch(b, pr, commit_gb=10.0, open_sessions=opened, not_counted=("s5eeeeee",))
    assert d["working"] == ["s1aaaaaa", "s9zzzzzz"] and d["count_basis"] == "open"
    assert ("Working Claude sessions (open): 2 of 4 (#s1aaaaaa busy, #s9zzzzzz idle desktop)"
            in sb.render_dispatch(d))
    # A claim held by an open session past the window is still held.
    plan(vlog, "pa", "| A1 | x | — | active | 2026-09-20 #a9a9a9a9 | |\n", track="ta")
    d = sb.dispatch(vboard(vlog), sb.open_plan_rows(vlog / "_plans"), commit_gb=10.0,
                    open_sessions={"a9a9a9a9": {"status": "idle"}})
    assert "[running #a9a9a9a9]" in sb.render_dispatch(d)
    d = sb.dispatch(b, pr, commit_gb=10.0, open_sessions=None)
    assert d["count_basis"] == "touched in window"
    assert "no session registry, so closed windows count too" in sb.render_dispatch(d)


CODEX_ID = "01a1394f-b858-75a3-82ab-70ee83e09c50"   # a real-shaped Codex (UUIDv7) thread id


def _codex_rollout(log: Path, thread_id: str, prompt: str = "codex work", segment: str = "") -> None:
    day = log / "home" / ".codex" / "sessions" / "2026" / "09" / "23"
    day.mkdir(parents=True, exist_ok=True)
    name = thread_id + (f"_{segment}" if segment else "")
    (day / f"rollout-2026-09-23T10-00-00-{name}.jsonl").write_text(json.dumps(
        {"type": "event_msg", "payload": {"type": "user_message", "message": prompt}}) + "\n",
        encoding="utf-8")


def test_a_codex_session_is_matched_to_its_claim_by_its_last_8(log):
    # A Codex id opens with a timestamp, so a sibling opened the same minute
    # shares its first 8 characters: only the last 8 tell them apart.
    write(log, "t", brief("t", "2026-09-20", ["**[open-code]** x"]))
    plan(log, "p", "| P1 | a | — | active | 2026-09-23 #83e09c50 | |\n"
                   "| P2 | b | — | active | 2026-09-23 #01a1394f | |\n")
    _codex_rollout(log, CODEX_ID)
    _codex_rollout(log, "01a1394f-c000-7000-8000-000000000001")
    b = board(log)
    assert {c["id"]: c["holder_live"] for c in b["plans"][0]["claims"]} == {"P1": True, "P2": False}
    held = {s["session_id"][-8:]: s for s in b["live"] if s["source"] == "codex"}
    assert held["83e09c50"]["claims"] == ["p · P1"]
    assert held["83e09c50"]["tracks"] == ["t"]
    assert held["00000001"]["claims"] == []


def test_dispatch_shows_a_live_codex_claim_as_running(vlog):
    _dispatch_vault(vlog)
    plan(vlog, "pa", "| A1 | x | — | active | 2026-09-23 #83e09c50 | |\n", track="ta")
    _codex_rollout(vlog, CODEX_ID)
    out = sb.render_dispatch(sb.dispatch(vboard(vlog), sb.open_plan_rows(vlog / "_plans"), commit_gb=10.0))
    assert "[running #83e09c50]" in out and "no live session" not in out


def test_a_segmented_codex_thread_still_holds_its_claim(log):
    # A long Codex thread continues in `rollout-<time>-<thread>_<segment>`, and
    # only the segment is still being written. The hook stamped the thread.
    write(log, "t", brief("t", "2026-09-20", ["**[open-code]** x"]))
    plan(log, "p", "| P1 | a | — | active | 2026-09-23 #83e09c50 | |\n")
    _codex_rollout(log, CODEX_ID, segment="01a13a00-0000-7000-8000-00000000abcd")
    b = board(log)
    assert b["plans"][0]["claims"][0]["holder_live"] is True
    assert [s["claims"] for s in b["live"] if s["source"] == "codex"] == [["p · P1"]]


# ── intake: match + check (plan session-intake S1) ──────────────────────────

def _track(log: Path, slug: str, purpose: str, threads: list[str], last: str = "2026-09-20") -> None:
    write(log, slug, brief(slug, last, threads, f'purpose: "{purpose}"\n'))


def _fillers(log: Path, n: int = 40) -> None:
    """Unrelated tracks, so idf weights are the size they are on a real vault
    (~130 tracks): with three candidates every word is "common"."""
    for i in range(n):
        _track(log, f"filler-{i}", f"topic{i} subject{i}", [f"**[open-code]** item{i} piece{i}"])


def _match(log: Path, text: str, crashed=()) -> dict:
    b = vboard(log)
    return sb.match(text, sb.match_candidates(b, sb.open_plan_rows(log / "_plans"), list(crashed)))


def test_tokens_split_cjk_into_bigrams_and_drop_filler():
    assert sb.tokens("接着做 cable-drum 的图") == {"cable", "drum"}
    assert sb.tokens("微信聊天导出 visa") == {"微信", "信聊", "聊天", "天导", "导出", "visa"}
    assert sb.tokens("how do I continue the work") == set()


def test_a_slug_named_inside_chinese_text_binds_that_track(vlog):
    _fillers(vlog)
    _track(vlog, "cable-drum", "Make the drum calculator trustworthy", ["**[open-code]** drum schedule drawing"])
    _track(vlog, "cable-design-guidelines", "HV cable design process", ["cable sizing notes"])
    _track(vlog, "cable-pulling", "Cable pulling tension", ["cable pull report"])
    m = _match(vlog, "接着做 cable-drum 的图")
    assert m["verdict"] == "confident"
    assert (m["pick"]["kind"], m["pick"]["track"]) == ("track", "cable-drum")
    assert m["pick"]["command"] == "/eos-session-resume cable-drum"
    assert "names 'cable-drum'" in m["pick"]["why"]


def test_a_name_word_ranks_where_the_same_word_in_prose_does_not_and_one_word_never_binds(vlog):
    # Fixture from the plan: "微信聊天导出 visa" -> visa-docs. The Chinese words
    # are in no brief (it says WeChat), so "visa" decides: a word of visa-docs's
    # NAME, and only one word of career's / worklog's prose. The live vault also
    # has a visa-track project with no track, so visa-docs ranks first (recency)
    # but one word cannot bind: the intake asks.
    _fillers(vlog)
    _track(vlog, "visa-docs", "Visa materials, form review", ["WeChat export for the evidence pack"])
    _track(vlog, "career", "Career admin", ["visa sponsorship question for the new role"])
    _track(vlog, "worklog-capture", "Capture work", ["log the visa appointment"])
    project(vlog, "visa-track", "status: active", "## Goal\nTrack the processing bulletin\n")
    m = _match(vlog, "微信聊天导出 visa")
    assert [c["track"] or c["project"] for c in m["candidates"]] == ["visa-docs", "visa-track"]
    assert m["verdict"] == "unsure" and m["pick"] is None


def test_quoted_spans_are_each_quote_on_its_own_and_never_cross_a_closing_mark():
    # Two spans of one kind stay two (a greedy pattern would make one), every
    # quote kind is read, and a lone mark opens nothing.
    assert sb.quoted_spans("`ab cd` then `ef` and \"gh ij\" or \"kl\"") == ["ab cd", "ef", "gh ij", "kl"]
    assert sb.quoted_spans("“一车一桩” and 「聊天导出」 and 『微信记录』") == ["一车一桩", "聊天导出", "微信记录"]
    assert sb.quoted_spans('a 5" pipe') == []


def test_prose_reads_each_part_alone_so_an_unclosed_quote_swallows_nothing():
    # Joined, the first part's unclosed backtick paired with the second's and
    # made "open visa chat export plan" one quote; part by part there is none.
    d = sb.prose(["run `ui_walk_promote list --walk", "visa chat export plan` and more"])
    assert d["_quoted"] == [] and {"ui", "walk", "promote", "visa", "chat", "export", "plan"} <= d["_plain"]
    d = sb.prose(["fix `wombat_parser.py` and \"two words\""])
    assert d["_plain"] == {"fix"} and d["_quoted"] == [{"wombat", "parser", "py"}, {"two", "words"}]
    assert d["_text"] == {"fix", "wombat", "parser", "py", "two", "words"}


# The visa sentence quoted in three kinds of candidate prose. A quote that
# holds the sentence may be an example of it rather than its subject, and the
# scorer cannot tell which, so the note is asked about, never bound; the same
# words unquoted do bind (plan session-intake S7, design decided 2026-11-09).
_QUOTE_SITES = {
    "track": lambda log, said: _track(log, "session-manager", "One manager for every session",
                                      [f"**[open-code]** intake fixture {said} goes to visa-docs"]),
    "plan-row": lambda log, said: plan(log, "intake", f"| S1 | intake fixture {said} goes to visa-docs"
                                       " | — | queued | | |\n", track="session-manager"),
    "project": lambda log, said: project(log, "session-tools", "status: active",
                                         f"## Goal\nIntake fixture {said} goes to visa-docs\n"),
}
_QUOTER = {"track": "session-manager", "plan-row": "session-manager", "project": "session-tools"}


def _visa_world(log: Path) -> None:
    _fillers(log)
    _track(log, "visa-docs", "Visa materials, form review", ["WeChat export for the evidence pack"])
    _track(log, "career", "Career admin", ["visa sponsorship question for the new role"])
    project(log, "visa-track", "status: active", "## Goal\nTrack the processing bulletin\n")


@pytest.mark.parametrize("kind", list(_QUOTE_SITES))
# Bare, in each quote kind, wrapped in a command, and inside a note: all hold
# the sentence (the last two were the review's live misses of the 2nd cut).
# The last form hides the echo among other quotes, as on a real brief.
@pytest.mark.parametrize("quote", ["`{}`", '"{}"', "“{}”", '`python scripts/session_board.py match "{}"`',
                                   "`{} → visa-docs (unsure)`", "`alpha` and `beta gamma`, then `{}`, then `delta`"])
def test_a_note_that_quotes_the_sentence_is_asked_about_never_bound(vlog, kind, quote):
    _visa_world(vlog)
    _QUOTE_SITES[kind](vlog, quote.format("微信聊天导出 visa"))
    m = _match(vlog, "微信聊天导出 visa")
    assert m["verdict"] == "unsure" and m["pick"] is None
    quoter = [c for c in m["candidates"] if c["group"] == _QUOTER[kind]]
    assert quoter and quoter[0]["quotes_sentence"] and "may only quote this sentence" in quoter[0]["why"]
    assert "visa-docs" in m["groups"]


@pytest.mark.parametrize("kind", list(_QUOTE_SITES))
def test_the_same_words_unquoted_do_bind_the_note(vlog, kind):
    _visa_world(vlog)
    _QUOTE_SITES[kind](vlog, "微信聊天导出 visa")
    m = _match(vlog, "微信聊天导出 visa")
    assert m["verdict"] == "confident" and not m["pick"]["quotes_sentence"]
    assert (m["pick"]["kind"], m["pick"]["group"]) == (kind, _QUOTER[kind])


# The edges of an echo, each against the same note unquoted (which binds): a
# sentence with one word the quote lacks (6 of 7 tokens, above ECHO_SHARE) and
# a three-word sentence (ECHO_WORDS) are still echoes.
@pytest.mark.parametrize("quoted,text", [("微信聊天导出 visa", "微信聊天导出 visa zebra"),
                                         ("微信聊天 visa", "微信聊天 visa")])
@pytest.mark.parametrize("wrap,want", [("`{}`", "unsure"), ("{}", "confident")])
def test_a_near_echo_and_a_three_word_echo_are_still_echoes(vlog, quoted, text, wrap, want):
    _visa_world(vlog)
    _QUOTE_SITES["track"](vlog, wrap.format(quoted))
    m = _match(vlog, text)
    assert (m["verdict"], m["candidates"][0]["group"]) == (want, "session-manager")


# Quoted text the sentence only mentions binds as before: a CI job name (in a
# longer sentence, and typed alone: two words is below ECHO_WORDS), a command,
# a quoted Chinese term, a quoted command plus a word of the track's own name,
# and a note that also says the quoted words outside the quote.
@pytest.mark.parametrize("site,said,text,want", [
    ("track", "`Engine conformance` is red on main", "Engine conformance red", "repo-hygiene"),
    ("track", "`Engine conformance` is red on main", "Engine conformance", "repo-hygiene"),
    ("track", "copy with `robocopy /XC /XN /XO`, then `chkdsk /f`", "robocopy chkdsk storage", "repo-hygiene"),
    ("project", "政策“一车一桩”目标", "一车一桩 索引", "file-indexing"),
    ("track", "reply with `--output-format stream-json`", "stream-json output format aura", "aura-voice"),
    ("track", "微信聊天导出 for the visa case; fixture `微信聊天导出 visa`", "微信聊天导出 visa", "wechat-export"),
    # The quote holds a word the prose lacks, but no word the sentence matched.
    ("track", "微信聊天导出 for the visa case; fixture `微信聊天导出 visa zebra`", "微信聊天导出 visa",
     "wechat-export"),
    # Typed alone: a two-word Chinese term is three bigrams, and an identifier
    # is three tokens, but each is a name, not a sentence (the 3rd review).
    ("project", "政策“一车一桩”目标", "一车一桩", "file-indexing"),
    ("track", "fix `codex_day_usage` in billing", "codex_day_usage", "cost-tools"),
    ("track", "see `usage_ingest.py::codex_session_id`", "continue usage_ingest.py::codex_session_id", "cost-tools"),
])
def test_a_quote_the_sentence_only_mentions_still_binds(vlog, site, said, text, want):
    _fillers(vlog)
    # Rivals sharing the sentence's other words, as on the live vault.
    _track(vlog, "core-infra", "Kernel plumbing", ["**[open-code]** output format of stream json logs"])
    _track(vlog, "log-tools", "Logs", ["**[open-code]** json output format for the backup stream"])
    if site == "track":
        _track(vlog, want, "Keep the repo healthy", [f"**[open-code]** {said}"])
    else:
        project(vlog, want, "status: active", f"## Goal\n{said}\n")
    m = _match(vlog, text)
    assert m["verdict"] == "confident" and m["pick"]["group"] == want and not m["pick"]["quotes_sentence"]


# A quoted name retyped whole cannot be told from a quoted sentence: it is
# asked about, and it stays first (the 2nd cut dropped these to "new").
@pytest.mark.parametrize("said,text", [
    ("copy with `robocopy /XC /XN /XO`", "robocopy /XC /XN /XO"),
    ("build the 「微信聊天导出」 tool", "继续微信聊天导出"),
    ("`run the earthing grid touch voltage study for BESS` today", "earthing grid touch voltage"),
])
def test_a_quoted_name_retyped_whole_is_asked_about_not_lost(vlog, said, text):
    _fillers(vlog)
    _track(vlog, "site-review", "Keep the site healthy", [f"**[open-code]** {said}"])
    m = _match(vlog, text)
    assert m["verdict"] == "unsure" and m["candidates"][0]["group"] == "site-review"


def test_a_slug_is_named_only_whole_and_chinese_may_touch_it(vlog):
    # Three slugs sharing the same name words: only the exact mention tells
    # them apart. Chinese typed straight against the slug still names it.
    _fillers(vlog)
    _track(vlog, "wombat-zone", "Alpha", ["x"])
    _track(vlog, "wombat-zone-archive", "Beta", ["x"])
    _track(vlog, "big-wombat-zone", "Gamma", ["x"])
    for text, want in [("继续wombat-zone的图", "wombat-zone"),
                       ("wombat-zone-archive", "wombat-zone-archive"),
                       ("big-wombat-zone", "big-wombat-zone")]:
        m = _match(vlog, text)
        assert (m["verdict"], (m["pick"] or {}).get("track")) == ("confident", want), text
    assert _match(vlog, "wombat-zone or big-wombat-zone")["verdict"] == "unsure"   # two named


def test_a_row_id_picks_its_row_spaced_or_joined(vlog):
    _fillers(vlog)
    _track(vlog, "cp", "Cable pulling launch", ["x"])
    plan(vlog, "hosted", "| T7 | sign-up page | — | queued | | |\n| T8 | billing page | — | queued | | |\n",
         track="cp")
    for text in ("接着做 hosted 的 T8", "继续hosted:T8"):
        m = _match(vlog, text)
        assert m["verdict"] == "confident" and m["pick"]["row"] == "T8", text


def test_one_specific_word_in_a_name_ranks_but_does_not_bind(vlog):
    _fillers(vlog)
    _track(vlog, "zebra-crossing", "Kerb notes", ["x"])
    m = _match(vlog, "zebra")
    assert m["candidates"][0]["track"] == "zebra-crossing" and m["verdict"] == "unsure"


def test_a_common_word_is_not_a_specific_one(vlog):
    # "fix the bug": bug is rare, fix is in every brief. One specific word
    # cannot bind, however high the coverage ("fix the bug" bound a 77-day-old
    # track live before this rule).
    for i in range(40):
        _track(vlog, f"filler-{i}", f"topic{i}", [f"fix item{i}"])
    _track(vlog, "bug-hunt", "Hunting", ["fix the crash"])
    m = _match(vlog, "fix the bug")
    assert m["groups"] == ["bug-hunt"] and m["candidates"][0]["specific_words"] == 1
    assert m["verdict"] == "unsure"


def test_low_coverage_does_not_bind_even_with_specific_words(vlog):
    # 3 specific words shared, 5 words nobody has: coverage ~0.66 < CONFIDENT.
    _fillers(vlog)
    _track(vlog, "kiwi-fruit", "Fruit", ["orchard ladder pruning"], last="2026-08-01")
    m = _match(vlog, "kiwi orchard ladder ostrich emu cassowary moa rhea")
    assert m["groups"] == ["kiwi-fruit"]
    assert sb.MATCH_MIN <= m["candidates"][0]["score"] < sb.CONFIDENT
    assert m["verdict"] == "unsure"


def test_words_every_candidate_has_are_not_a_match():
    cands = [_cand("x", {"x"}, {"alpha", "beta"})]
    cands += [_cand(f"f{i}", {f"f{i}"}, {"alpha", "beta", f"w{i}"}) for i in range(30)]
    assert sb.match("alpha beta", cands)["verdict"] == "new"


def test_one_chinese_word_is_one_word_however_many_bigrams(vlog):
    _fillers(vlog)
    _track(vlog, "db-move", "Move", ["数据库迁移", "聊天记录的格式"])
    assert _match(vlog, "帮我看看数据库")["verdict"] == "new"      # 数据库: 2 bigrams, 1 word
    assert _match(vlog, "导出聊天记录")["verdict"] != "new"        # 聊天记录: 2 words
    assert sb._words(["数据", "据库"], sb._terms("数据库")) == 1
    assert sb._words(["聊天", "天记", "记录"], sb._terms("聊天记录")) == 2


def test_the_recent_of_two_equal_tracks_ranks_first(vlog):
    _fillers(vlog)
    _track(vlog, "lynx-a", "lynx habitat survey", ["x"], last="2026-07-01")
    _track(vlog, "lynx-b", "lynx habitat survey", ["x"], last="2026-09-22")
    assert [c["track"] for c in _match(vlog, "lynx habitat survey")["candidates"][:2]] == ["lynx-b", "lynx-a"]


def test_a_crashed_session_is_offered_back_by_its_tag(vlog):
    _fillers(vlog)
    crashed = [{"state": sb.BAD, "transcript": "x.jsonl", "title": "Penguin census", "reason": "ended: not bound",
                "offer": "claude --resume abcd1234-x", "sid": "abcd1234",
                "tests": {"remembered": {"briefs": []}}}]
    m = _match(vlog, "继续 #abcd1234", crashed)
    assert m["verdict"] == "confident" and m["pick"]["kind"] == "unhandled-session"
    assert m["pick"]["command"] == "claude --resume abcd1234-x"


def test_a_project_matches_by_its_name_and_its_goal(vlog):
    _fillers(vlog)
    project(vlog, "otter-den", "status: active", "## Goal\nRebuild the riverbank shelter\n")
    by_goal = _match(vlog, "rebuild riverbank shelter")
    assert by_goal["verdict"] == "confident" and by_goal["pick"]["project"] == "otter-den"
    assert by_goal["pick"]["command"] == "" and "no track yet" in by_goal["pick"]["why"]
    by_name = _match(vlog, "otter den")
    assert by_name["verdict"] == "confident" and by_name["pick"]["kind"] == "project"


def _cand(slug: str, name: set, text: set) -> dict:
    return {"kind": "track", "project": "", "track": slug, "plan": "", "row": "", "title": slug,
            "note": "", "command": "", "age": 999, "_name": name, "_text": text, "_say": []}


def test_a_name_hit_counts_double_against_a_prose_hit():
    # visa in A's name vs visa + a common word in B's prose. Only NAME_WEIGHT
    # puts A first: at weight 1 B wins on its extra (common) word.
    # 38 candidates: idf(visa) ~2.6, idf(pack) ~1.7 — A 5.2 vs B 4.4 at weight 2,
    # A 2.6 vs B 4.4 at weight 1. Both clear MIN_MASS either way.
    cands = [_cand("a", {"visa"}, set()), _cand("b", set(), {"visa", "pack"})]
    cands += [_cand(f"p{i}", {f"p{i}"}, {"pack"}) for i in range(6)]
    cands += [_cand(f"f{i}", {f"f{i}"}, {f"w{i}"}) for i in range(30)]
    m = sb.match("visa pack", cands)
    assert [c["track"] for c in m["candidates"][:2]] == ["a", "b"]


@pytest.mark.parametrize("text", [
    "buy a birthday cake for my mum",                          # no shared word at all
    "how do I bake sourdough bread",                            # one rare word in someone's prose
    "plan a weekend hiking trip to the blue mountains",        # mostly words no candidate has
])
def test_an_unrelated_sentence_is_new_work(vlog, text):
    _fillers(vlog)
    _track(vlog, "kitchen-fit", "Kitchen cabinets", ["the bread maker shelf"])
    _track(vlog, "home-storage", "Garage shelving plan", ["plan the trip to the hardware store"],
           last="2026-08-01")
    m = _match(vlog, text)
    assert m["verdict"] == "new", m["candidates"][:2]
    assert m["pick"] is None


def test_naming_plan_and_row_binds_that_row_with_its_command(vlog):
    _fillers(vlog)
    _track(vlog, "sm", "Session manager", ["**[open-code]** x"])
    plan(vlog, "intake", "| S1 | match and check | — | done | 2026-09-20 #aaaa0000 | shipped |\n"
                         "| S2 | intake in resume | S1 | queued | | |\n"
                         "| S3 | start hook | S2 | queued | | |\n", track="sm")
    m = _match(vlog, "继续 intake:S2")
    assert m["verdict"] == "confident"
    assert (m["pick"]["kind"], m["pick"]["row"]) == ("plan-row", "S2")
    assert m["pick"]["command"] == "/eos-session-resume sm intake:S2"
    assert "claimable" in m["pick"]["why"]
    rows = {c["row"]: c for c in m["candidates"] if c["kind"] == "plan-row"}
    assert "S1" not in rows  # done rows are not something to continue
    assert rows["S2"]["score"] > rows["S3"]["score"]
    assert "waits on S2" in rows["S3"]["why"]


def test_a_track_and_its_own_project_are_one_answer_two_projects_are_not(vlog):
    _fillers(vlog)
    _track(vlog, "cable-drum", "Drum schedule checker", ["**[open-code]** drum drawing"])
    project(vlog, "cable-drum", "status: active\ntracks:\n  - cable-drum", "## Goal\nDrum schedule checker\n")
    m = _match(vlog, "drum schedule checker")
    assert {c["kind"] for c in m["candidates"][:2]} == {"track", "project"}
    assert m["groups"] == ["cable-drum"] and m["verdict"] == "confident"
    _track(vlog, "drum-kit", "Drum schedule checker for the band", ["**[open-code]** drum practice"])
    project(vlog, "drum-kit", "status: active\ntracks:\n  - drum-kit", "## Goal\nDrum schedule checker\n")
    m = _match(vlog, "drum schedule checker")
    assert set(m["groups"][:2]) == {"cable-drum", "drum-kit"} and m["verdict"] == "unsure"


def test_a_dead_claim_is_offered_with_a_warning_and_a_live_one_is_not(vlog):
    _fillers(vlog)
    _track(vlog, "t", "Widget work", ["x"])
    plan(vlog, "p", "| P1 | widget gears | — | active | 2026-09-23 #deadbeef | |\n"
                    "| P2 | widget springs | — | active | 2026-09-23 #aaaa1111 | |\n")
    _transcript(vlog, "aaaa1111-0000", "Holder")
    rows = {c["row"]: c for c in _match(vlog, "p widget gears springs")["candidates"] if c["kind"] == "plan-row"}
    assert "claimed by #deadbeef with no live session" in rows["P1"]["why"]
    assert "P2" not in rows


# check — the four tests

def _ts(minute: int) -> str:
    return f"2026-09-23T10:{minute:02d}:00Z"


def _epoch(minute: int) -> float:
    return datetime.datetime(2026, 9, 23, 10, minute, tzinfo=datetime.UTC).timestamp()


def _session(log: Path, sid8: str, lines: list[dict]) -> Path:
    proj = log / "home" / ".claude" / "projects" / "D--x"
    proj.mkdir(parents=True, exist_ok=True)
    p = proj / f"{sid8}-0000-4000-8000-000000000000.jsonl"
    p.write_text("".join(json.dumps(o) + "\n" for o in lines), encoding="utf-8")
    return p


def _said(text: str, minute: int = 0) -> dict:
    return {"type": "user", "timestamp": _ts(minute), "message": {"content": text}}


def _edited(path, minute: int) -> dict:
    return {"type": "assistant", "timestamp": _ts(minute), "message": {"content": [
        {"type": "tool_use", "name": "Edit", "input": {"file_path": str(path)}}]}}


SLASH = ("<command-message>eos-session-resume</command-message>\n"
         "<command-name>/eos-session-resume</command-name>\n<command-args>{}</command-args>")


def _check(log: Path, sid8: str, *, open_=(), minutes_later: int = 30, **kw) -> dict:
    return sb.check(sid8, log, home=log / "home", open_sessions={s: {} for s in open_},
                    now=_epoch(0) + minutes_later * 60, **kw)


def test_a_running_session_bound_to_nothing_is_a_warning(log):
    # #aa364a89 on 2026-11-09: open, untitled, a question about an email, no track.
    _session(log, "aa364a89", [_said("is this a phishing email?")])
    c = _check(log, "aa364a89", open_=["aa364a89"])
    assert c["state"] == sb.WARN and c["tests"]["bound"]["ok"] is False
    assert c["tests"]["ended"]["running"] is True


def test_a_typed_slash_resume_binds_the_session_and_the_board_sees_it(log):
    write(log, "t", brief("t", "2026-09-20", ["**[open-code]** x"]))
    _session(log, "bbbb2222", [_said(SLASH.format("t"))])
    c = _check(log, "bbbb2222", open_=["bbbb2222"])
    assert c["state"] == sb.OK and c["tests"]["bound"]["named"] == ["t"]
    assert [s["tracks"] for s in board(log)["live"]] == [["t"]]


def _repo(vlog: Path) -> Path:
    """A git repo with sim.test.mjs (left dirty) and drive.py (committed)."""
    repo = vlog.parents[2].parent / "repo"
    repo.mkdir(exist_ok=True)
    _git(repo, "init", "-q")
    (repo / "sim.test.mjs").write_text("v1\n", encoding="utf-8")
    # Long enough that git sees a later `git mv` + one-line edit as a rename.
    (repo / "drive.py").write_text("".join(f"line {i}\n" for i in range(30)), encoding="utf-8")
    _git(repo, "add", "sim.test.mjs", "drive.py")
    _git(repo, "commit", "-q", "-m", "v1")
    (repo / "sim.test.mjs").write_text("v2\n", encoding="utf-8")
    return repo


def _hpt_session(vlog: Path, repo: Path, brief_edit: int | None = 10, extra=()) -> None:
    brief_path = vlog / "_next" / "lt.md"
    scratch = "C:/Users/x/AppData/Local/Temp/claude/h/59249585-x/scratchpad/try.js"
    lines = [_said(SLASH.format("lt")), _edited(repo / "sim.test.mjs", 1), _edited(repo / "drive.py", 5),
             _edited(scratch, 6), *extra]
    if brief_edit is not None:
        lines.append(_edited(brief_path, brief_edit))
    lines.append(_edited(scratch, 15))   # scratch after the brief: not work, so the brief is not stale
    _session(vlog, "59249585", lines)


@pytest.fixture
def hpt(vlog):
    """The #59249585 shape: ended by a reboot; edited a repo file now committed,
    one still dirty, a scratchpad file, then wrote its brief, which names the
    session and the dirty file."""
    repo = _repo(vlog)
    _hpt_session(vlog, repo)
    brief_path = vlog / "_next" / "lt.md"
    write(vlog, "lt", brief("lt", "2026-09-23", ["#59249585 left `sim.test.mjs` uncommitted"]))
    os.utime(brief_path, (_epoch(12), _epoch(12)))
    return vlog, repo, brief_path


def test_an_ended_session_whose_brief_postdates_its_work_and_names_its_dirty_file_is_fine(hpt):
    log, _, _ = hpt
    c = _check(log, "59249585")
    assert c["state"] == sb.OK, c
    t = c["tests"]
    assert t["bound"]["named"] == ["lt"] and t["bound"]["briefs_naming"] == ["lt"]
    assert sorted(t["landed"]["work_files"]) == ["drive.py", "sim.test.mjs"]  # not the scratchpad
    assert t["landed"]["unlanded"] == [] and t["remembered"]["ok"] is True


def test_a_brief_older_than_the_last_work_is_not_remembered(hpt):
    log, repo, brief_path = hpt
    _hpt_session(log, repo, brief_edit=3)            # wrote its brief at 10:03, worked on to 10:05
    os.utime(brief_path, (_epoch(4), _epoch(4)))
    c = _check(log, "59249585")
    assert c["state"] == sb.BAD and c["tests"]["remembered"]["ok"] is False
    assert "no brief after its last work" in c["reason"]
    os.utime(brief_path, (_epoch(20), _epoch(20)))   # a brief naming #59249585, rewritten later
    assert _check(log, "59249585")["tests"]["remembered"]["ok"] is True


def test_a_later_touch_of_a_shared_brief_is_not_remembering(vlog):
    # Bound to lt, committed work at 10:05, crashed; another session rewrote
    # lt.md at 10:25 without naming it. That is not this session's handoff.
    repo = _repo(vlog)
    (repo / "sim.test.mjs").write_text("v1\n", encoding="utf-8")   # all committed
    _hpt_session(vlog, repo, brief_edit=None)
    write(vlog, "lt", brief("lt", "2026-09-23", ["somebody else's notes"]))
    os.utime(vlog / "_next" / "lt.md", (_epoch(25), _epoch(25)))
    c = _check(vlog, "59249585")
    assert c["tests"]["landed"]["ok"] is True and c["tests"]["remembered"]["ok"] is False
    assert c["state"] == sb.BAD


def test_writing_its_own_brief_after_the_work_is_remembering(vlog):
    # The brief never names the session; the session's own edit of it, after
    # its last work, is the handoff.
    repo = _repo(vlog)
    (repo / "sim.test.mjs").write_text("v1\n", encoding="utf-8")   # all committed
    _hpt_session(vlog, repo, brief_edit=10)
    write(vlog, "lt", brief("lt", "2026-09-23", ["drive work done"]))
    os.utime(vlog / "_next" / "lt.md", (_epoch(12), _epoch(12)))
    c = _check(vlog, "59249585")
    assert c["tests"]["bound"]["briefs_naming"] == [] and c["tests"]["remembered"]["ok"] is True
    assert c["state"] == sb.OK


def _wrapped_up_then_edited(vlog: Path, rel: str) -> Path:
    """Committed work to 10:05, its own brief at 10:10, then `rel` under the
    log edited at 10:11 (a scratch file follows at 10:15, as in `_hpt_session`)."""
    repo = _repo(vlog)
    (repo / "sim.test.mjs").write_text("v1\n", encoding="utf-8")   # all committed
    f = vlog / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("## Session 1\n", encoding="utf-8")
    _hpt_session(vlog, repo, brief_edit=10)
    t = next((vlog / "home" / ".claude" / "projects" / "D--x").glob("59249585-*.jsonl"))
    lines = [json.loads(x) for x in t.read_text(encoding="utf-8").splitlines()]
    assert lines[-2]["timestamp"] == _ts(10)            # the brief edit, before the last scratch
    lines.insert(-1, _edited(f, 11))
    _session(vlog, "59249585", lines)
    # The brief does not name #59249585, so `remembered` rests on its own brief
    # Edit at 10:10 in the transcript, not on the file's mtime.
    write(vlog, "lt", brief("lt", "2026-11-09", ["drive work done"]))
    return f


def test_the_dated_devlog_written_after_the_brief_is_handoff_not_work(vlog):
    # #5b1c1085 on 2026-11-09: wrapup wrote the devlog, then the brief; an
    # amendment then touched the brief (13:49:45) and the devlog (13:49:47).
    # The later devlog edit is not work done after the brief.
    _wrapped_up_then_edited(vlog, "2026-11-09.md")
    c = _check(vlog, "59249585")
    assert sorted(c["tests"]["landed"]["work_files"]) == ["drive.py", "sim.test.mjs"]
    assert c["tests"]["remembered"]["ok"] is True, c
    assert c["state"] == sb.OK, c


def _work_then_log_edit(vlog: Path, rel: str) -> None:
    """Committed work to 10:05, then one edit under the log at 10:10 and no
    other brief edit. lt.md exists (another session's) but never names it."""
    repo = _repo(vlog)
    (repo / "sim.test.mjs").write_text("v1\n", encoding="utf-8")   # all committed
    f = vlog / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("| Track |\n", encoding="utf-8")
    write(vlog, "lt", brief("lt", "2026-11-09", ["somebody else's notes"]))
    _hpt_session(vlog, repo, brief_edit=None, extra=[_edited(f, 10)])


@pytest.mark.parametrize("rel", ["_next/_index.md", "_next/_board.md",
                                 "_next/lt.sync-conflict-20260725-104221-6TUUOTZ.md", "_next/lt 2.md",
                                 "_next/lt.md.bak", "_next/sub/lt.md", "_plans/lt.md"])
def test_an_edit_under_the_log_that_is_not_a_track_brief_is_not_remembering(vlog, rel):
    # S8's review: a session that only refreshed `_next/_index.md` after its
    # work read "remembered", though it wrote no track brief.
    _work_then_log_edit(vlog, rel)
    c = _check(vlog, "59249585")
    assert c["tests"]["landed"]["ok"] is True and c["tests"]["bound"]["named"] == ["lt"], c
    assert c["tests"]["remembered"]["ok"] is False, c
    assert c["state"] == sb.BAD and "no brief after its last work" in c["reason"]


def test_its_own_track_brief_after_the_work_is_remembering(vlog):
    # The control beside the test above: same shape, the edit is lt.md.
    _work_then_log_edit(vlog, "_next/lt.md")
    c = _check(vlog, "59249585")
    assert c["tests"]["remembered"]["ok"] is True, c
    assert c["state"] == sb.OK, c


def test_another_tracks_brief_after_the_work_is_remembering_and_binds_it(vlog):
    # Bound to lt, but its handoff was other.md: that edit binds the session
    # to `other` too, and it did write a brief after its work.
    write(vlog, "other", brief("other", "2026-11-09", ["notes"]))
    _work_then_log_edit(vlog, "_next/other.md")
    c = _check(vlog, "59249585")
    assert c["tests"]["remembered"]["briefs"] == ["lt", "other"], c
    assert c["tests"]["remembered"]["ok"] is True and c["state"] == sb.OK, c


def _bashed(cmd: str, minute: int) -> dict:
    return {"type": "assistant", "timestamp": _ts(minute), "message": {"content": [
        {"type": "tool_use", "name": "Bash", "input": {"command": cmd}}]}}


@pytest.fixture
def blog(tmp_path):
    """A log dir path with a space in it, as the real vault's has, and its brief."""
    log = (tmp_path / "Notes Vault" / "log").as_posix()
    return log, f"{log}/_next/lt.md"


# Real shapes, from wrapup sessions of 2026-11-05..09 (S12's measurement).
@pytest.mark.parametrize("shape", [
    'cat > "{b}" <<\'EOF\'\n# brief\nEOF',                                              # 9bbc7739
    'B="{b}"; head -5 "$B"; cat > "$B" <<\'EOF\'\n# brief\nEOF',                        # 4387e765
    'echo "- x" >> "{b}"',
    'echo x | tee -a "{b}" >/dev/null',
    'cd "{log}" && sed -i \'s/^a: 4$/a: 3/; s/^b: 4$/b: 3/\' _next/lt.md',              # dc17e265
    'cd "{log}" && python - <<\'PY\'\np=\'_next/lt.md\'; s=open(p,encoding=\'utf-8\').read()\n'
    'open(p,\'w\',encoding=\'utf-8\').write(s)\nPY',                                      # c02a1187
    'python - <<\'PY\'\nfrom pathlib import Path\nb = Path("{b}")\nb.write_text(s, encoding="utf-8")\nPY',
    'python - <<\'PY\'\nPath(r"{b}").write_text(s)\nPY',
    'python - <<\'PY\'\nopen(r"{b}", mode="a").write(s)\nPY',
    'echo a > "{b}"; echo b >> "{b}"',                                        # one path, once
    'echo x &> "{b}"', 'echo x >| "{b}"',
    'cp /tmp/draft.md "{b}"', 'mv -f /tmp/draft.md "{b}"',
    'python -c "open(r\'{b}\', \'w\').write(s)"',
    'python - <<\'PY\'\nb = Path("{b}")\nwith b.open("w") as f:\n    f.write(s)\nPY',
    # A `cd` into `_next` and a bare name (#71f0707b, #36d7e619).
    'cd "{log}/_next" && python - <<\'PY\'\np = "lt.md"\nopen(p, "w").write(s)\nPY',
    'cd "{log}" && cd _next && echo x > lt.md',
    'cd "{log}/_plans" && echo x > ../_next/lt.md',
    'cd /elsewhere && cd "{log}" && sed -i \'s/a/b/\' _next/lt.md',            # the cd in force
    'L="{log}"; cd "$L" && echo x > _next/lt.md',
    # Text that is not a command must not end the scan early, nor move the cd.
    'grep x <<< "abc"\ncat > "{b}" <<\'EOF\'\nx\nEOF',
    'echo $((1<<3))\ncat > "{b}" <<\'EOF\'\nx\nEOF',
    'cd "{log}" && cat >> 2026-11-09.md <<\'EOF\'\ncd /elsewhere\nEOF\nsed -i \'s/a/b/\' _next/lt.md',
    'cat <<-EOF > /tmp/x.txt\n\tx\n\tEOF\necho y > "{b}"',
    # Round 2 of the review: forms that were missed.
    'cat <<\'PY\' | python -\nopen(r"{b}", "w").write(s)\nPY',
    'py -3 - <<\'PY\'\nopen(r"{b}", "w").write(s)\nPY',
    'cp /tmp/draft.md "{b}" 2>/dev/null',
    'python - <<\'PY\'\nimport pathlib\np = pathlib.Path("{b}")\np.write_text(s)\nPY',
    'python - <<\'PY\'\nopen(r"{b}", encoding="utf-8", mode="w").write(s)\nPY',
    'python -X utf8 -c "open(r\'{b}\', \'w\').write(s)"',
    'cd "{log}" && sed -E -i \'s/a/b/\' _next/lt.md', 'cd "{log}" && sed -Ei \'s/a/b/\' _next/lt.md',
    'echo x | tee --append "{b}"',
    'cat > "{b}" <<\\EOF\nx\nEOF',
    'git commit -m "parse <<EOF heredocs" -- x.py\ncat > "{b}" <<\'EOF\'\nx\nEOF',   # `<<` in a string
    'echo \\"hi\\" > "{b}"', 'echo "a \\" b" > "{b}"', 'echo a#b > "{b}"',
    # Round 3: forms that were unpinned, or misread so the real write was hidden.
    'B="{b}"; echo x > "${{B}}"',
    'PYTHONIOENCODING=utf-8 python - <<\'PY\'\nopen(r"{b}", "w").write(s)\nPY',
    'python <<\'PY\'\nopen(r"{b}", "w").write(s)\nPY',
    'python -u - <<\'PY\'\nopen(r"{b}", "w").write(s)\nPY',
    '/usr/bin/python3.13 - <<\'PY\'\nopen(r"{b}", "w").write(s)\nPY',
    'C:/Python313/python.exe - <<\'PY\'\nopen(r"{b}", "w").write(s)\nPY',
    'out=$(python - <<\'PY\'\nopen(r"{b}", "w").write(s)\nPY\n)',
    'python - <<\'PY\'\np = r"{b}"\nopen(p, "w").write(s)\nPY',
    'python - <<\'PY\'\nPath(r"{b}").write_bytes(s)\nPY',
    'python - <<\'PY\'\nx = "a \\" b"; open(r"{b}", "w").write(s)\nPY',
    'python -c "open(\\"{b}\\", \\"w\\").write(s)"',
    'cd "{log}" && sed --in-place \'s/a/b/\' _next/lt.md',
    'echo $\'it\\\'s\' > /tmp/a\necho x > "{b}"',                          # `$'…'` takes `\'`
    'echo $((1 << 3))\necho y > "{b}"',                                    # a shift, not a heredoc
    'x=$((n << 2))\ncat > "{b}" <<\'EOF\'\nx\nEOF',
    '(( y = x<<2 ))\ncat > "{b}" <<\'EOF\'\nx\nEOF',
    'cat > /tmp/n.md <<\'EOF\'\r\nhi\r\nEOF\r\necho y > "{b}"',             # CRLF terminator
])
def test_a_bash_command_that_writes_the_brief_is_read(blog, shape):
    log, b = blog
    assert sb._bash_brief_writes(shape.format(b=b, log=log), "/repo") == [b]


@pytest.mark.parametrize("shape", [
    'cat "{b}"; sed -n \'1,9p\' "{b}"; grep -c x "{b}" 2>/dev/null; wc -l "{b}"',
    # The devlog append quotes the brief, with a `>` in its text: a heredoc body is text.
    'cd "{log}" && cat >> 2026-11-09.md <<\'EOF\'\n- the old brief was rewritten with cat > _next/lt.md\nEOF',
    'python - <<\'PY\'\nwith open(r"{b}", "rb") as f: print(f.read())\nPY',
    'python - <<\'PY\'\np = "{b}"\ns = open(p, "r").read()\nPY',
    'cat > "$UNSET/_next/lt.md" <<\'EOF\'\nx\nEOF',                    # a variable it never set
    'cd "{log}" && cp _next/lt.md /tmp/lt.md.bak',
    'echo x > "{b}.bak"',
    # A `>` or a write call inside a string, a comment or a heredoc body is text.
    'cd "{log}" && echo "- brief moved -> _next/lt.md (S12)" >> 2026-11-09.md',
    'awk \'{{print > "{b}"}}\' /tmp/in.txt',
    '# then: cat > "{b}"\nls',
    'cd "{log}" && cat >> 2026-11-09.md <<\'EOF\'\n- fixed with sed -i \'s/a/b/\' _next/lt.md\nEOF',
    'cd "{log}" && cat >> 2026-11-09.md <<\'EOF\'\nB="{b}"\nEOF\ncat > "$B" <<\'EOF\'\nx\nEOF',
    'cat > notes.md <<\'END-OF\'\necho x > "{b}"\nEND-OF',
    'cat > notes.md <<\\EOF\necho x > "{b}"\nEOF',
    # The variable in force: it held the devlog when written, the brief only when read.
    'F="{log}/2026-11-09.md"; echo x >> "$F"; F="{b}"; cat "$F"',
    # Python code python never runs: a test file, a grep pattern, a comment.
    'cat > /tmp/test_x.py <<\'PY\'\nopen(r"{b}", "w").write(s)\nPY',
    'grep -n \'open("{b}", "w")\' scripts/x.py',
    'python - <<\'PY\'\n# would do: Path(r"{b}").write_text(s)\nprint(1)\nPY',
    'git commit -m "board: count -> _next/lt.md" -- scripts/x.py',
    # Round 2 of the review: a heredoc whose command is not python, though python is on the line.
    'python -m pytest tests/x.py -q && cat >> "{log}/2026-11-09.md" <<\'EOF\'\n- now open(r"{b}", "w") counts\nEOF',
    'echo "python" ; cat > /tmp/n.md <<\'EOF\'\nopen(r"{b}", "w")\nEOF',
    # Python that only holds the call as text: a string being written out, a comment.
    'python - <<\'PY\'\nnew = \'open(r"{b}", "w").write(s)\'\nPath("/tmp/t.py").write_text(new)\nPY',
    'python - <<\'PY\'\nnew = """\nopen(r"{b}", "w").write(s)\n"""\nPY',
    'python - <<\'PY\'\nprint(1)  # open(r"{b}", "w")\nPY',
    'printf "%s" "python -c \'open(r\\"{b}\\", \\"w\\")\'"',
    'ls # then: cat > "{b}"',
    'cd "{log}" && git mv _next/old.md _next/lt.md',                     # a rename, not new content
    # Two variables: the one written is not the brief.
    'D="{log}/2026-11-09.md"; B="{b}"; echo x >> "$D"',
    'python - <<\'PY\'\nd = "{log}/2026-11-09.md"\nb = "{b}"\nopen(d, "a").write(s)\nPY',
    # Round 3: text that only looks like a write.
    '# python -c \'open(r"{b}", "w").write(s)\'\nls',
    'python - <<\'PY\'\ndoc = \'\'\'\np = "{b}"\n\'\'\'\np.write_text(s)\nPY',
    'python - <<\'PY\'\np = "{b}"\nnew = \'p.write_text(s)\'\nPath("/tmp/t.py").write_text(new)\nPY',
    'cd "{log}" && cat >> 2026-11-09.md << \'EOF\'\n- rewrote: cat > _next/lt.md\nEOF',
    'cat > /tmp/n.md <<\'EOF\'\nEOFX: cat > "{b}"\nEOF',
    'cat <<A <<B\nx\nA\ncat > "{b}"\nB',
    'cat <<-EOF > /tmp/n\n  EOF\necho y > "{b}"\nEOF',                     # `<<-` strips tabs only
    'printf $\'\\\'\' ; git commit -m \'note: cat > {b} now\' -- x.py',
    # A heredoc given to a script as data is not python code.
    'python scripts/apply_patch.py <<\'PY\'\nopen(r"{b}", "w").write(s)\nPY',
    'python -m json.tool <<\'EOF\'\nopen(r"{b}", "w")\nEOF',
    'cat <<\'PY\' | python scripts/apply.py\nopen(r"{b}", "w").write(s)\nPY',
    'cat > /tmp/n.md <<\'PY\'; echo \'pipe it | python -\'\nopen(r"{b}", "w")\nPY',
    'cat > /tmp/n.md <<\'PY\' # later: | python -\nopen(r"{b}", "w")\nPY',
    'cat > /tmp/n.md <<\'PY\'\nopen(r"{b}", "w")\nPY\necho done | python -',
    'python -m foo -c \'open(r"{b}", "w").write(s)\'',
    # A rename, however git is spelled.
    'git -C "{log}" mv "{log}/_next/old.md" "{b}"', 'git  mv /tmp/old.md "{b}"',
])
def test_a_bash_command_that_only_reads_or_quotes_the_brief_is_not(blog, shape):
    log, b = blog
    assert sb._bash_brief_writes(shape.format(b=b, log=log), "/repo") == []


def test_a_hyphenated_track_brief_is_read(blog):
    # Most real track slugs have a hyphen (117 of 136 briefs, 2026-11-10).
    log, _ = blog
    b = f"{log}/_next/core-infra.md"
    assert sb._bash_brief_writes(f'cat > "{b}" <<\'EOF\'\nx\nEOF', "/repo") == [b]


def test_a_test_spec_holding_a_brief_path_is_not_a_brief_write():
    # S11's own mutation spec, written with `cat >`: the path is data inside it.
    cmd = ('S=/scratch/mut.py && cat >> "$S" <<\'PY\'\n'
           '    ("hardcoded", \'return bool(rel and rel.as_posix() == "_next/lt.md"\'),\nPY')
    assert sb._bash_brief_writes(cmd, "/repo") == []


def test_a_reused_variable_writes_the_file_it_held_then(blog):
    # 36d7e619: `p` held the brief, was written, then held the index.
    log, b = blog
    cmd = (f"cd \"{log}\" && python -c \"p='_next/lt.md'; open(p,'w').write(s); "
           f"p='_next/_index.md'; open(p,'w').write(t)\"")
    assert sb._bash_brief_writes(cmd, "/repo") == [b, f"{log}/_next/_index.md"]


def test_a_relative_brief_with_no_cd_resolves_under_the_session_cwd(blog):
    _, b = blog
    out = sb._bash_brief_writes("python -c \"open('_next/lt.md','w').write(s)\"", "/repo")
    assert [p.endswith("/repo/_next/lt.md") for p in out] == [True], out   # not the log
    assert sb._bash_brief_writes("echo x > _next/lt.md", "") == []          # no cwd: nowhere


def test_a_cd_inside_a_subshell_ends_with_it(blog):
    log, b = blog
    out = sb._bash_brief_writes(f'(cd "{log}" && git status) && echo x > _next/lt.md', "/repo")
    assert b not in out and [p.endswith("/repo/_next/lt.md") for p in out] == [True], out


def test_a_cd_after_the_write_does_not_move_it(blog):
    log, b = blog
    out = sb._bash_brief_writes(f'echo x > _next/lt.md; cd "{log}"', "/repo")
    assert b not in out and [p.endswith("/repo/_next/lt.md") for p in out] == [True], out


@pytest.mark.skipif(sys.platform != "win32", reason="Git Bash `/d/` and `D:\\` paths exist only on Windows")
def test_a_git_bash_drive_path_or_a_backslash_path_is_the_windows_path():
    cmd = 'cat > "/d/Notes Vault/log/_next/lt.md" <<\'EOF\'\nx\nEOF'
    assert sb._bash_brief_writes(cmd, "D:/emptyos") == ["D:/Notes Vault/log/_next/lt.md"]
    cmd = 'python -c "open(r\'D:\\Notes Vault\\log\\_next\\lt.md\', \'w\').write(s)"'
    assert sb._bash_brief_writes(cmd, "D:/emptyos") == ["D:/Notes Vault/log/_next/lt.md"]


@pytest.mark.parametrize("cmd", [
    "mkdir -p {tmp}/v/_next && echo x > {tmp}/v/_next/other.md",               # a scratch fixture
    "echo x > _next/other.md",                                                 # under the repo cwd
])
def test_a_brief_shaped_write_outside_the_log_is_neither_work_nor_a_brief(vlog, tmp_path, cmd):
    # S12 review #1: wrapped up (lt brief Edit at 10:10), then a Bash write of a
    # `_next/other.md` that is not this log's. It is not work after the brief,
    # and it does not bind the session to `other`.
    repo = _repo(vlog)
    (repo / "sim.test.mjs").write_text("v1\n", encoding="utf-8")   # all committed
    write(vlog, "lt", brief("lt", "2026-11-09", ["notes"]))
    write(vlog, "other", brief("other", "2026-11-09", ["notes"]))
    call = _bashed(cmd.format(tmp=tmp_path.as_posix()), 12)
    call["cwd"] = str(repo)   # the session's shell is in the repo, as in Claude Code
    _hpt_session(vlog, repo, brief_edit=10, extra=[call])
    c = _check(vlog, "59249585")
    assert c["tests"]["bound"]["named"] == ["lt"], c
    assert c["tests"]["remembered"]["ok"] is True and c["state"] == sb.OK, c


@pytest.mark.parametrize("rel,minute", [("_next/lt.md", 3),       # the brief, but BEFORE the work
                                        ("_next/_index.md", 10)])  # after the work, but only the index
def test_a_bash_write_that_is_not_a_brief_after_the_work_is_not_remembering(vlog, rel, minute):
    repo = _repo(vlog)
    (repo / "sim.test.mjs").write_text("v1\n", encoding="utf-8")   # all committed
    write(vlog, "lt", brief("lt", "2026-11-09", ["notes"]))
    p = (vlog / rel).as_posix()
    _session(vlog, "9bbc7739", [_said(SLASH.format("lt")), _bashed(f'cat > "{p}" <<\'EOF\'\nx\nEOF', minute),
                                _edited(repo / "drive.py", 5)])
    c = _check(vlog, "9bbc7739")
    assert c["tests"]["remembered"]["ok"] is False and c["state"] == sb.BAD, c


def test_a_relative_bash_write_resolves_against_that_calls_cwd(vlog):
    # The shell's directory can move between calls; each Bash line carries its own.
    repo = _repo(vlog)
    (repo / "sim.test.mjs").write_text("v1\n", encoding="utf-8")
    write(vlog, "lt", brief("lt", "2026-11-09", ["notes"]))
    first = _said("finish it")
    first["cwd"] = str(repo)
    call = _bashed("echo x >> _next/lt.md", 10)
    call["cwd"] = str(vlog)
    _session(vlog, "9bbc7739", [first, _edited(repo / "drive.py", 5), call])
    c = _check(vlog, "9bbc7739")
    assert c["tests"]["bound"]["named"] == ["lt"] and c["tests"]["remembered"]["ok"] is True, c


def test_a_long_command_is_read_quickly():
    # S12 review #6: an unanchored `(\w+)` backtracked at every position of a
    # word run, 26 s on 50 KB. Real commands peak near 25 KB.
    cmd = "python - <<'PY'\nx = '_next' + '" + "a" * 50_000 + "'\nPY"
    t = time.perf_counter()
    assert sb._bash_brief_writes(cmd, "/repo") == []
    assert time.perf_counter() - t < 1.0


def test_a_brief_written_from_bash_after_the_work_is_remembering_and_binds(vlog):
    # #9bbc7739: no Edit of any brief, no `/eos-session-resume lt`; `cat >` at 10:10.
    repo = _repo(vlog)
    (repo / "sim.test.mjs").write_text("v1\n", encoding="utf-8")   # all committed
    write(vlog, "lt", brief("lt", "2026-11-09", ["notes"]))
    b = (vlog / "_next" / "lt.md").as_posix()
    _session(vlog, "9bbc7739", [_said("finish the life plan"), _edited(repo / "drive.py", 5),
                                _bashed(f'cat > "{b}" <<\'EOF\'\n# lt\nEOF', 10)])
    c = _check(vlog, "9bbc7739")
    assert c["tests"]["bound"]["named"] == ["lt"], c
    assert c["tests"]["remembered"]["ok"] is True and c["state"] == sb.OK, c
    # The same session reading its brief instead: not remembered, not bound.
    _session(vlog, "9bbc7739", [_said("finish the life plan"), _edited(repo / "drive.py", 5),
                                _bashed(f'cat "{b}"', 10)])
    c = _check(vlog, "9bbc7739")
    assert c["tests"]["bound"]["named"] == [] and c["tests"]["remembered"]["ok"] is False, c


def test_is_track_brief(tmp_path):
    log = tmp_path / "log"
    yes = [log / "_next" / "lt.md", log / "_next" / "cable-drum.md"]
    no = [log / "_next" / "_index.md", log / "_next" / "lt.md.bak", log / "_next" / "lt",
          log / "_next" / "lt 2.md", log / "_next" / "lt.conflict.md", log / "lt.md",
          log / "_next" / "sub" / "lt.md", tmp_path / "other" / "_next" / "lt.md"]
    assert [sb._is_track_brief(p.as_posix(), log) for p in yes] == [True, True]
    assert [p.name for p in no if sb._is_track_brief(p.as_posix(), log)] == []
    if sys.platform == "win32":   # an Edit's file_path may come as `D:\…`
        assert sb._is_track_brief(str(yes[0]).replace("/", "\\"), log)


def test_a_session_whose_only_edits_are_handoff_says_so(log):
    # #71f0707b's shape: a patch under `_plans/` and the devlog, nothing else.
    # Not "no Edit/Write work": it did edit, only handoff files.
    _session(log, "71f0707b", [_said(SLASH.format("t")), _edited(log / "_plans" / "p.S7.patch", 1),
                               _edited(log / "2026-11-09.md", 2)])
    c = _check(log, "71f0707b")
    assert c["state"] == sb.OK and "only writes seen were handoff" in c["reason"], c
    _session(log, "71f0707c", [_said("what is a sheath loss?")])
    assert _check(log, "71f0707c")["reason"] == "ended, no Edit/Write work to hand off"


@pytest.mark.parametrize("rel", ["2026-11-09-kb-audit.md", "sub/2026-11-09.md",
                                 "audit-2026-11-09.md", "kb-ui-audit.md"])
def test_a_dated_file_that_is_not_the_devlog_is_work(vlog, rel):
    # A dated report beside the devlog (date first or last), a dated file one
    # level down, or an undated root note is work: written after the brief,
    # the brief no longer covers it.
    _wrapped_up_then_edited(vlog, rel)
    c = _check(vlog, "59249585")
    assert rel.split("/")[-1] in " ".join(c["tests"]["landed"]["work_files"]), c
    assert c["tests"]["remembered"]["ok"] is False, c
    assert c["state"] == sb.BAD


def test_a_rename_not_yet_committed_has_not_landed(hpt):
    log, repo, _ = hpt
    text = (repo / "drive.py").read_text(encoding="utf-8")
    (repo / "drive.py").write_text(text.replace("line 3\n", "line three\n"), encoding="utf-8")
    _git(repo, "add", "drive.py")
    _git(repo, "mv", "drive.py", "moved.py")
    out = subprocess.run(["git", "-C", str(repo), "status", "--porcelain=v1"], capture_output=True, text=True).stdout
    assert out.startswith("R"), out          # git reads it as a rename, the shape under test
    c = _check(log, "59249585")
    assert "drive.py" in c["tests"]["landed"]["unlanded"] and c["state"] == sb.BAD


@pytest.mark.parametrize("raw,files,dirs", [
    (b"RM b.py\0a.py\0", {"a.py", "b.py"}, ()),             # staged rename, both names dirty
    (b" R c.py\0a.py\0 M z.py\0", {"a.py", "c.py", "z.py"}, ()),   # worktree rename (Y column)
    (b"?? new dir/\0 M has space.py\0", {"has space.py"}, ("new dir/",)),
])
def test_porcelain_parse(raw, files, dirs):
    assert sb.parse_porcelain(raw) == (files, dirs)


def test_a_new_file_in_an_untracked_dir_is_dirty(hpt):
    log, repo, _ = hpt
    (repo / "newdir").mkdir()
    (repo / "newdir" / "fresh.py").write_text("x\n", encoding="utf-8")
    _hpt_session(log, repo, extra=[_edited(repo / "newdir" / "fresh.py", 7)])
    assert "newdir/fresh.py" in _check(log, "59249585")["tests"]["landed"]["unlanded"]


def test_a_brief_naming_another_path_with_the_same_file_name_does_not_land_it():
    assert sb._named_in("see `learner-driver/INTENT.md`", "D:/r/apps/personal/learner-driver/INTENT.md")
    assert sb._named_in("INTENT.md: open questions", "D:/r/apps/personal/learner-driver/INTENT.md")
    assert not sb._named_in("refactor `apps/y/app.py` someday", "D:/r/apps/x/app.py")
    assert not sb._named_in("app.py, and apps/y/app.py later", "D:/r/apps/x/app.py")
    assert not sb._named_in("myapp.py", "D:/r/app.py")


def test_gitignored_and_user_global_edits_are_work_no_git_can_vouch_for(hpt):
    log, repo, _ = hpt
    (repo / ".gitignore").write_text("local.toml\n", encoding="utf-8")
    (repo / "local.toml").write_text("x\n", encoding="utf-8")
    skill = log / "home" / ".claude" / "skills" / "foo" / "SKILL.md"
    _hpt_session(log, repo, extra=[_edited(repo / "local.toml", 7), _edited(skill, 8)])
    t = _check(log, "59249585")["tests"]["landed"]
    assert str(repo / "local.toml").replace("\\", "/") in t["outside_git"]
    assert any(p.endswith("skills/foo/SKILL.md") for p in t["outside_git"])
    assert "local.toml" not in t["work_files"]


def test_a_session_that_only_edited_a_user_global_skill_did_work(log):
    skill = log / "home" / ".claude" / "skills" / "foo" / "SKILL.md"
    _session(log, "dddd5555", [_said("fix the skill"), _edited(skill, 1)])
    c = _check(log, "dddd5555")
    assert c["state"] == sb.BAD and "no Edit/Write work" not in c["reason"]


def test_a_subagents_edits_are_its_parents_work(hpt):
    log, repo, _ = hpt
    (repo / "drive.py").write_text("v2\n", encoding="utf-8")          # dirty, named nowhere
    p = _session(log, "59249585", [_said(SLASH.format("lt"))])          # the parent only delegated
    sub = p.parent / p.stem / "subagents"
    sub.mkdir(parents=True)
    (sub / "agent-1.jsonl").write_text(json.dumps(_edited(repo / "drive.py", 2)) + "\n", encoding="utf-8")
    c = _check(log, "59249585")
    assert c["tests"]["landed"]["unlanded"] == ["drive.py"] and c["state"] == sb.BAD


def test_a_brief_a_subagent_wrote_from_bash_is_its_parents(vlog):
    # The parent did the work and delegated the wrapup; the subagent wrote the brief with `cat >`.
    repo = _repo(vlog)
    (repo / "sim.test.mjs").write_text("v1\n", encoding="utf-8")   # all committed
    write(vlog, "lt", brief("lt", "2026-11-09", ["notes"]))
    p = _session(vlog, "9bbc7739", [_said("finish it"), _edited(repo / "drive.py", 5)])
    sub = p.parent / p.stem / "subagents"
    sub.mkdir(parents=True)
    b = (vlog / "_next" / "lt.md").as_posix()
    (sub / "agent-1.jsonl").write_text(json.dumps(_bashed(f'cat > "{b}" <<\'EOF\'\nx\nEOF', 10)) + "\n",
                                       encoding="utf-8")
    c = _check(vlog, "9bbc7739")
    assert c["tests"]["remembered"]["ok"] is True and c["state"] == sb.OK, c


def test_dirty_work_no_brief_names_is_not_landed_and_the_offer_depends_on_age(hpt):
    log, _, brief_path = hpt
    brief_path.write_text(brief("lt", "2026-09-23", ["#59249585 did things"]), encoding="utf-8")
    os.utime(brief_path, (_epoch(12), _epoch(12)))
    c = _check(log, "59249585", minutes_later=23 * 60)
    assert c["state"] == sb.BAD and c["tests"]["landed"]["unlanded"] == ["sim.test.mjs"]
    assert c["offer"] == "claude --resume 59249585-0000-4000-8000-000000000000"
    old = _check(log, "59249585", minutes_later=25 * 60)   # past a day: rebuild, not resume
    assert old["offer"].startswith("rebuild the brief of lt")


def test_the_resume_offer_names_the_directory_the_session_ran_in(hpt):
    log, repo, brief_path = hpt
    brief_path.write_text(brief("lt", "2026-09-23", ["#59249585 did things"]), encoding="utf-8")
    os.utime(brief_path, (_epoch(12), _epoch(12)))
    p = next((log / "home" / ".claude" / "projects").rglob("59249585*.jsonl"))
    lines = p.read_text(encoding="utf-8").splitlines()
    first = json.loads(lines[0])
    first["cwd"] = "D:\\emptyos\\apps\\personal"
    p.write_text("\n".join([json.dumps(first)] + lines[1:]) + "\n", encoding="utf-8")
    assert _check(log, "59249585")["offer"] == (
        'cd "D:\\emptyos\\apps\\personal" && claude --resume 59249585-0000-4000-8000-000000000000')


def test_transcript_times_are_read_as_utc():
    assert sb._when("2026-09-23T10:00:00Z") == _epoch(0)
    assert sb._when("2026-09-23T15:00:00+05:00") == _epoch(0)


def test_a_session_whose_transcript_is_gone_cannot_be_verified(log):
    # #67f1f27c nature-math: the transcript is gone; a later brief names it.
    write(log, "nm", brief("nm", "2026-09-23", ["the session (#67f1f27c) left no brief"]))
    c = _check(log, "67f1f27c")
    assert c["state"] == sb.BAD and "no transcript found" in c["reason"]
    assert c["tests"]["bound"]["briefs_naming"] == ["nm"]
    assert "nm" in c["offer"]


def test_an_ended_session_still_holding_a_claim_is_not_ended_cleanly(log):
    write(log, "t", brief("t", "2026-09-20", ["**[open-code]** x"]))
    plan(log, "p", "| P1 | a | — | active | 2026-09-23 #cccc3333 | |\n")
    _session(log, "cccc3333", [_said("hello")])
    c = _check(log, "cccc3333")
    assert c["state"] == sb.BAD and c["tests"]["ended"]["holds"] == ["p · P1"]
    assert c["offer"] == "release or close p · P1"
    assert c["tests"]["bound"]["claims"] == ["p · P1 (active)"]


def test_an_ended_question_session_has_nothing_to_hand_off(log):
    _session(log, "dddd4444", [_said("what is the time in Tokyo?")])
    assert _check(log, "dddd4444")["state"] == sb.OK


def _aged(path: Path, minute: int) -> None:
    os.utime(path, (_epoch(minute), _epoch(minute)))


def test_codex_edits_are_unknown_so_an_ended_codex_session_is_a_warning(log):
    _codex_rollout(log, CODEX_ID)
    _aged(next((log / "home" / ".codex").rglob("*.jsonl")), 0)
    c = _check(log, "83e09c50", minutes_later=180)      # 3 h quiet: ended
    assert c["source"] == "codex" and c["tests"]["landed"]["ok"] is None
    assert c["state"] == sb.WARN and "Codex" in c["reason"]


def test_a_codex_session_is_running_while_its_rollout_is_fresh(log):
    # The registry lists Claude sessions only: a live Codex holder must not read
    # as ended, or the board offers to release its claim.
    plan(log, "p", "| P1 | a | — | active | 2026-09-23 #83e09c50 | |\n")
    _codex_rollout(log, CODEX_ID)
    _aged(next((log / "home" / ".codex").rglob("*.jsonl")), 0)
    c = _check(log, "83e09c50", minutes_later=10)
    assert c["tests"]["ended"]["running"] is True and c["state"] == sb.OK and c["offer"] == ""
    assert sb.check_recent(log, home=log / "home", open_sessions={}, now=_epoch(10), hours=10 ** 6,
                           ended_only=True) == []


def test_without_a_registry_a_fresh_claude_transcript_is_running(log):
    p = _session(log, "abab1212", [_said("hi")])
    _aged(p, 0)
    run = sb.check("abab1212", log, home=log / "home", open_sessions=None, now=_epoch(10))
    assert run["tests"]["ended"]["running"] is True
    old = sb.check("abab1212", log, home=log / "home", open_sessions=None, now=_epoch(0) + 3 * 3600)
    assert old["tests"]["ended"]["running"] is False


def test_a_codex_exec_run_is_a_machine_run_not_a_session(log):
    _codex_rollout(log, CODEX_ID)
    p = next((log / "home" / ".codex").rglob("*.jsonl"))
    p.write_text(json.dumps({"type": "session_meta", "payload": {"source": "exec"}}) + "\n"
                 + p.read_text(encoding="utf-8"), encoding="utf-8")
    assert _check(log, "83e09c50")["reviewer"] is True
    assert sb.check_recent(log, home=log / "home", open_sessions={}, hours=10 ** 6) == []


def test_check_rejects_a_tag_that_is_not_one(log):
    with pytest.raises(ValueError, match="not a session tag"):
        _check(log, "zz")


def test_a_transcript_summary_is_reused_until_the_file_changes(log):
    p = _session(log, "eeee5555", [_said("/eos-session-resume t"), _edited("D:/x/a.py", 1)])
    cache: dict = {}
    first = sb.transcript_summary("claude", p, cache)
    assert first["acts"] == ["session-resume t"] and [fp for _, fp in first["edits"]] == ["D:/x/a.py"]
    assert sb.transcript_summary("claude", p, cache) is first
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(_edited("D:/x/b.py", 2)) + "\n")
    assert [fp for _, fp in sb.transcript_summary("claude", p, cache)["edits"]] == ["D:/x/a.py", "D:/x/b.py"]


def test_the_transcript_cache_hits_after_a_round_trip_to_disk(log, monkeypatch):
    p = _session(log, "eeee6666", [_said("/eos-session-resume t")])
    cache: dict = {}
    sb.transcript_summary("claude", p, cache)
    sb.save_transcript_cache(cache, log / "c.json")
    loaded = sb.load_transcript_cache(log / "c.json")
    assert "first_prompt" not in json.dumps(loaded)          # no prompt text kept on disk

    def boom(*a):
        raise AssertionError("read again despite an unchanged file")
    monkeypatch.setattr(sb, "read_transcript", boom)
    assert sb.transcript_summary("claude", p, loaded)["acts"] == ["session-resume t"]
    monkeypatch.setattr(sb, "CACHE_VERSION", sb.CACHE_VERSION + 1)
    with pytest.raises(AssertionError, match="read again"):
        sb.transcript_summary("claude", p, loaded)        # a new format never trusts an old entry


def test_cli_match_and_check_print_json(vlog, monkeypatch, capsys):
    _fillers(vlog)
    _track(vlog, "cable-drum", "Drum calculator", ["x"])
    monkeypatch.setattr(sb.Path, "home", staticmethod(lambda: vlog / "home"))
    monkeypatch.setattr(sb, "TRANSCRIPT_CACHE", vlog / "cache.json")
    monkeypatch.setattr(sys, "argv", ["sb", "--log-dir", str(vlog), "match", "cable-drum", "--json"])
    assert sb.main() == 0
    out = json.loads(capsys.readouterr().out)
    assert out["data"]["verdict"] == "confident" and out["data"]["pick"]["track"] == "cable-drum"
    assert out["message"].startswith("confident:")
    assert (vlog / "cache.json").exists()
    (vlog / "cache.json").unlink()  # so the check below must write its own
    _session(vlog, "abcd1234", [_said("hi")])
    monkeypatch.setattr(sys, "argv", ["sb", "--log-dir", str(vlog), "check", "--session", "abcd1234", "--json"])
    assert sb.main() == 0
    assert json.loads(capsys.readouterr().out)["data"]["sessions"][0]["sid"] == "abcd1234"
    assert (vlog / "cache.json").exists()
    monkeypatch.setattr(sys, "argv", ["sb", "--log-dir", str(vlog), "check", "--session", "nope"])
    with pytest.raises(SystemExit, match="not a session tag"):
        sb.main()
