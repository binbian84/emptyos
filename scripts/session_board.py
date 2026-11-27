"""Session board — one view of every dev track, plan and live agent session.

The per-session tools each see one thing: `/eos-session-resume` opens ONE track,
`/eos-session-wrapup` closes ONE session, `check_plan_staleness.py` reads plans,
`reconcile_tracks.py` reads git evidence. Nothing puts them side by side, so with
~115 tracks the answer to "what is in flight, what is waiting on me, what did I
forget" lived in nobody's head. This is the aggregation the `eos-session-board`
skill reads. It computes lanes and never judges; the skill does the judging.

Lanes — each track lands in exactly ONE, first match wins:

  live      a Claude/Codex session touched in the last --live-minutes ACTED on it
            (typed `session-resume <slug>`, called the resume skill with it, or
            edited `_next/<slug>.md` — reading a brief does not count), or a plan
            on the track has a claimed row (`active`, session cell
            `YYYY-MM-DD #sid8`) or a legacy non-empty `active_task`. A live
            transcript whose tag (`_sid8`: a Claude id's first 8 characters, a
            Codex id's last 8) is a claim's sid8 is that claim's session, so it
            names the plan's track without having typed it.
  parked    frontmatter `parked:` set by this script's `park` command. Ahead of
            kevin/ready on purpose: parking a tagged track has to hide it, or
            park would do nothing visible. Its threads also leave the decision queue.
  kevin     has an open thread tagged `[decision-Kevin]` or `[blocked-human]`.
            Deliberately wider than `dev_tracks.blocked_human`, which matches
            only `[blocked-human]` — on 2026-09-23 that left 20 open
            `[decision-Kevin]` threads out of "waiting on Kevin" (31 in all).
  ready     has an `[open-code]` thread: work Claude can start without him.
  dormant   untouched > 30 days and nothing tagged.
  untagged  everything else — open threads nobody classified.

Projects (plan project-session-integration P3): every `tag: project` note under
`10_Projects/` except area homes and completed/archived ones, in one table by
deadline — progress (plan rows, checkboxes, the open milestone, subprojects),
the next session task, the next personal task and who holds a claim. Tracks map
to projects through a project's `tracks:`; a track no project names is unowned.
Reviewer sessions (an auto security review, known by its first prompt; a Codex
sub-thread) are listed apart and never counted as work in progress or used to
put a track in a lane — but a claim they hold still counts as held.
Orphan inbox tasks: human (non-machine) open inbox lines unchanged for more
than 7 days by `git blame -w -M` (the last edit, not the creation — an edited
task reads younger); without git their age is unknown, never assumed fresh.

Dispatch (P4): `dispatch [--project X] [--slots N]` walks each project's open
plans into dependency waves (wave 1 can start now; one wave runs in parallel),
prints `/eos-session-resume <track> <plan>:<id>` — the form resume claims that
exact row from — tags the steps that wait on Kevin, and fills only the free
session slots, earliest deadline first. Two gates decide how many slots are
free (Kevin, 2026-09-28): at most WIP_CAP working Claude sessions (every Claude
session in the live window; Codex, auto reviews and any `--not-counted` sid —
the supervisor — excluded), and no new session at all while the machine's
commit charge is at or above COMMIT_LIMIT_GB.

Mutations (`park` / `unpark` / `close` / `merge`) are DRY-RUN unless `--apply`,
match a track by its EXACT slug only (a substring close once shut three
unrelated entries — CLAUDE.md § Session Housekeeping), and re-read each file at
apply time rather than at plan time. There is no lock: a write another session
lands between that read and ours is lost, so run them when no wrapup is mid-way.
An archive never overwrites — a second close the same day gets a `-2` suffix.

Intake (plan session-intake S1): `match "<text>"` ranks the plan rows, tracks,
projects and crashed sessions a sentence could continue (token overlap, no
LLM) and says `confident` / `unsure` / `new`; `check [--session SID8]` runs
four tests on a session (bound / remembered / landed / ended) and gives
✅ / ⚠️ / ❌ with a recovery offer. Both read transcripts through a size+mtime
cache in `data/session-board/`.

Run:
  python scripts/session_board.py [--json] [--write] [--live-minutes N]
  python scripts/session_board.py match "<text>" [--json] [--limit N]
  python scripts/session_board.py check [--session SID8] [--hours N] [--json]
  python scripts/session_board.py park  <slug> --reason "..." [--apply]
  python scripts/session_board.py unpark <slug> [--apply]
  python scripts/session_board.py close <slug> --disposition "..." [--apply]
  python scripts/session_board.py merge <into> <from> [--apply]
"""
from __future__ import annotations

import argparse
import ctypes
import datetime
import json
import math
import os
import re
import subprocess
import sys
import time
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from emptyos.frontmatter import parse_frontmatter as parse_fm  # noqa: E402
from emptyos.frontmatter import set_frontmatter_field  # noqa: E402
from emptyos.runtime.atomic_io import atomic_write_text  # noqa: E402
from emptyos.sdk import dev_tracks as dt  # noqa: E402
from emptyos.sdk.project_meta import (  # noqa: E402
    checkbox_counts, markdown_section, milestones, parse_project)
from md_frontmatter import parse_frontmatter  # noqa: E402
from emptyos.plan_table import parse_tasks as parse_task_table  # noqa: E402
from emptyos.plan_table import parse_claim, row_claims  # noqa: E402
from reconcile_tracks import _is_conflict  # noqa: E402
from hook_common import tag_for_id  # noqa: E402
from scanner_lib import emit_json  # noqa: E402
from triage_inbox import MACHINE_LINE  # noqa: E402

LANES = ("live", "parked", "kevin", "ready", "dormant", "untagged")
# `[decision-Bin]` is the spelling from 2026-11-03, after the user retired the
# old nickname; `[decision-Kevin]` stays readable because older briefs and
# plans carry it.
# The lane id stays "kevin" — an internal key, not a name anyone reads.
KEVIN_TAGS = ("[decision-bin]", "[decision-kevin]", "[blocked-human]")
READY_TAG = "[open-code]"
DORMANT_DAYS = dt.STALE_DAYS  # same ">30d = stale" line devboard's classify_track draws
TAIL_BYTES = 256_000  # Claude Code re-writes ai-title every turn, so the last one is near the end
BOARD_NAME = "_board.md"
# An auto review is not work in progress: half of 32 "live" sessions were these
# on 2026-09-26, and counting them made the WIP cap meaningless. Recognised by
# the prompt the review harness always opens with, not by the title — a user can
# title a real work session "Fix security review findings".
REVIEWER_PROMPT = "Review this change for security vulnerabilities."
HIDDEN_STATUSES = ("completed", "archived")
ORPHAN_DAYS = 7  # areas.md: a task may sit in the inbox for at most 7 days


def log_dir() -> Path:
    cfg = tomllib.loads((REPO / "emptyos.toml").read_text(encoding="utf-8"))
    return Path(cfg["notes"]["path"]) / "10_Projects/emptyos/log"


def thread_kind(text: str) -> str:
    low = text.lower()
    if any(t in low for t in KEVIN_TAGS):
        return "kevin"
    if READY_TAG in low:
        return "ready"
    return "untagged"


# ── live sessions ────────────────────────────────────────────────────────────

def _tail(path: Path) -> str:
    with path.open("rb") as fh:
        size = fh.seek(0, os.SEEK_END)
        fh.seek(max(0, size - TAIL_BYTES))
        return fh.read().decode("utf-8", errors="replace")


def _json_lines(text: str) -> list[dict]:
    out = []
    for ln in text.splitlines():
        try:
            o = json.loads(ln)
        except ValueError:
            continue  # the tail's first line is usually cut mid-object
        if isinstance(o, dict):
            out.append(o)
    return out


def _actions(objs: list[dict]) -> list[str]:
    """What the session DID, as short strings — never what it merely read.

    Tool results are excluded on purpose: a session that greps or cats `_next/`
    (this board, a wrapup survey) has every slug in its output, and counting
    those mapped a board session onto tracks it only looked at. Measured on the
    first real run. What counts is intent: text the user typed, a Skill call, and
    an Edit/Write target.
    """
    acts: list[str] = []
    for o in objs:
        t = o.get("type")
        if t == "event_msg" and (o.get("payload") or {}).get("type") == "user_message":
            acts.append(str(o["payload"].get("message", "")))
            continue
        content = (o.get("message") or {}).get("content")
        if t == "user" and o.get("isMeta"):
            # Harness-injected text, e.g. a loaded SKILL.md body. The resume skill's
            # own examples say `/eos-session-resume career`, which mapped every
            # session that ran it onto the career track.
            continue
        if t == "user":
            if isinstance(content, str):
                acts.append(_slash_form(content))
            elif isinstance(content, list):
                acts += [_slash_form(b.get("text", "")) for b in content
                         if isinstance(b, dict) and b.get("type") == "text"]
        elif t == "assistant" and isinstance(content, list):
            for b in content:
                if not (isinstance(b, dict) and b.get("type") == "tool_use"):
                    continue
                inp = b.get("input") or {}
                if b.get("name") == "Skill":
                    acts.append(f"{inp.get('skill', '')} {inp.get('args', '')}")
                elif b.get("name") in ("Edit", "Write", "NotebookEdit"):
                    acts.append(str(inp.get("file_path", "")).replace("\\", "/"))
    return acts


_SLASH_NAME = re.compile(r"<command-name>/?([^<\s]+)</command-name>")
_SLASH_ARGS = re.compile(r"<command-args>([^<]*)</command-args>")


def _slash_form(text: str) -> str:
    """A typed slash command as `<name> <args>`, the way it reads when typed.

    Claude Code stores `/eos-session-resume career` as
    `<command-name>/eos-session-resume</command-name>` … `<command-args>career
    </command-args>`, so `_names` never saw a typed resume, only a Skill call."""
    name, args = _SLASH_NAME.search(text), _SLASH_ARGS.search(text)
    if not name:
        return text
    return f"{name.group(1)} {args.group(1).strip() if args else ''}".strip()


def _names(act: str, slug: str) -> bool:
    # (?![\w-]) not \b: `\b` sits between `cable` and `-pulling`, so `\b` would
    # read `session-resume cable-pulling` as naming the `cable` track too.
    s = re.escape(slug)
    return bool(re.search(rf"session-resume\s+{s}(?![\w-])", act)
                or re.search(rf"_next/{s}\.md$", act))


def _codex_title(path: Path) -> str | None:
    """First typed prompt — Codex rollouts carry no title line of their own.

    None for a sub-thread (`session_meta.parent_thread_id` set): Codex spawns
    one per auto-review, and listing them turned one session into four rows.
    """
    with path.open("rb") as fh:
        head = fh.read(TAIL_BYTES).decode("utf-8", errors="replace")
    for o in _json_lines(head):
        p = o.get("payload") or {}
        if o.get("type") == "session_meta" and p.get("parent_thread_id"):
            return None
        if o.get("type") == "event_msg" and p.get("type") == "user_message":
            return " ".join(str(p.get("message", "")).split())[:40]
    return ""


# Measured 2026-09-28 over the 400 newest transcripts: the first prompt is always
# within the first few lines. The bound only stops a malformed file being read
# to the end; it is far above anything real.
FIRST_PROMPT_LINES = 2000


def _first_prompt(path: Path) -> str:
    """The first thing typed into a Claude transcript.

    Read line by line from the top, not as a fixed-size head: an auto review
    opens with a `queue-operation` line carrying its whole diff, and on
    2026-09-28 (edcfab14) that pushed the first `user` line past a 256 KB head,
    so the review counted as work. The enqueue line carries the prompt itself
    (it equalled the first user prompt in all 319 of 400 transcripts that had
    one), so it is read too."""
    with path.open("rb") as fh:
        for n, raw in enumerate(fh):
            if n >= FIRST_PROMPT_LINES:
                break
            try:
                o = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(o, dict):
                continue
            if (o.get("type") == "queue-operation" and o.get("operation") == "enqueue"
                    and isinstance(o.get("content"), str)):
                return o["content"]
            if o.get("type") != "user" or o.get("isMeta"):
                continue
            c = (o.get("message") or {}).get("content")
            if isinstance(c, str):
                return c
            if isinstance(c, list):
                return " ".join(b.get("text", "") for b in c
                                if isinstance(b, dict) and b.get("type") == "text")
    return ""


_STILL_ACTIVE = 259


def _process_started(pid: int) -> int | None:
    """None when the process is not running; otherwise its creation time as a
    Windows FILETIME, or 0 when it is running but the time can't be read
    (non-Windows, or GetProcessTimes failed)."""
    if not 0 < pid < 2 ** 32:
        return None
    if sys.platform != "win32":
        try:
            os.kill(pid, 0)
        except (OSError, ValueError, OverflowError):
            return None
        return 0
    from ctypes import wintypes
    k32 = ctypes.windll.kernel32
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return None
    try:
        # An exited process can still be opened while anyone holds a handle to
        # it, and it keeps its creation time — the exit code is what says so.
        code = wintypes.DWORD()
        if k32.GetExitCodeProcess(wintypes.HANDLE(h), ctypes.byref(code)) and code.value != _STILL_ACTIVE:
            return None
        t = [wintypes.FILETIME() for _ in range(4)]
        if not k32.GetProcessTimes(wintypes.HANDLE(h), *(ctypes.byref(x) for x in t)):
            return 0
        return (t[0].dwHighDateTime << 32) | t[0].dwLowDateTime
    finally:
        k32.CloseHandle(wintypes.HANDLE(h))


def _is_reviewer_session(home: Path, session_id: str) -> bool:
    """Whether this session's own transcript opens with the review prompt —
    checked for every open session, not only those inside the live window."""
    for f in (home / ".claude" / "projects").glob(f"*/{session_id}.jsonl"):
        try:
            return _first_prompt(f).startswith(REVIEWER_PROMPT)
        except OSError:
            return False
    return False


def open_claude_sessions(home: Path | None = None) -> dict[str, dict] | None:
    """`{sid8: {pid, status, name, entrypoint, reviewer}}` for every Claude Code
    session still open, or None when there is no registry to read.

    Claude Code writes `~/.claude/sessions/<pid>.json` (sessionId, status
    idle/busy/waiting, entrypoint cli/claude-desktop, procStart = the process's
    creation FILETIME), and the file can outlive a crash. An entry counts as
    open when its pid is running and — where both are known — started at
    `procStart`, so a reused pid is not the session.

    Every doubt resolves toward OPEN, because the two errors are not equal: an
    extra session only holds back a slot, while a missing one lets dispatch open
    too many. So an entry that can't be parsed (the registry is Claude Code's
    internal format and may drift) counts as open with status `unreadable`, and
    a missing `procStart` or an unreadable start time does not rule a live pid
    out."""
    home = home or Path.home()
    reg = home / ".claude" / "sessions"
    if not reg.is_dir():
        return None
    out = {}
    for f in reg.glob("*.json"):
        try:
            d = json.loads(f.read_text(encoding="utf-8-sig"))
            pid, sid = int(d["pid"]), str(d["sessionId"])
        except (OSError, ValueError, KeyError, TypeError):
            out[f"?{f.stem}"[:8].lower()] = {"pid": None, "status": "unreadable", "name": f.name,
                                             "entrypoint": "", "reviewer": False}
            continue
        started = _process_started(pid)
        if started is None:
            continue
        want = str(d.get("procStart") or "")
        if started and want.isdigit() and int(want) != started:
            continue  # the pid now belongs to another process
        out[sid[:8].lower()] = {"pid": pid, "status": d.get("status", ""), "name": d.get("name", ""),
                                "entrypoint": d.get("entrypoint", ""),
                                "reviewer": _is_reviewer_session(home, sid)}
    return out


def _sid8(s: dict) -> str:
    """The tag a plan claim stamps for this live session, without the `#`.

    Claude: the first 8 characters of the transcript's id (its file stem).
    Codex: `tag_for_id` of the rollout's thread id, the same function the
    Codex SessionStart hook prints the tag with, so the two always agree.
    """
    if s["source"] == "claude":
        return s["session_id"][:8].lower()
    return tag_for_id(s["session_id"]).lstrip("#")


def live_sessions(minutes: int, slugs: set[str], home: Path | None = None) -> list[dict]:
    """Transcripts modified in the last `minutes`, with the tracks they name.

    Title comes from Claude Code's own `ai-title` / `custom-title` lines, so it
    is the same label the user sees in their session list.
    """
    home = home or Path.home()
    cutoff = time.time() - minutes * 60
    found: list[dict] = []
    cands = [("claude", p) for p in (home / ".claude/projects").glob("*/*.jsonl")]
    cands += [("codex", p) for p in (home / ".codex/sessions").glob("*/*/*/*.jsonl")]
    for source, p in cands:
        try:
            mtime = p.stat().st_mtime
        except OSError:
            continue
        if mtime < cutoff:
            continue
        objs = _json_lines(_tail(p))
        if source == "claude":
            title = next((o.get("customTitle") or o.get("aiTitle") for o in reversed(objs)
                          if o.get("type") in ("custom-title", "ai-title")
                          and (o.get("customTitle") or o.get("aiTitle"))), "")
            reviewer = _first_prompt(p).startswith(REVIEWER_PROMPT)
        else:
            title = _codex_title(p)
            reviewer = title is None  # a sub-thread: Codex spawns one per auto-review
            title = title or ""
        acts = _actions(objs)
        named = sorted(s for s in slugs if any(_names(a, s) for a in acts))
        found.append({
            "source": source, "session_id": p.stem,
            "project": p.parent.name if source == "claude" else "codex",
            "title": title, "idle_min": int((time.time() - mtime) / 60),
            "tracks": named, "reviewer": reviewer,
        })
    return sorted(found, key=lambda s: s["idle_min"])


# ── plans ────────────────────────────────────────────────────────────────────

def plans(plans_dir: Path) -> list[dict]:
    out = []
    for f in sorted(plans_dir.glob("*.md")):
        if f.name.startswith("_") or _is_conflict(f):
            continue
        text = f.read_text(encoding="utf-8", errors="replace")
        fm, body = parse_frontmatter(text)
        # The same row reading check_plan_staleness uses: any task id, anchored
        # on the status cell. An unreadable row counts as "?", never as a status.
        # A row whose text wraps onto a line without a leading `|` ends the
        # table; the rows below it count as "unseen", status unknown, until the
        # plan file is repaired (the staleness checker reports `table_truncated`).
        rows, _, _, left = parse_task_table(body, 0)
        counts: dict[str, int] = {}
        for r in rows:
            st = r["status"] or "?"
            counts[st] = counts.get(st, 0) + 1
        if left:
            counts["unseen"] = left
        active = str(fm.get("active_task") or "").strip()
        # Claims live on the rows, so one plan can hold several at once. An
        # `active` row with no stamp is a half-written claim, not a claim —
        # check_plan_staleness reports it; the board does not act on it.
        claims = [c for c in row_claims(rows, active) if c["stamped"]]
        out.append({
            "plan": fm.get("plan") or f.stem, "track": fm.get("track", ""),
            "problem": fm.get("problem", ""), "active_task": active,
            "claims": claims, "tasks": counts, "file": f.name, "_rows": rows,
        })
    return out


# ── projects ─────────────────────────────────────────────────────────────────

def vault_of(log: Path) -> Path | None:
    """The vault root when `log` is `{vault}/10_Projects/emptyos/log`, else None
    (a test log dir, or an override pointing somewhere else)."""
    if log.parent.name == "emptyos" and log.parents[1].name == "10_Projects":
        return log.parents[2]
    return None


def _is_project(fm: dict) -> bool:
    # emptyos.frontmatter reads both `tags: [project]` and the block form.
    tags = fm.get("tags") or []
    if isinstance(tags, str):
        tags = [tags]
    return "project" in [str(t).strip() for t in tags]


def _norm(v: str | None) -> str:
    """kind/status compared the way the Projects app compares kind (P2
    `is_area_home`): trimmed, lower-case, `_` read as `-`."""
    return (v or "").strip().lower().replace("_", "-")


def _plan_rows(plans_dir: Path, name: str) -> list[dict] | None:
    """Rows of a closed plan in `_plans/done/`, or None if no such plan."""
    f = plans_dir / "done" / f"{name}.md"
    if not f.is_file():
        return None
    _, body = parse_frontmatter(f.read_text(encoding="utf-8", errors="replace"))
    return parse_task_table(body, 0)[0]


def _next_session_task(rows_by_plan: list[tuple[str, list[dict]]]) -> str:
    """First `queued` row, in plan order, whose every dependency is `done`."""
    for plan, rows in rows_by_plan:
        done = {r["id"] for r in rows if r["status"] == "done"}
        for r in rows:
            if r["status"] == "queued" and all(d in done for d in r["deps"]):
                return f"{plan} · {r['id']}: {r.get('task', '')}"
    return ""


def _progress(p: dict) -> str:
    parts = []
    if p["sessions"][1]:
        more = f" +{p['sessions_unseen']} unread" if p.get("sessions_unseen") else ""
        parts.append(f"sessions {p['sessions'][0]}/{p['sessions'][1]}{more}")
    if p.get("missing_plans"):
        parts.append("no such plan: " + ", ".join(p["missing_plans"]))
    if p["tasks"][1]:
        parts.append(f"tasks {p['tasks'][0]}/{p['tasks'][1]}")
    if p["milestone"]:
        parts.append(p["milestone"])
    if p["subprojects"][1]:
        parts.append(f"sub {p['subprojects'][0]}/{p['subprojects'][1]}")
    return " · ".join(parts)


def projects(vault: Path, plan_list: list[dict], today: datetime.date,
             plans_dir: Path | None = None) -> dict:
    """The Projects section: listed rows plus counts of what was left out."""
    root = vault / "10_Projects"
    by_plan = {p["plan"]: p for p in plan_list}
    rows, hidden, homes = [], {}, 0
    notes = []
    for d in sorted(root.iterdir()) if root.is_dir() else []:
        f = d / f"{d.name}.md"
        if not d.is_dir() or d.name.startswith((".", "_")) or not f.exists():
            continue
        text = f.read_text(encoding="utf-8", errors="replace")
        if _is_project(parse_fm(text)):
            notes.append((parse_project(text, d.name), parse_frontmatter(text)[1]))
    children: dict[str, list[str]] = {}
    # Ownership reads EVERY project note: a track named by a completed project
    # or an area home is owned, even though that note is not listed below.
    owners: dict[str, list[str]] = {}
    for meta, _ in notes:
        if meta["parent"]:
            children.setdefault(meta["parent"], []).append(meta["status"] or "")
        for t in meta["tracks"]:
            owners.setdefault(t, []).append(meta["id"])
    for meta, body in notes:
        if _norm(meta["kind"]) == "area-home":
            homes += 1
            continue
        if _norm(meta["status"]) in HIDDEN_STATUSES:
            hidden[_norm(meta["status"])] = hidden.get(_norm(meta["status"]), 0) + 1
            continue
        plans_here = [by_plan[x] for x in meta["plans"] if x in by_plan]
        closed = {x: _plan_rows(plans_dir, x) for x in meta["plans"]
                  if x not in by_plan and plans_dir is not None}
        missing = [x for x in meta["plans"] if x not in by_plan and closed.get(x) is None]
        prow = [r for pl in plans_here for r in pl["_rows"]]
        prow += [r for rs in closed.values() if rs for r in rs]
        unseen = sum(pl["tasks"].get("unseen", 0) for pl in plans_here)
        boxes = checkbox_counts(body)
        open_ms = next((m for m in milestones(body) if m["status"] != "closed"), None)
        ms = ""
        if open_ms:
            c = checkbox_counts(body, open_ms["id"])
            total = c["done"] + c["open"]
            # A milestone with no linked boxes is still worth naming, never "0/0".
            ms = f"{open_ms['id']} {c['done']}/{total}" if total else open_ms["id"]
        kids = children.get(meta["id"], [])
        first_open = re.search(r"(?m)^\s*- \[ \] (.+)$", body)
        left = dt.age_days(meta["deadline"] or "", today) if meta["deadline"] else None
        rows.append({
            "id": meta["id"], "area": meta["area"], "status": meta["status"],
            "deadline": meta["deadline"],
            # age_days is days SINCE a date, so a future deadline comes back negative.
            "days_left": -left if isinstance(left, int) else None,
            "sessions": (sum(r["status"] == "done" for r in prow), len(prow)),
            "sessions_unseen": unseen,
            "missing_plans": missing,
            "tasks": (boxes["done"], boxes["done"] + boxes["open"]),
            "milestone": ms,
            "subprojects": (sum(s == "completed" for s in kids), len(kids)),
            "next_session_task": _next_session_task([(pl["plan"], pl["_rows"]) for pl in plans_here]),
            "next_personal_task": first_open.group(1).strip() if first_open else "",
            "holders": [f"{pl['plan']} · {c['id']}" + (f" #{c['sid']}" if c["sid"] else "")
                        + ("" if c.get("holder_live") else " (no live session)")
                        for pl in plans_here for c in pl["claims"]],
            "tracks": meta["tracks"], "plans": meta["plans"],
            "goal": (markdown_section(body, "Goal") or markdown_section(body, "Goals")).strip()[:600],
        })
    # Deadline first; undated last; ties by id so the order is stable.
    rows.sort(key=lambda r: (r["deadline"] is None, r["deadline"] or "", r["id"]))
    return {"rows": rows, "hidden": hidden, "area_homes": homes, "owners": owners}


def inbox_ages(vault: Path, today: datetime.date) -> dict:
    """Open inbox tasks split into machine output and human tasks, and the human
    ones older than ORPHAN_DAYS by `git blame` author time. `orphans` is None
    when the age cannot be read (no git, no file history) — unknown, not zero."""
    inbox = vault / "10_Projects" / "inbox" / "inbox.md"
    out = {"human_open": 0, "machine_open": 0, "orphans": None}
    if not inbox.exists():
        return out
    lines = inbox.read_text(encoding="utf-8", errors="replace").splitlines()
    human = []
    for n, ln in enumerate(lines, 1):
        if not re.match(r"\s*- \[ \] ", ln):
            continue
        if MACHINE_LINE.search(re.sub(r"^\s*- \[ \] ", "", ln)):
            out["machine_open"] += 1
        else:
            human.append(n)
    out["human_open"] = len(human)
    try:
        blame = subprocess.run(
            ["git", "-C", str(vault), "blame", "-w", "-M", "--line-porcelain", "--",
             str(inbox.relative_to(vault)).replace("\\", "/")],
            capture_output=True, timeout=30, check=True).stdout.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError):
        return out
    when: dict[int, int] = {}
    line_no = 0
    for ln in blame.splitlines():
        m = re.match(r"^[0-9a-f]{40} \d+ (\d+)", ln)
        if m:
            line_no = int(m.group(1))
        elif ln.startswith("author-time ") and line_no:
            when[line_no] = int(ln.split()[1])
    if not when:
        return out
    cutoff = datetime.datetime.combine(today, datetime.time()).timestamp() - ORPHAN_DAYS * 86400
    # Blame dates an uncommitted line "now" (Not Committed Yet), so a task added
    # since the last vault commit is new, never an orphan.
    out["orphans"] = sum(1 for n in human if n in when and when[n] < cutoff)
    return out


# ── tracks ───────────────────────────────────────────────────────────────────

def theme_map(log: Path) -> dict[str, str]:
    p = log / "_themes.toml"
    if not p.exists():
        return {}
    m: dict[str, str] = {}
    for th in dt.parse_themes(p.read_text(encoding="utf-8")):
        for s in th.tracks:
            m.setdefault(s, th.name)
    return m


def scan(log: Path, live_minutes: int, today: datetime.date | None = None,
         home: Path | None = None, vault: Path | None = None) -> dict:
    today = today or datetime.date.today()
    vault = vault if vault is not None else vault_of(log)
    nd = log / "_next"
    themes = theme_map(log)
    raw = []
    conflicts = []
    for f in sorted(nd.glob("*.md")):
        if f.name.startswith("_"):
            continue
        if _is_conflict(f):
            conflicts.append(f.name)
            continue
        fm, body = parse_frontmatter(f.read_text(encoding="utf-8", errors="replace"))
        raw.append((f.stem, fm, dt.parse_track_brief(fm, body)))
    slugs = {s for s, _, _ in raw}
    seen = live_sessions(live_minutes, slugs, home)
    live = [s for s in seen if not s["reviewer"]]
    reviewers = [s for s in seen if s["reviewer"]]
    pl = plans(log / "_plans")
    # A live transcript is matched to the task it claimed by exact session id —
    # the file stem carries the full id, the claim its 8-character tag (`_sid8`).
    # Every session in the window, reviewers included: a claim held by a session
    # that is also a reviewer is still held, not "(no live session)".
    live_sids = {_sid8(s) for s in seen} - {""}
    for p in pl:
        for c in p["claims"]:
            # False means no transcript with this sid in the window: idle or
            # dead, which the board cannot tell apart — widen --live-minutes.
            c["holder_live"] = bool(c["sid"]) and c["sid"] in live_sids
    for s in live:
        sid = _sid8(s)
        s["claims"] = [f"{p['plan']} · {c['id']}" for p in pl for c in p["claims"]
                       if sid and c["sid"] == sid]
        s["tracks"] = sorted(set(s["tracks"]) | {p["track"] for p in pl for c in p["claims"]
                                                 if sid and c["sid"] == sid and p["track"]})
    live_tracks = {t for s in live for t in s["tracks"]}
    claimed = {p["track"] for p in pl if (p["claims"] or p["active_task"]) and p["track"]}

    tracks = []
    for slug, fm, b in raw:
        # A thread OPENING with ~~ is struck out as resolved. Its tag can still sit
        # inside the strike (`~~**[decision-Kevin]** x~~ done`), and counting it
        # kept resolved work in the decision queue.
        threads = [{"text": t["text"], "kind": thread_kind(t["text"])} for t in b.open_threads
                   if not t["text"].startswith("~~")]
        kinds = {t["kind"] for t in threads}
        age = dt.age_days(b.last_session or (fm.get("written") or "")[:10], today)
        age = age if isinstance(age, int) else 999
        if slug in live_tracks or slug in claimed:
            lane = "live"
        elif fm.get("parked"):
            lane = "parked"  # before kevin/ready: parking a tagged track must hide it
        elif "kevin" in kinds:
            lane = "kevin"
        elif "ready" in kinds:
            lane = "ready"
        elif age > DORMANT_DAYS:
            lane = "dormant"
        else:
            lane = "untagged"
        tracks.append({
            "slug": slug, "lane": lane, "theme": themes.get(slug, ""),
            "age_days": age, "last_session": b.last_session,
            "title": b.last_session_title, "purpose": b.purpose,
            "parked": fm.get("parked", ""), "parked_reason": fm.get("parked_reason", ""),
            "threads": threads,
        })
    tracks.sort(key=lambda t: (LANES.index(t["lane"]), t["age_days"]))
    proj = projects(vault, pl, today, log / "_plans") if vault else {
        "rows": [], "hidden": {}, "area_homes": 0, "owners": {}}
    for t in tracks:
        t["projects"] = proj["owners"].get(t["slug"], [])
    for p in pl:
        p.pop("_rows", None)  # parser rows are an input to the table, not board output
    return {"tracks": tracks, "plans": pl, "live": live, "reviewers": reviewers,
            "wip": len(live), "projects": proj,
            "unowned": [t["slug"] for t in tracks if not t["projects"]],
            "inbox": inbox_ages(vault, today) if vault else None,
            "conflict_copies": conflicts,
            "lanes": {ln: sum(t["lane"] == ln for t in tracks) for ln in LANES}}


# ── rendering ────────────────────────────────────────────────────────────────

LANE_HEAD = {
    "live": "🔵 In flight now", "kevin": "🟠 Waiting on Bin",
    "ready": "🟢 Claude can start", "parked": "⏸ Parked",
    "dormant": "⚪ Dormant (>30 days)", "untagged": "▫ Open but untagged",
}


def _cell(s: str, n: int = 110) -> str:
    s = " ".join(str(s).split()).replace("|", "\\|")
    return s if len(s) <= n else s[: n - 1] + "…"


def _days_cell(r: dict) -> str:
    d = r["days_left"]
    if d is None:
        return "—"
    return f"⚠ {-d}d overdue" if d < 0 else f"{d}d"


def _render_projects(board: dict) -> list[str]:
    proj = board["projects"]
    L = ["", f"## Projects ({len(proj['rows'])})", ""]
    if proj["rows"]:
        L += ["| Deadline | Left | Area | Project | Progress | Next session task "
              "| Next personal task | Holder |", "|---|---|---|---|---|---|---|---|"]
        for r in proj["rows"]:
            L.append(f"| {r['deadline'] or '—'} | {_days_cell(r)} | {r['area'] or '—'} "
                     f"| [[{_cell(r['id'], 60)}]] | {_cell(_progress(r), 90) or '—'} | {_cell(r['next_session_task'], 70) or '—'} "
                     f"| {_cell(r['next_personal_task'], 60) or '—'} | {', '.join(r['holders']) or '—'} |")
    else:
        L.append("No project notes found.")
    left_out = [f"{v} {k}" for k, v in sorted(proj["hidden"].items())]
    if proj["area_homes"]:
        left_out.append(f"{proj['area_homes']} area homes")
    if left_out:
        L += ["", "Not listed: " + ", ".join(left_out) + "."]
    ib = board.get("inbox")
    if ib:
        age = "age unknown (no git history)" if ib["orphans"] is None else \
            f"{ib['orphans']} older than {ORPHAN_DAYS} days"
        L += ["", f"Inbox: {ib['human_open']} open human tasks ({age}); "
              f"{ib['machine_open']} machine lines."]
    return L


def render(board: dict, now: str) -> str:
    L = ["---", "type: session-board", "author: ai", f"generated: {now}",
         "generator: scripts/session_board.py --write", "---", "",
         "# Session board", "",
         "Generated — do not edit by hand; rerun `python scripts/session_board.py --write`.", ""]
    L += ["| Lane | Tracks |", "|---|---|"]
    L += [f"| {LANE_HEAD[k]} | {v} |" for k, v in board["lanes"].items()]
    L += _render_projects(board)
    L += ["", f"## Live sessions ({board['wip']} in the window)", ""]
    if board["live"]:
        L += ["| Idle | Source | Title | Tracks named | Claimed task |", "|---|---|---|---|---|"]
        for s in board["live"]:
            L.append(f"| {s['idle_min']}m | {s['source']} | {_cell(s['title'] or s['session_id'][:8])} "
                     f"| {', '.join(s['tracks']) or '—'} | {', '.join(s.get('claims', [])) or '—'} |")
    else:
        L.append("None in the window.")
    if board["reviewers"]:
        titles = ", ".join(_cell(s["title"] or s["session_id"][:8], 40) for s in board["reviewers"])
        L += ["", f"Reviewers ({len(board['reviewers'])}, not counted as work in progress): {titles}"]
    L += ["", "## Plans", "", "| Plan | Track | Claimed | Tasks |", "|---|---|---|---|"]
    for p in board["plans"]:
        tasks = ", ".join(f"{k} {v}" for k, v in sorted(p["tasks"].items()))
        held = ", ".join(
            f"{c['id']}{' #' + c['sid'] if c['sid'] else ''}"
            f"{'' if c['holder_live'] else ' (no live session)'}" for c in p["claims"])
        L.append(f"| [[{p['file'][:-3]}]] | {p['track'] or '—'} | {held or p['active_task'] or '—'} | {tasks} |")
    kev = [(t["slug"], th["text"]) for t in board["tracks"] if t["lane"] != "parked"
           for th in t["threads"] if th["kind"] == "kevin"]
    L += ["", f"## Decision queue ({len(kev)})", ""]
    L += [f"- **{s}** — {_cell(x, 220)}" for s, x in kev]
    for lane in LANES:
        rows = [t for t in board["tracks"] if t["lane"] == lane]
        if not rows:
            continue
        L += ["", f"## {LANE_HEAD[lane]} ({len(rows)})", "",
              "| Track | Project | Theme | Age | Threads | Last session |", "|---|---|---|---|---|---|"]
        for t in rows:
            n = len(t["threads"])
            note = t["parked_reason"] if lane == "parked" else t["title"]
            proj = ", ".join(f"[[{x}]]" for x in t["projects"]) or "—"
            L.append(f"| [[{t['slug']}]] | {proj} | {_cell(t['theme'], 30) or '—'} | {t['age_days']}d "
                     f"| {n} | {_cell(note)} |")
    active_unowned = [t["slug"] for t in board["tracks"]
                      if not t["projects"] and t["lane"] not in ("dormant", "parked")]
    if board["unowned"]:
        L += ["", f"## Tracks no project owns ({len(board['unowned'])})", "",
              f"Listed: the {len(active_unowned)} not dormant or parked; the other "
              f"{len(board['unowned']) - len(active_unowned)} are only counted. "
              "Own one by adding it to a project's `tracks:`.", ""]
        if active_unowned:
            L.append(", ".join(f"[[{s}]]" for s in active_unowned))
    if board["conflict_copies"]:
        L += ["", "## Sync-conflict copies (not read)", ""] + [f"- {c}" for c in board["conflict_copies"]]
    return "\n".join(L) + "\n"


# ── mutations ────────────────────────────────────────────────────────────────

def _brief(log: Path, slug: str) -> Path:
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]*", slug):
        raise SystemExit(f"not a track slug: {slug!r}")
    p = log / "_next" / f"{slug}.md"
    if not p.exists():
        raise SystemExit(f"no track brief named exactly {slug!r} ({p})")
    return p


_ROW_SPLIT = re.compile(r"(?<=\|)(?=\| \[)")      # `…|| [next](next.md) |` — two rows, one line
_ROW_SLUG = re.compile(r"\|\s*\[[^\]]*\]\(([^)]+?)\.md\)")


def _drop_index_rows(log: Path, slugs: list[str]) -> int:
    """Drop the rows whose FIRST cell links `<slug>.md` — and nothing else.

    Matching anywhere in a line is not enough: the real index has two rows fused
    onto one line (`… || [usecase-audit](usecase-audit.md) | …`), and a row's
    prose can link `[[other]]`. Both made a substring drop take a second track's
    row with it. Each fused line is split into its rows, and only the named
    row goes; any rows sharing its line are kept, one per line.
    """
    idx = log / "_next" / "_index.md"
    if not idx.exists():
        return 0
    out, dropped = [], 0
    for ln in idx.read_text(encoding="utf-8").splitlines():
        segs = _ROW_SPLIT.split(ln)
        keep = []
        for seg in segs:
            m = _ROW_SLUG.match(seg)
            if m and m.group(1) in slugs:
                dropped += 1
            else:
                keep.append(seg)
        out += keep if len(keep) != len(segs) else [ln]
    atomic_write_text(idx, "\n".join(out) + "\n")
    return dropped


def _fm_str(s: str) -> str:
    """A one-line double-quoted YAML scalar that `md_frontmatter` reads back as-is.

    That parser strips the outer quotes and does NOT unescape, so `json.dumps`
    turned `waits "GPU"` into `waits \\"GPU\\"` on the way back. Swap out the two
    characters it cannot carry instead of escaping them.
    """
    return '"' + " ".join(s.split()).replace("\\", "/").replace('"', "'") + '"'


def _archive(log: Path, slug: str, disposition: str, today: str) -> Path:
    src = _brief(log, slug)
    text = set_frontmatter_field(src.read_text(encoding="utf-8"), "closed", today)
    text = set_frontmatter_field(text, "closed_disposition", _fm_str(disposition))
    arch = log / "_next" / "archive"
    arch.mkdir(exist_ok=True)
    dest, n = arch / f"{slug}-{today}.md", 2
    while dest.exists():  # a second close the same day must never overwrite the first
        dest, n = arch / f"{slug}-{today}-{n}.md", n + 1
    atomic_write_text(dest, text)
    src.unlink()
    return dest


def _open_threads_block(body: str) -> list[str]:
    """The raw lines of `## Open threads`, sub-bullets and continuations intact."""
    m = re.search(r"(?m)^## Open threads[^\n]*(?:\n|$)", body)
    if not m:
        return []
    nxt = re.search(r"(?m)^## ", body[m.end():])
    block = body[m.end(): m.end() + nxt.start()] if nxt else body[m.end():]
    return [ln for ln in block.rstrip().splitlines() if ln.strip()]


def mutate(args, log: Path) -> tuple[str, list[str]]:
    today = datetime.date.today().isoformat()
    plan: list[str] = []
    if args.cmd in ("park", "unpark"):
        p = _brief(log, args.slug)
        if args.cmd == "park":
            if not args.reason:
                raise SystemExit("park needs --reason (why it waits, and what would wake it)")
            plan = [f"set parked: {today}, parked_reason: {args.reason!r} on {p.name}"]
        else:
            plan = [f"blank parked / parked_reason on {p.name}"]
        if args.apply:
            text = p.read_text(encoding="utf-8")
            if args.cmd == "park":
                text = set_frontmatter_field(text, "parked", today)
                text = set_frontmatter_field(text, "parked_reason", _fm_str(args.reason))
            else:
                text = set_frontmatter_field(text, "parked", '""')
                text = set_frontmatter_field(text, "parked_reason", '""')
            atomic_write_text(p, text)
    elif args.cmd == "close":
        if not args.disposition:
            raise SystemExit("close needs --disposition (shipped / superseded-by <x> / dropped: why)")
        _brief(log, args.slug)
        plan = [f"archive _next/{args.slug}.md → archive/{args.slug}-{today}.md (closed_disposition)",
                f"drop the {args.slug} row from _index.md"]
        if args.apply:
            _archive(log, args.slug, args.disposition, today)
            _drop_index_rows(log, [args.slug])
    elif args.cmd == "merge":
        if args.into == args.src:
            raise SystemExit("merge needs two different tracks")
        into, src = _brief(log, args.into), _brief(log, args.src)

        def moved_lines() -> list[str]:
            # Top-level bullets get a `(from src)` prefix; sub-bullets and prose
            # continuations travel verbatim, so no detail is lost in the move.
            _, sbody = parse_frontmatter(src.read_text(encoding="utf-8"))
            return [f"- (from {args.src}) {ln[2:]}" if ln.startswith(("- ", "* ")) else ln
                    for ln in _open_threads_block(sbody)]

        n = sum(ln.startswith("- (from ") for ln in moved_lines())
        plan = [f"append {n} open thread(s) from {args.src} into {args.into} '## Open threads'",
                f"archive {args.src} (closed_disposition: merged into {args.into}) + drop its index row"]
        if args.apply:
            # Target first, source second: a crash between them duplicates the
            # threads (visible, harmless) rather than losing them.
            add = "\n".join(moved_lines())  # re-read now, not at plan time
            text = into.read_text(encoding="utf-8")
            if add:
                m = re.search(r"(?m)^## Open threads[^\n]*(?:\n|$)", text)
                if m:
                    nxt = re.search(r"(?m)^## ", text[m.end():])
                    at = m.end() + (nxt.start() if nxt else len(text) - m.end())
                    text = text[:at].rstrip("\n") + "\n" + add + "\n\n" + text[at:].lstrip("\n")
                else:
                    text = text.rstrip("\n") + "\n\n## Open threads\n" + add + "\n"
                atomic_write_text(into, text)
            _archive(log, args.src, f"merged into {args.into}", today)
            _drop_index_rows(log, [args.src])
    return ("applied" if args.apply else "dry-run"), plan


# ── dispatch ─────────────────────────────────────────────────────────────────

WIP_CAP = 4             # working Claude sessions at once (Kevin, 2026-09-28)
COMMIT_LIMIT_GB = 90    # no new session at or above this commit charge (Kevin, 2026-09-28)
# A step that waits on Kevin: the plan contract's tags; the gates the north star
# keeps human — deploy, publish, spend, and outbound messages (CLAUDE.md § north
# star), in English and Chinese; and any task that names him ("on Kevin's
# approval"). Errs toward gating: a gated step is only left out of "open now",
# never hidden from the roadmap, and resume can still claim it when named.
KEVIN_GATE = re.compile(
    r"\[(?:decision-(?:bin|kevin)|blocked-human)\]|\bKevin\b|(?-i:\bBin\b)"
    r"|(?:deploy|publish|purchas|spend|payment|billing|outbound|\bsend|\bemail|\bbuy\b)"
    r"|发布|部署|购买|付费|付款|发送",
    re.IGNORECASE)


def commit_charge_gb() -> float | None:
    """This machine's commit charge in GB, or None where it can't be read
    (non-Windows, or the call failed) — the gate then says unknown, never 0.
    Same number as Task Manager's "Committed"."""
    if sys.platform != "win32":
        return None

    class _PerfInfo(ctypes.Structure):  # PERFORMANCE_INFORMATION (psapi.h)
        _fields_ = ([("cb", ctypes.c_uint32)]
                    + [(n, ctypes.c_size_t) for n in (
                        "CommitTotal", "CommitLimit", "CommitPeak", "PhysicalTotal",
                        "PhysicalAvailable", "SystemCache", "KernelTotal", "KernelPaged",
                        "KernelNonpaged", "PageSize")]
                    + [(n, ctypes.c_uint32) for n in ("HandleCount", "ProcessCount", "ThreadCount")])

    info = _PerfInfo()
    info.cb = ctypes.sizeof(info)
    try:
        ok = ctypes.windll.psapi.GetPerformanceInfo(ctypes.byref(info), info.cb)
    except (AttributeError, OSError):
        return None
    if not ok:
        return None
    return info.CommitTotal * info.PageSize / 1024 ** 3


def open_plan_rows(plans_dir: Path) -> dict[str, dict]:
    """`{plan: {track, rows}}` for every open plan (sync-conflict copies skipped)."""
    out = {}
    for f in sorted(plans_dir.glob("*.md")):
        if f.name.startswith("_") or _is_conflict(f):
            continue
        fm, body = parse_frontmatter(f.read_text(encoding="utf-8", errors="replace"))
        out[fm.get("plan") or f.stem] = {"track": fm.get("track", ""),
                                         "rows": parse_task_table(body, 0)[0]}
    return out


def waves(rows: list[dict]) -> tuple[list[list[dict]], list[dict]]:
    """Unfinished rows levelled by `depends_on`: wave 1 depends only on done
    rows; wave n on rows of earlier waves. A `blocked` row sits in its wave but
    unblocks nothing — its dependents are stuck behind it, not shown as the
    next wave. Everything that can't be placed comes back as `stuck` with why:
    an unreadable row, an unknown id, a dependency cycle, or a stuck/blocked row."""
    done = {r["id"] for r in rows if r["status"] == "done"}
    known = {r["id"] for r in rows}
    todo = [r for r in rows if r["status"] != "done" and not r.get("unreadable")]
    placed: set[str] = set()   # in a wave
    passes: set[str] = set()   # in a wave AND able to finish (not blocked)
    out: list[list[dict]] = []
    while True:
        wave = [r for r in todo if r["id"] not in placed
                and all(d in done or d in passes for d in r["deps"])]
        if not wave:
            break
        out.append(wave)
        placed |= {r["id"] for r in wave}
        passes |= {r["id"] for r in wave if r["status"] != "blocked"}
    left = {r["id"]: r for r in rows if r["status"] != "done" and r["id"] not in placed}

    def in_cycle(start: str) -> bool:
        seen, stack = set(), [start]
        while stack:
            for d in left.get(stack.pop(), {}).get("deps", []):
                if d == start:
                    return True
                if d in left and d not in seen:
                    seen.add(d)
                    stack.append(d)
        return False

    stuck = []
    for r in left.values():
        blockers = [d for d in r["deps"] if d not in done and d not in passes]
        if r.get("unreadable"):
            why = "row is unreadable (no status cell) — repair the plan table"
        elif any(d not in known for d in r["deps"]):
            why = "depends on an unknown id: " + ", ".join(d for d in r["deps"] if d not in known)
        elif in_cycle(r["id"]):
            why = "in a dependency cycle: " + ", ".join(blockers)
        else:
            why = "waits on a stuck or blocked row: " + ", ".join(blockers)
        stuck.append({**r, "why": why})
    return out, stuck


def _step(plan: str, track: str, r: dict, wave: int, live_sids: set[str]) -> dict:
    # A blocked row waits on Kevin unless its own tag says Claude can do it.
    gated = bool(KEVIN_GATE.search(r.get("task", ""))) or (
        r["status"] == "blocked" and "[open-code]" not in r.get("task", "").lower())
    sid = parse_claim(r["session"])[1] if r["status"] == "active" else ""
    return {"plan": plan, "id": r["id"], "task": r.get("task", ""), "track": track,
            "status": r["status"], "wave": wave, "kevin": gated,
            "holder": f"#{sid}" if sid else "", "holder_live": bool(sid) and sid in live_sids,
            # The row itself, so resume claims exactly this step (its Step 1).
            "command": f"/eos-session-resume {track} {plan}:{r['id']}" if track else "",
            "why": r.get("why", "")}


def dispatch(board: dict, plan_rows: dict[str, dict], *, project: str | None = None,
             slots: int | None = None, cap: int = WIP_CAP, commit_gb: float | None = None,
             limit_gb: float = COMMIT_LIMIT_GB, not_counted: tuple[str, ...] = (),
             open_sessions: dict[str, dict] | None = None) -> dict:
    """The session roadmap per project and which new sessions to open now.

    Working = every OPEN Claude session (`open_claude_sessions`: idle ones too —
    an open session holding work still occupies a slot), minus auto reviews and
    the `not_counted` sids. Codex never counts. Without the session registry
    the count falls back to transcripts touched in the live window, and says so:
    that count includes windows already closed."""
    skip = {x.strip().lstrip("#").lower()[:8] for x in not_counted}
    reviewers = {s["session_id"][:8].lower() for s in board.get("reviewers", [])}
    if open_sessions is not None:
        working = [{"sid": sid, "status": " ".join(x for x in (
                        v.get("status", ""), "desktop" if v.get("entrypoint") == "claude-desktop" else "") if x)}
                   for sid, v in sorted(open_sessions.items())
                   if sid not in skip and sid not in reviewers and not v.get("reviewer")]
    else:
        working = [{"sid": s["session_id"][:8].lower(), "status": "touched"} for s in board["live"]
                   if s["source"] == "claude" and s["session_id"][:8].lower() not in skip]
    memory_hold = commit_gb is not None and commit_gb >= limit_gb
    free = 0 if memory_hold else max(0, cap - len(working))
    if slots is not None:
        free = min(free, max(0, slots))
    live_tracks = {t for s in board["live"] for t in s["tracks"]}
    live_sids = {_sid8(s) for s in board["live"] + board.get("reviewers", [])} - {""}
    # A claim held by an open session that has idled past the window is still held.
    live_sids |= set(open_sessions or {})
    lane = {t["slug"]: t["lane"] for t in board["tracks"]}

    roadmap, candidates = [], []
    rows = board["projects"]["rows"]
    if project:
        rows = [r for r in rows if r["id"] == project]
    for pr in rows:  # already deadline-sorted
        entry = {"project": pr["id"], "deadline": pr["deadline"], "days_left": pr["days_left"],
                 "waves": [], "stuck": [], "tracks_without_plan": [], "unknown_tracks": [],
                 "missing_plans": list(pr.get("missing_plans", [])), "note": ""}
        plan_tracks = set()
        for name in pr["plans"]:
            info = plan_rows.get(name)
            if not info:
                continue  # closed (in done/) — or unknown, reported via missing_plans
            plan_tracks.add(info["track"])
            ws, stuck = waves(info["rows"])
            for n, wave in enumerate(ws, 1):
                while len(entry["waves"]) < n:
                    entry["waves"].append([])
                entry["waves"][n - 1] += [_step(name, info["track"], r, n, live_sids) for r in wave]
            entry["stuck"] += [_step(name, info["track"], r, 0, live_sids) for r in stuck]
        for t in pr["tracks"]:
            if t in plan_tracks:
                continue
            # Only a track with a brief can be resumed; anything else is a typo.
            (entry["tracks_without_plan"] if t in lane else entry["unknown_tracks"]).append(t)
        if not entry["waves"] and not entry["stuck"]:
            if entry["tracks_without_plan"]:
                entry["note"] = "no plan: open a session on the track"
            else:
                nxt = pr["next_personal_task"]
                entry["note"] = "no session work" + (f"; your next task: {nxt}" if nxt else "")
        roadmap.append(entry)
        # Candidates to start now: first-wave, unclaimed, not waiting on Kevin.
        for st in (entry["waves"][0] if entry["waves"] else []):
            if st["status"] == "queued" and not st["kevin"] and st["track"]:
                candidates.append({**st, "project": pr["id"], "deadline": pr["deadline"]})
        for t in entry["tracks_without_plan"]:
            if lane.get(t) == "ready":  # an [open-code] thread Claude can start
                candidates.append({"project": pr["id"], "deadline": pr["deadline"], "plan": "",
                                   "id": "", "task": "open-code thread", "track": t,
                                   "command": f"/eos-session-resume {t}"})
    picks, used = [], set(live_tracks)
    for c in candidates:
        if len(picks) >= free:
            break
        if c["track"] in used:  # one session per track: two on one collide at commit
            continue
        used.add(c["track"])
        picks.append(c)
    return {"cap": cap, "working": [w["sid"] for w in working],
            "working_status": {w["sid"]: w["status"] for w in working},
            "count_basis": "open" if open_sessions is not None else "touched in window",
            "commit_gb": round(commit_gb, 1) if commit_gb is not None else None,
            "limit_gb": limit_gb, "memory_hold": memory_hold, "free": free,
            "open_now": picks, "roadmap": roadmap}


def render_dispatch(d: dict) -> str:
    mem = ("unknown" if d["commit_gb"] is None
           else f"{d['commit_gb']} GB of {d['limit_gb']} GB limit")
    who = ", ".join(f"#{w} {d['working_status'].get(w, '')}".rstrip() for w in d["working"]) or "none"
    basis = ("open" if d["count_basis"] == "open"
             else "touched in the window — no session registry, so closed windows count too")
    L = [f"Working Claude sessions ({basis}): {len(d['working'])} of {d['cap']} ({who}). "
         f"Commit charge: {mem}."]
    if d["memory_hold"]:
        L.append("HOLD: commit charge is at or above the limit — open no new session.")
    L.append(f"Free slots: {d['free']}.")
    L += ["", "Open now:" if d["open_now"] else "Open now: nothing."]
    for c in d["open_now"]:
        what = f"{c['plan']} · {c['id']}: {_cell(c['task'], 60)}" if c["plan"] else c["task"]
        L.append(f"  {c['command']}   ({c['project']}, due {c['deadline'] or '—'}) — {what}")
    for e in d["roadmap"]:
        due = f"due {e['deadline']}" if e["deadline"] else "no deadline"
        L += ["", f"## {e['project']} ({due})"]
        for n, wave in enumerate(e["waves"], 1):
            L.append(f"  wave {n}:")
            for st in wave:
                if st["status"] == "active":
                    state = (f" [running {st['holder']}]" if st["holder_live"]
                             else f" [claimed {st['holder'] or 'unstamped'}, no live session]")
                else:
                    state = {"queued": "", "blocked": " [blocked]"}.get(st["status"], f" [{st['status']}]")
                gate = " [Kevin]" if st["kevin"] else ""
                L.append(f"    {st['command'] or '(plan has no track)'}{state}{gate}: {_cell(st['task'], 80)}")
        for st in e["stuck"]:
            L.append(f"  stuck: {st['plan']} · {st['id']} — {st['why']}")
        for t in e["tracks_without_plan"]:
            L.append(f"  track without a plan: /eos-session-resume {t}")
        for t in e["unknown_tracks"]:
            L.append(f"  tracks: names {t!r}, which has no brief in _next/")
        for x in e["missing_plans"]:
            L.append(f"  plans: names {x!r}, which is neither open nor in _plans/done/")
        if e["note"]:
            L.append(f"  {e['note']}")
    return "\n".join(L) + "\n"


# ── check: is one session well managed? ──────────────────────────────────────
#
# Four tests (plan session-intake S1), each read from what already exists:
#   bound       a plan row carries this sid, the session ran a resume naming a
#               track or edited its brief (`_names`), or a brief names `#sid8`
#   remembered  a brief of a bound track is newer than the session's last work
#               (its brief, plan rows and dated devlog are handoff, not work)
#   landed      every file it edited is committed, or is named in that brief
#   ended       the session is closed and holds no `active` claim
# A running session is ✅ when bound, ⚠️ when not: the other tests are not due
# yet. An ended one is ✅ only when every test passes, ❌ otherwise; with its
# transcript gone nothing can be verified, so it is ❌ too.

OK, WARN, BAD = "✅", "⚠️", "❌"
RECENT_HOURS = 48       # `check` with no --session, and match's crashed-session source
RESUME_HOURS = 24       # past this, a crashed session gets a rebuilt brief, not a resume
_SID = re.compile(r"[0-9a-f]{8}")


def _when(ts: str) -> float | None:
    try:
        return datetime.datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except (ValueError, AttributeError):
        return None


def find_transcript(sid8: str, home: Path) -> tuple[str, Path] | None:
    """`(source, path)` of the transcript whose tag is `sid8`, or None. A long
    Codex thread continues in `…-<thread>_<segment>.jsonl`; the newest segment
    is the one still being written, so it is the one that says when it ran."""
    for p in sorted((home / ".claude" / "projects").glob(f"*/{sid8}*.jsonl")):
        return "claude", p
    segs = [p for p in (home / ".codex" / "sessions").glob("*/*/*/*.jsonl") if tag_for_id(p.name) == f"#{sid8}"]
    if segs:
        return "codex", max(segs, key=lambda p: p.stat().st_mtime)
    return None


# Briefs written from the shell (plan session-intake S12). Wrapup often writes
# `_next/<track>.md` with `cat > … <<'EOF'` or a python `write_text`, which no
# Edit/Write call shows. A path counts only as the TARGET of a write that runs:
# - shell: a redirect, `tee`, `sed -i`, or the destination of `cp` / `mv`, in
#   unquoted, uncommented shell text (not a heredoc body, a string, a comment
#   or `$(( … ))`); a `git … mv` is a rename, not a write;
# - python: `open(<path>, "w"|"a"|"x")` or `Path(<path>).write_text(…)`, where
#   <path> is a string literal or a variable assigned one, at a code position
#   (not in a string or comment) of a program python reads as code: a heredoc
#   python reads from stdin (`python - <<'PY'`, `python <<'PY'`,
#   `cat <<'PY' | python -`) or a `python -c` argument. A script given a
#   heredoc as stdin data (`python x.py <<'EOF'`) does not run it.
# A command that merely mentions a brief — a `cat` of it, a devlog line or
# commit message quoting it, a test file holding it — is not a write. Missed on
# purpose: a computed path (`Path(log) / "_next" / …`, an f-string), python
# behind `env` / `sudo` / `uv run`, a `.py` written with `cat >` and run later.
# `check` then keeps only paths that are a track brief of its log.
_MD_LIT = r"[^\"'\n]*\.md"
_SH_WORD = r"(?:\"([^\"]*)\"|'([^']*)'|([^\s;&|<>()]+))"
_HEREDOC_OP = re.compile(r"<<(-?)[ \t]*(?:([\"'])([\w-]+)\2|\\?([\w-]+))")
_SH_ASSIGN = re.compile(rf"(?<![\w$-])(\w+)={_SH_WORD}")
_SH_CD = re.compile(rf"(?<![\w-])cd\s+{_SH_WORD}")
_SH_REDIRECT = re.compile(rf"(?<![<>])(?:&>>?|>>?\|?)[ \t]*(?!&){_SH_WORD}")
_SH_TEE = re.compile(rf"(?<![\w-])tee\s+(?:(?:-a|--append)\s+)?{_SH_WORD}")
_SH_ARGS_OF = re.compile(r"(?<![\w-])(sed|cp|mv)(?=[ \t])")
_SH_GIT_CMD = re.compile(r"[ \t]*(?:\w+=\S*[ \t]+)*git\b")
_SED_IN_PLACE = re.compile(r"-[A-Za-z]*i|--in-place")
_SH_NEXT_WORD = re.compile(rf"[ \t]+{_SH_WORD}")
_PY_RUN = r"(?:\S*/)?(?:python(?:3(?:\.\d+)?)?|py)(?:\.exe)?(?![\w.-])"
_PY_FLAGS = r"(?:[ \t]+(?:-[XW][ \t]*[^\s-]\S*|-[A-Za-z0-9]+))*?"   # interpreter options, never a script
_PY_FEEDS = re.compile(rf"[ \t]*(?:\w+=\S*[ \t]+)*{_PY_RUN}{_PY_FLAGS}(?:[ \t]+-)?[ \t]*")   # python reads stdin
_PY_PIPED = re.compile(rf"\|[ \t]*{_PY_RUN}{_PY_FLAGS}(?:[ \t]+-)?[ \t]*(?=[;&|#]|$)")      # `<<'PY' | python -`
_PY_DASH_C = re.compile(rf"(?<![\w.-]){_PY_RUN}{_PY_FLAGS}[ \t]+-c[ \t]+"
                        r"(?:\"((?:[^\"\\]|\\.)*)\"|'([^']*)')")
_PY_ASSIGN = re.compile(rf"\b(\w+)\s*=\s*(?:(?:pathlib\.)?Path\(\s*)?r?([\"'])({_MD_LIT})\2")
_PY_WRITE_MODE = r"""(?:\s*,\s*r?["'][wax]|[^()]*?\bmode\s*=\s*r?["'][wax])"""
_PY_OPEN_LIT = re.compile(rf"\bopen\(\s*r?([\"'])({_MD_LIT})\1{_PY_WRITE_MODE}")
_PY_PATH_LIT = re.compile(rf"\bPath\(\s*r?([\"'])({_MD_LIT})\1\s*\)\s*\.(?:write_text|write_bytes)\(")
_PY_VAR_WRITE = re.compile(rf"(?:\b(\w+)\.(?:write_text|write_bytes)\(|\bopen\(\s*(\w+){_PY_WRITE_MODE}"
                           rf"|\b(\w+)\.open\({_PY_WRITE_MODE.replace(r'\s*,', '', 1)})")
_IS_BRIEF_PATH = re.compile(r"_next/[\w-]+\.md$")


def _scan_shell(cmd: str) -> tuple[bytearray, list[tuple[int, int, int, int, int, int]], dict[int, int]]:
    """One quote-aware pass over a Bash command.

    `code`: 1 at each position that is shell code (not quoted, not a `#`
    comment, not a heredoc body). `docs`: (start of the command a heredoc
    feeds, `<<`, end of its operator, end of the opener line, body start, body
    end) for each heredoc; a `<<` in a string, a comment or `(( … ))` is none,
    nor is `<<<`. `parens`: each subshell's `(` → its `)`."""
    n = len(cmd)
    code, docs, parens = bytearray(n), [], {}
    pending: list[tuple[int, int, int, str, str]] = []
    opens: list[int] = []
    i, q, seg, arith_end = 0, "", 0, -1
    while i < n:
        c = cmd[i]
        if q:   # `"…"` and `$'…'` take backslash escapes, `'…'` none
            if c == "\\" and q != "'":
                i += 1
            elif c == q[-1]:
                q = ""
            i += 1
            continue
        if c in "\"'":
            q = "$'" if c == "'" and i and cmd[i - 1] == "$" else c
        elif c == "\\":
            i += 1
        elif c == "#" and (i == 0 or cmd[i - 1] in " \t\n;&|("):
            nl = cmd.find("\n", i)
            i = n if nl < 0 else nl
            continue
        elif c == "<" and i > arith_end and not (i and (cmd[i - 1] in "<)" or cmd[i - 1].isdigit())) and (
                m := _HEREDOC_OP.match(cmd, i)):
            code[i] = 1
            pending.append((seg, i, m.end(), m.group(1), m.group(3) or m.group(4)))
            i = m.end()
            continue
        elif c == "\n" and pending:
            code[i] = 1
            pos = i + 1
            for start, marker, op_end, dash, label in pending:   # bodies follow the line, in order
                # `<<-` strips leading tabs only; a CRLF line still ends at its `\r`.
                end = re.compile(rf"^{chr(9) + '*' if dash else ''}{re.escape(label)}[ \t]*\r?$", re.M).search(cmd, pos)
                docs.append((start, marker, op_end, i, pos, end.start() if end else n))
                pos = min(n, end.end() + 1) if end else n
            pending = []
            i = seg = pos
            continue
        else:
            code[i] = 1
            if c in ";&|\n":
                seg = i + 1
            elif c == "(":
                opens.append(i)
                seg = i + 1
                if cmd.startswith("((", i) and i > arith_end:   # `(( … ))` / `$(( … ))`: arithmetic
                    depth, j = 0, i
                    while j < n:
                        depth += (cmd[j] == "(") - (cmd[j] == ")")
                        if depth == 0:
                            break
                        j += 1
                    arith_end = j
            elif c == ")" and opens:
                parens[opens.pop()] = i
        i += 1
    return code, docs, parens


def _python_code(src: str) -> bytearray:
    """1 at each position of python source that is code: not in a string
    literal, not in a comment."""
    n = len(src)
    code, i = bytearray(n), 0
    while i < n:
        c = src[i]
        if c == "#":
            nl = src.find("\n", i)
            i = n if nl < 0 else nl
            continue
        if c in "\"'":
            quote = src[i:i + 3] if src[i:i + 3] in ('"""', "'''") else c
            j = i + len(quote)
            while j < n and not src.startswith(quote, j) and not (len(quote) == 1 and src[j] == "\n"):
                j += 2 if src[j] == "\\" else 1
            i = j + len(quote)
            continue
        code[i] = 1
        i += 1
    return code


def _local_path(p: str) -> str:
    """A Git Bash `/d/x` path as `D:/x` on Windows; backslashes as `/`."""
    p = p.replace("\\", "/")
    if os.name == "nt" and re.match(r"/[a-zA-Z](/|$)", p):
        p = f"{p[1].upper()}:{p[2:] or '/'}"
    return p


def _word(m: re.Match, first: int = 1) -> str:
    """The one `_SH_WORD` alternative (quoted or bare) that matched."""
    return next(g for g in m.groups()[first - 1:] if g is not None)


def _python_writes(code: str, at: int) -> list[tuple[str, int]]:
    """`(path literal, at)` for each `.md` file this python code writes. A
    call or an assignment counts only where it is code: the same text inside
    a string (a patch being written) or a comment is not run."""
    live = _python_code(code)
    out = [(m.group(2), at) for rx in (_PY_OPEN_LIT, _PY_PATH_LIT) for m in rx.finditer(code) if live[m.start()]]
    assigns = [(m.start(), m.group(1), m.group(3)) for m in _PY_ASSIGN.finditer(code) if live[m.start()]]
    for m in _PY_VAR_WRITE.finditer(code):
        if not live[m.start()]:
            continue
        # The assignment in force at the write: `p` is often reused for the next file.
        last = [raw for pos, name, raw in assigns if name == _word(m) and pos < m.start()]
        if last:
            out.append((last[-1], at))
    return out


def _bash_brief_writes(cmd: str, cwd: str) -> list[str]:
    """Absolute paths of `_next/<name>.md` files a Bash command writes. A path
    that is not under the log is still returned: `check` filters by its log."""
    if "_next" not in cmd:
        return []   # nearly every command: skip the regex work
    code, docs, parens = _scan_shell(cmd)
    assigns = [(m.start(), m.group(1), _word(m, 2)) for m in _SH_ASSIGN.finditer(cmd) if code[m.start()]]

    def expand(s: str, at: int) -> str:
        def var(v: re.Match) -> str:   # the assignment in force at `at`, not the last one
            vals = [val for pos, name, val in assigns if name == v.group(1) and pos < at]
            return vals[-1] if vals else v.group(0)
        return re.sub(r"\$\{?(\w+)\}?", var, s)

    def scope_end(pos: int) -> int:
        """A `cd` inside `( … )` ends with that subshell."""
        inner = [o for o in parens if o < pos < parens[o]]
        return parens[max(inner)] if inner else len(cmd)

    cds = [(m.start(), scope_end(m.start()), _word(m)) for m in _SH_CD.finditer(cmd) if code[m.start()]]

    def base_at(at: int) -> str | None:
        base: str | None = cwd or None
        for pos, until, raw in cds:
            if pos >= at:
                break
            if at > until:
                continue
            d = _local_path(expand(raw, pos))
            if d == "-" or "$" in d or d.startswith("~"):
                base = None   # a directory this command does not name
            elif os.path.isabs(d):
                base = d
            elif base:
                base = os.path.join(base, d)
        return base

    def resolve(raw: str, at: int) -> str | None:
        p = _local_path(expand(raw, at))
        if "$" in p or p.startswith("~"):
            return None   # a variable this command does not set
        if not os.path.isabs(p):
            base = base_at(at)
            if not base:
                return None
            p = os.path.join(_local_path(base), p)
        p = os.path.normpath(p).replace("\\", "/")
        return p if _IS_BRIEF_PATH.search(p) else None

    targets: list[tuple[str, int]] = []
    for rx in (_SH_REDIRECT, _SH_TEE):
        targets += [(_word(m), m.start()) for m in rx.finditer(cmd) if code[m.start()]]
    def command_start(pos: int) -> int:
        """Where the simple command holding `pos` begins."""
        k = pos - 1
        while k >= 0 and not (code[k] and cmd[k] in ";&|(\n"):
            k -= 1
        return k + 1

    for m in _SH_ARGS_OF.finditer(cmd):
        if not code[m.start()] or _SH_GIT_CMD.match(cmd, command_start(m.start())):
            continue   # quoted, or `git … mv`: a rename
        words, pos = [], m.end()   # word by word: a `;` inside a quoted sed script is not the end
        while (w := _SH_NEXT_WORD.match(cmd, pos)):
            words.append(_word(w))
            pos = w.end()
        if words and words[-1].isdigit() and cmd[pos:pos + 1] in "<>":
            words.pop()   # the `2` of `2>/dev/null`, not an argument
        if m.group(1) == "sed":   # only `sed -i` writes, and then every file it names
            words = words if any(_SED_IN_PLACE.match(w) for w in words) else []
        else:                     # `cp` / `mv`: only the destination is written
            words = [w for w in words if not w.startswith("-")][-1:] if len(words) > 1 else []
        targets += [(w, m.start()) for w in words]
    for start, marker, op_end, line_end, body, end in docs:
        # A body python reads as code: the `<<` feeds python itself, or the heredoc is piped into it.
        piped = _PY_PIPED.search(cmd, op_end, line_end)
        if _PY_FEEDS.fullmatch(cmd, start, marker) or (piped and code[piped.start()]):
            targets += _python_writes(cmd[body:end], marker)
    for m in _PY_DASH_C.finditer(cmd):
        if code[m.start()]:   # inside `"…"` the shell turns `\"` into `"` before python sees it
            src = m.group(1).replace('\\"', '"') if m.group(1) is not None else m.group(2)
            targets += _python_writes(src, m.start())
    out = []
    for raw, at in targets:
        p = resolve(raw, at)
        if p and p not in out:
            out.append(p)
    return out


def read_transcript(source: str, path: Path) -> dict:
    """The whole transcript, read once: title, first prompt, actions, every
    file edit with its time, the `_next/<name>.md` files Bash commands wrote
    (`shell_briefs`, kept apart: `check` keeps those under its log), and the
    time of the last turn.

    `edits` is None for Codex, whose edits are `apply_patch` calls this does not
    parse — unknown, never "no edits"."""
    objs: list[dict] = []
    edits: list[tuple[float, str]] | None = [] if source == "claude" else None
    shell_briefs: list[tuple[float, str]] = []
    title, last, machine, cwd = "", None, False, ""
    with path.open("rb") as fh:
        for raw in fh:
            # Only what _actions and the edit list read. Tool results, attachments
            # and api blobs are ~80 % of a transcript's bytes (measured on a 24 MB
            # one) and none of it is intent; parsing them made `match` take 8 s.
            if b'"tool_result"' in raw:
                continue
            # `"user"` / `"assistant"` with no key: Claude Code writes compact JSON,
            # a hand-made fixture writes `"type": "user"`, and both must read.
            if not (b'"user"' in raw or (b'"assistant"' in raw and b'"tool_use"' in raw)
                    or b"-title" in raw or b'"event_msg"' in raw or b'"session_meta"' in raw):
                continue
            try:
                o = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(o, dict):
                continue
            t = o.get("type")
            if t in ("custom-title", "ai-title"):
                title = o.get("customTitle") or o.get("aiTitle") or title
                continue
            if t == "session_meta":
                # `codex exec` is a machine run (the think chain, a script), not a session.
                machine = (o.get("payload") or {}).get("source") == "exec"
                continue
            when = _when(str(o.get("timestamp") or ""))
            if t in ("user", "assistant", "event_msg", "response_item") and when:
                last = when if last is None else max(last, when)
            cwd = cwd or str(o.get("cwd") or "")   # `claude --resume` finds a session by its project dir
            objs.append(o)
            if edits is not None and t == "assistant":
                for b in (o.get("message") or {}).get("content") or []:
                    if not (isinstance(b, dict) and b.get("type") == "tool_use"):
                        continue
                    inp = b.get("input") or {}
                    if b.get("name") in ("Edit", "Write", "NotebookEdit"):
                        fp = str(inp.get("file_path", "")).replace("\\", "/")
                        if fp:
                            edits.append((when or 0.0, fp))
                    elif b.get("name") == "Bash":
                        # This line's own cwd: the shell's directory can move between calls.
                        here = str(o.get("cwd") or "") or cwd
                        shell_briefs += [(when or 0.0, fp)
                                         for fp in _bash_brief_writes(str(inp.get("command", "")), here)]
    if source == "codex":
        ct = _codex_title(path)
        title, reviewer = ct or "", ct is None  # None: a sub-thread, one per auto-review
    else:
        reviewer = _first_prompt(path).startswith(REVIEWER_PROMPT)
    # The first prompt itself is not kept: only whether it is a review prompt is
    # needed, and a whole pasted diff has no business in a cache file.
    return {"title": title, "acts": _actions(objs), "edits": edits, "shell_briefs": shell_briefs, "cwd": cwd,
            "last": last, "reviewer": machine or reviewer}


# A transcript summary is pure in the file's bytes, so it is kept by size + mtime:
# an ended session never changes, and 48 h of transcripts was 1.8 GB (measured
# 2026-11-09), 1.6 s just to read. Machine telemetry, so `data/` (gitignored).
TRANSCRIPT_CACHE = REPO / "data" / "session-board" / "transcripts.json"
CACHE_VERSION = 4   # bump when read_transcript / the acts cut changes what a summary holds
_RESUME_SNIPPET = re.compile(r"session-resume\s+[\w-]+")
_BRIEF_EDIT = re.compile(r"_next/[\w-]+\.md$")


def load_transcript_cache(path: Path | None = None) -> dict:
    try:
        d = json.loads((path or TRANSCRIPT_CACHE).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_transcript_cache(cache: dict, path: Path | None = None) -> None:
    path = path or TRANSCRIPT_CACHE
    keep = {k: v for k, v in cache.items() if Path(k).exists()}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(path, json.dumps(keep))
    except OSError:
        pass  # a cache that cannot be written only costs the next run its speed


def transcript_summary(source: str, path: Path, cache: dict | None) -> dict:
    """`read_transcript`, with `acts` cut to what `_names` reads (a resume
    command, an edited `_next/` brief), from `cache` when the file is unchanged.

    A Claude session's subagents write their own transcripts under
    `<sid>/subagents/`, and a parent that only delegates its edits did file
    work all the same: their edits are added, and their files are in the stamp."""
    subs = sorted((path.parent / path.stem / "subagents").glob("*.jsonl")) if source == "claude" else []
    stats = [path.stat()] + [s.stat() for s in subs]
    stamp = [CACHE_VERSION] + [[s.st_size, s.st_mtime_ns] for s in stats]
    hit = (cache or {}).get(str(path))
    if isinstance(hit, dict) and hit.get("stamp") == stamp:
        return hit["data"]
    d = read_transcript(source, path)
    for s in subs:
        sd = read_transcript("claude", s)
        d["edits"] += sd["edits"]
        d["shell_briefs"] += sd["shell_briefs"]
    acts = []
    for a in d["acts"]:
        acts += _BRIEF_EDIT.findall(a) + _RESUME_SNIPPET.findall(a)
    d["acts"] = acts
    if cache is not None:
        cache[str(path)] = {"stamp": stamp, "data": d}
    return d


def _git_dirty(top: Path, cache: dict) -> tuple[set[str], tuple[str, ...]] | None:
    """`(dirty files, dirty directories)` of one work tree, repo-relative POSIX;
    None when git cannot answer. An untracked directory comes back as `dir/`."""
    if top in cache:
        return cache[top]
    try:
        # --no-optional-locks: plain `status` may write .git/index.lock to refresh
        # the index, and a parallel session's commit in that window fails.
        out = subprocess.run(["git", "--no-optional-locks", "-C", str(top), "status", "--porcelain=v1",
                              "-z", "--untracked-files=normal"],
                             capture_output=True, timeout=60, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        cache[top] = None
        return None
    cache[top] = parse_porcelain(out)
    return cache[top]


def parse_porcelain(out: bytes) -> tuple[set[str], tuple[str, ...]]:
    """`git status --porcelain=v1 -z` → `(dirty files, untracked dirs)`.

    A rename or copy in EITHER column (`RM new\\0old`, ` R new\\0old`) carries
    its source path as the next field. Both paths are dirty: the edited file
    under its old name has not landed until the rename is committed."""
    files, dirs = set(), []
    parts = out.decode("utf-8", "replace").split("\0")
    i = 0
    while i < len(parts):
        e = parts[i]
        i += 1
        if len(e) < 4:
            continue
        p = e[3:]
        if e[0] in "RC" or e[1] in "RC":
            if i < len(parts) and parts[i]:
                files.add(parts[i])
            i += 1
        (dirs.append(p) if p.endswith("/") else files.add(p))
    return files, tuple(dirs)


def _git_ignored(top: Path, rel: str, cache: dict) -> bool:
    key = ("ignored", top, rel)
    if key not in cache:
        try:
            r = subprocess.run(["git", "--no-optional-locks", "-C", str(top), "check-ignore", "-q", "--", rel],
                               capture_output=True, timeout=30)
            cache[key] = r.returncode == 0
        except (OSError, subprocess.SubprocessError):
            cache[key] = False
    return cache[key]


def _git_top(d: Path, cache: dict) -> Path | None:
    key = ("top", d)
    if key not in cache:
        try:
            out = subprocess.run(["git", "-C", str(d), "rev-parse", "--show-toplevel"],
                                 capture_output=True, timeout=30, check=True).stdout
            cache[key] = Path(out.decode("utf-8", "replace").strip())
        except (OSError, subprocess.SubprocessError):
            cache[key] = None
    return cache[key]


def _named_in(text: str, path: str) -> bool:
    """Whether a brief names this file. A mention with a directory counts when
    it is a tail of `path` (`learner-driver/INTENT.md` names
    `…/apps/personal/learner-driver/INTENT.md`, `apps/y/app.py` does not name
    `apps/x/app.py`). A bare name counts only when the brief writes no path
    ending in that name: learner-driver's brief writes a bare `INTENT.md`,
    while a brief listing `apps/y/app.py` is talking about another app.py."""
    name = path.rsplit("/", 1)[-1]
    found = re.finditer(rf"([\w.-]+/)*(?<![\w.-]){re.escape(name)}(?![\w-])", text)
    with_dir = [m.group(0) for m in found if "/" in m.group(0)]
    if any(path == p or path.endswith("/" + p) for p in with_dir):
        return True
    bare = re.search(rf"(?<![\w./-]){re.escape(name)}(?![\w-])", text)
    return bool(bare) and not with_dir


def _classify_file(fp: str, home: Path, vault: Path | None, cache: dict) -> tuple[str, str]:
    """`(kind, relative path)` — kind is `scratch` (temp with no git: never
    work), `vault` (the vault is the record itself), `outside` (work no git
    can vouch for: `~/.claude` skills and plans, a gitignored file, a dir with
    no repo), `clean` or `dirty`. Git is asked before the temp test: a work
    tree under a temp dir (a worktree, a test repo) is still work.

    `clean` means the work tree matches HEAD, not that this session committed
    it: work stashed away by another routine also reads clean."""
    low = fp.lower()
    temp = "/appdata/local/temp/" in low or low.startswith(("/tmp/", "/var/folders/", "/private/var/folders/"))
    if temp and "/scratchpad/" in low:
        return "scratch", fp  # a session's own scratchpad: skip the git probe
    p = Path(fp)
    try:
        # A user-global skill edit has to be mirrored into the repo by hand,
        # so it is work; nothing here can say whether it landed.
        p.resolve().relative_to((home / ".claude").resolve())
        return "outside", fp
    except ValueError:
        pass
    if vault is not None:
        try:
            return "vault", p.resolve().relative_to(vault.resolve()).as_posix()
        except ValueError:
            pass
    d = p.parent
    while not d.is_dir() and d != d.parent:
        d = d.parent
    top = _git_top(d, cache)
    if top is None:
        return ("scratch" if temp else "outside"), fp
    try:
        rel = p.resolve().relative_to(top.resolve()).as_posix()
    except ValueError:
        return ("scratch" if temp else "outside"), fp
    st = _git_dirty(top, cache)
    if st is None:
        return ("scratch" if temp else "outside"), fp
    files, dirs = st
    if rel in files or rel.startswith(dirs):
        return "dirty", rel
    if _git_ignored(top, rel, cache):
        return "outside", fp   # emptyos.toml, data/…: git does not track it, so cannot say
    return "clean", rel


WORK_KINDS = ("vault", "clean", "dirty")


_DEVLOG = re.compile(r"\d{4}-\d{2}-\d{2}\.md")


def _log_rel(fp: str, log: Path) -> Path | None:
    """`fp` relative to the log, or None when it is not under it."""
    try:
        return Path(fp).resolve().relative_to(log.resolve())
    except (ValueError, OSError):
        return None


def _in_log_bookkeeping(fp: str, log: Path) -> bool:
    """A file under the log's own `_next/`, `_plans/` (any `_`-prefixed dir, or
    `_`-prefixed file at its root), or the dated devlog `YYYY-MM-DD.md` at its
    root. Wrapup writes the devlog before the brief, but a session often touches
    it again afterwards (an amendment), and that is not work the brief misses.
    A dated report beside it (`YYYY-MM-DD-<topic>.md`) is work."""
    rel = _log_rel(fp, log)
    if not rel or not rel.parts:
        return False
    return rel.parts[0].startswith("_") or (len(rel.parts) == 1 and bool(_DEVLOG.fullmatch(rel.name)))


def _is_track_brief(fp: str, log: Path) -> bool:
    """`_next/<track>.md` by name, as `check` names briefs: not the index
    (`_index.md`, `_board.md`), not a sync-conflict copy, not deeper. The file
    need not exist any more (a brief merged away later was still written)."""
    rel = _log_rel(fp, log)
    return bool(rel and len(rel.parts) == 2 and rel.parts[0] == "_next" and rel.suffix == ".md"
                and not rel.name.startswith("_") and not _is_conflict(rel))


def _all_plan_rows(plans_dir: Path) -> list[tuple[str, str, dict]]:
    """`(plan, track, row)` for every row of every plan, open and closed."""
    out = []
    for f in sorted(plans_dir.glob("*.md")) + sorted((plans_dir / "done").glob("*.md")):
        if f.name.startswith("_") or _is_conflict(f):
            continue
        fm, body = parse_frontmatter(f.read_text(encoding="utf-8", errors="replace"))
        for r in parse_task_table(body, 0)[0]:
            out.append((fm.get("plan") or f.stem, fm.get("track", ""), r))
    return out


def check(sid8: str, log: Path, *, home: Path | None = None, vault: Path | None = None,
          open_sessions: dict | None = None, now: float | None = None,
          live_minutes: int = 120, transcripts: dict | None = None,
          _cache: dict | None = None) -> dict:
    """The four tests and a state for one session. `open_sessions` is
    `open_claude_sessions()`; None means no registry, and then a transcript
    touched inside `live_minutes` counts as running. `transcripts` is a
    `load_transcript_cache()` dict, updated in place; None reads every time."""
    home = home or Path.home()
    vault = vault if vault is not None else vault_of(log)
    now = now or time.time()
    cache = _cache if _cache is not None else {}
    sid8 = sid8.lstrip("#").lower()
    if not _SID.fullmatch(sid8):
        raise ValueError(f"not a session tag: {sid8!r} (want 8 hex characters)")
    found = find_transcript(sid8, home)
    tr = transcript_summary(*found, transcripts) if found else None
    if ("briefs", log) not in cache:  # read once per run, not once per session
        nd = log / "_next"
        bf = {f.stem: f for f in nd.glob("*.md") if not f.name.startswith("_") and not _is_conflict(f)}
        cache[("briefs", log)] = (bf, {s: f.read_text(encoding="utf-8", errors="replace") for s, f in bf.items()})
        cache[("rows", log)] = _all_plan_rows(log / "_plans")
    briefs, texts = cache[("briefs", log)]

    # bound
    rows = [(p, t, r) for p, t, r in cache[("rows", log)] if parse_claim(r["session"])[1] == sid8]
    claims = [f"{p} · {r['id']} ({r['status']})" for p, _, r in rows]
    held = [f"{p} · {r['id']}" for p, _, r in rows if r["status"] == "active"]
    # Briefs a Bash command wrote: they bind and remember like an Edit of the
    # brief, and only when they are a track brief of this log.
    shell = [(w, fp) for w, fp in (tr.get("shell_briefs") or [] if tr else []) if _is_track_brief(fp, log)]
    named = sorted(s for s in briefs if tr and (any(_names(a, s) for a in tr["acts"])
                                                 or any(_names(fp, s) for _, fp in shell)))
    naming = sorted(s for s, txt in texts.items() if re.search(rf"#{sid8}(?![0-9a-f])", txt))
    tracks = sorted(set(named) | set(naming) | {t for _, t, _ in rows if t and t in briefs})
    bound = bool(claims or named or naming)

    # ended — the registry lists Claude sessions only, so a Codex session (and
    # any session when there is no registry) is running while its transcript
    # is fresh, the same window `live_sessions` uses.
    if found and (open_sessions is None or found[0] == "codex"):
        running = (now - found[1].stat().st_mtime) < live_minutes * 60
    else:
        running = sid8 in (open_sessions or {})

    # landed + remembered
    work, unlanded, outside = [], [], []
    brief_text = "\n".join(texts[s] for s in tracks)
    if tr and tr["edits"] is not None:
        kinds: dict[str, tuple[str, str]] = {}
        for _, fp in tr["edits"]:
            if fp not in kinds:
                # Its own brief / plan rows / dated devlog are the handoff, not work.
                kinds[fp] = ("handoff", fp) if _in_log_bookkeeping(fp, log) else _classify_file(
                    fp, home, vault, cache)
        for fp, (kind, rel) in kinds.items():
            if kind == "outside":
                outside.append(fp)
            elif kind in WORK_KINDS:
                work.append(rel)
                if kind == "dirty" and not _named_in(brief_text, fp):
                    unlanded.append(rel)
        work_times = [w for w, fp in tr["edits"] if kinds[fp][0] in WORK_KINDS + ("outside",)]
        last_work = max(work_times) if work_times else None
        # Only `_next/<track>.md` itself: refreshing `_next/_index.md` is not a brief.
        brief_fps = {fp for fp, (k, _) in kinds.items() if k == "handoff" and _is_track_brief(fp, log)}
        own_brief = [w for w, fp in tr["edits"] if fp in brief_fps] + [w for w, _ in shell]
        handed_off = any(k == "handoff" for k, _ in kinds.values()) or bool(shell)
    else:
        last_work = tr["last"] if tr else None
        own_brief = []
        handed_off = False
    landed: bool | None = (not unlanded) if tr and tr["edits"] is not None else None
    did_work = bool(work or outside) or (tr is not None and tr["edits"] is None)
    remembered: bool | None
    if tr is None:
        remembered = None
    elif not did_work and not held:
        remembered = True  # nothing done that needs remembering
    elif last_work is None:
        remembered = None
    else:
        # The session wrote a track brief after its last work (any track: that
        # edit also binds it to the track, via `_names`), or a brief names
        # it (`#sid8`, the intake's stub, a recovery) and is newer. Any later
        # touch of a shared brief is not enough: career's is rewritten daily.
        remembered = (bool(own_brief) and max(own_brief) >= last_work) or any(
            briefs[s].stat().st_mtime >= last_work for s in naming)

    # state
    offer = ""
    if running:
        state = OK if bound else WARN
        reason = "running, bound" if bound else "running, not bound to any task or track"
    elif tr is None:
        state, reason = BAD, "no transcript found (gone, or never existed): nothing to verify"
        offer = (f"check that the brief of {', '.join(naming)} covers its work" if naming
                 else "rebuild a brief from the files it changed")
    elif not did_work and not held:
        # Edit/Write calls (its subagents' included) and track briefs written from
        # Bash: any other Bash edit is not seen.
        state, reason = OK, ("ended, the only writes seen were handoff (brief, plan rows, devlog)" if handed_off
                             else "ended, no Edit/Write work to hand off")
    elif bound and remembered and landed is not False and not held:
        state, reason = OK, ("ended, remembered and landed" if landed
                             else "ended, remembered (its edits are not read, Codex)")
    elif landed is None and not held:
        # Codex: its edits are not parsed, so a question-only session and one
        # that left work behind look the same. Say so rather than guess ❌.
        state, reason = WARN, "ended; its edits are not read (Codex), so whether work was left is unknown"
        offer = "look at the session by hand"
    else:
        state = BAD
        why = [w for w, bad in (("not bound", not bound), ("no brief after its last work", remembered is False),
                                ("uncommitted work no brief names", landed is False),
                                ("still holds " + ", ".join(held), bool(held))) if bad]
        reason = "ended: " + "; ".join(why or ["unverified"])
        fresh = tr["last"] is not None and now - tr["last"] < RESUME_HOURS * 3600
        if unlanded and fresh:
            offer = (f'cd "{tr["cwd"]}" && ' if tr.get("cwd") else "") + f"claude --resume {found[1].stem}"
        elif held and not unlanded:
            offer = "release or close " + ", ".join(held)
        else:
            offer = "rebuild the brief" + (f" of {tracks[0]}" if tracks else "") + " from its transcript tail and changed files"
    return {
        "sid": sid8, "state": state, "reason": reason, "offer": offer,
        "title": tr["title"] if tr else "", "transcript": str(found[1]) if found else "",
        "source": found[0] if found else "", "reviewer": bool(tr and tr["reviewer"]),
        "last_activity": (datetime.datetime.fromtimestamp(tr["last"]).isoformat(timespec="minutes")
                          if tr and tr["last"] else ""),
        "tests": {
            "bound": {"ok": bound, "claims": claims, "named": named, "briefs_naming": naming},
            "remembered": {"ok": remembered, "briefs": tracks},
            "landed": {"ok": landed, "work_files": work, "unlanded": unlanded, "outside_git": outside},
            "ended": {"ok": not running and not held, "running": running, "holds": held},
        },
    }


def recent_sessions(home: Path, hours: int, now: float | None = None) -> list[str]:
    """sid8 of every Claude/Codex transcript touched in the last `hours`."""
    cutoff = (now or time.time()) - hours * 3600
    out = []
    cands = [("claude", p) for p in (home / ".claude" / "projects").glob("*/*.jsonl")]
    cands += [("codex", p) for p in (home / ".codex" / "sessions").glob("*/*/*/*.jsonl")]
    for source, p in cands:
        try:
            if p.stat().st_mtime < cutoff:
                continue
        except OSError:
            continue
        sid = _sid8({"source": source, "session_id": p.stem})
        if _SID.fullmatch(sid):
            out.append(sid)
    return sorted(set(out))


def check_recent(log: Path, *, home: Path | None = None, hours: int = RECENT_HOURS,
                 open_sessions: dict | None = None, now: float | None = None,
                 transcripts: dict | None = None, ended_only: bool = False,
                 live_minutes: int = 120) -> list[dict]:
    """`check` for every non-reviewer session touched in the last `hours`.
    `ended_only` skips the Claude sessions the registry says are open (they
    cannot have crashed) without reading them."""
    home = home or Path.home()
    cache: dict = {}
    sids = recent_sessions(home, hours, now)
    if ended_only and open_sessions:
        sids = [s for s in sids if s not in open_sessions]
    out = [check(s, log, home=home, open_sessions=open_sessions, now=now, live_minutes=live_minutes,
                 transcripts=transcripts, _cache=cache) for s in sids]
    return [c for c in out if not c["reviewer"] and not (ended_only and c["tests"]["ended"]["running"])]


def render_check(results: list[dict]) -> str:
    L = []
    for c in results:
        t = c["tests"]
        mark = lambda v: "yes" if v else ("?" if v is None else "no")  # noqa: E731
        L.append(f"{c['state']} #{c['sid']}  {c['title'] or '(untitled)'} — {c['reason']}")
        L.append(f"   bound {mark(t['bound']['ok'])}"
                 + (f" ({', '.join(t['bound']['claims'] + t['bound']['named'] + t['bound']['briefs_naming'])})"
                    if t["bound"]["ok"] else "")
                 + f" · remembered {mark(t['remembered']['ok'])} · landed {mark(t['landed']['ok'])}"
                 + (f" ({len(t['landed']['unlanded'])} uncommitted, unnamed)" if t["landed"]["unlanded"] else "")
                 + f" · ended {mark(t['ended']['ok'])}")
        if c["offer"]:
            L.append(f"   offer: {c['offer']}")
    return "\n".join(L) + "\n"


# ── match: route a sentence to the task it continues ─────────────────────────
#
# Ranks open plan rows, track briefs, projects and crashed sessions against
# free text — token overlap only, no LLM: the script ranks, the session's model
# judges. ASCII words and CJK bigrams, each weighted by how rare it is across
# the candidates (idf), so "visa" outweighs "fix". A word in a candidate's own
# slug / id counts double; naming a slug, project id or plan:row exactly is a
# strong boost. Candidates under one project are one group: a track and its
# own project agreeing is not a tie, two projects is.
#
# The constants below have no outside source: they were tuned by hand on
# 2026-11-09 against ~10 sentences on the live vault (278 candidates) and the
# fixtures in tests/test_unit_session_board.py, which pin behaviour, not the
# numbers. The two absolute ones are fractions of the rarest possible weight,
# log(1 + n), so they mean the same thing at 40 candidates as at 300.

_EN_STOP = frozenset("""
a an and are as at be but by can could do does done for from get go going has have how i if in into
is it its just let lets me my need next of on or our please so some that the then this to up us
want was we what when where which will with would you your continue resume keep again work working
start make makes made new now today thing things stuff bit more also about there here""".split())
_CJK = re.compile(r"[㐀-鿿]+")
_CJK_SPLIT = re.compile("[的了着和与在是我你他她它把给要吗呢吧也都就还再个这那并或及做]")
_CJK_STOP = frozenset({"继续", "接着", "帮我", "一下", "现在", "然后", "开始", "看看", "可以", "我们",
                       "需要", "怎么", "什么", "今天", "一些", "一个", "这样", "那样", "东西"})
NAME_WEIGHT = 2.0       # a word in the candidate's own slug / id
EXACT_BOOST = 1.0       # a slug, project id, plan, plan:row or session tag named outright
RECENCY_BOOST = 0.1     # at most, for a track touched today; gone by DORMANT_DAYS
MIN_MASS = 0.45         # x log(1+n): matched idf below this is a coincidence
SPECIFIC = 0.5          # x log(1+n): a word at least this rare is specific
OOV_WEIGHT = 0.5        # an English word no candidate has, against the rarest weight
MATCH_MIN = 0.5         # below: nothing matches, the work is new
CONFIDENT = 0.8         # at or above, with MARGIN over the next group: bind
MARGIN = 1.5
CONFIDENT_WORDS = 2     # specific words it takes to bind without a name said outright
# A quote echoes the sentence when it holds ECHO_SHARE of the sentence's words
# (wrapped in a command or a note or not) and the sentence is ECHO_WORDS words
# or more, counted by `_sentence_words`: a quoted name typed alone, two words
# (`Engine conformance`, 一车一桩) or one identifier (`codex_day_usage`), is not
# asked about. An echo cannot be told from a quoted name retyped, so it never
# drops a candidate: it only stops it binding unasked (plan S7).
ECHO_WORDS = 3
ECHO_SHARE = 0.8


def _terms(text: str) -> dict[str, tuple[str, int]]:
    """`{token: (unit, offset)}`. An ASCII word is its own unit (offset -1); a
    CJK bigram's unit is the run it came from and its offset in that run, so
    the bigrams of one word can be counted as the characters they cover."""
    low = (text or "").lower()
    out: dict[str, tuple[str, int]] = {}
    for w in re.findall(r"[a-z0-9]+", low):
        if len(w) > 1 and w not in _EN_STOP:
            out.setdefault(w, (w, -1))
    for ri, run in enumerate(_CJK.findall(low)):
        for part in re.finditer(rf"[^{_CJK_SPLIT.pattern[1:-1]}]+", run):
            s = part.group()
            for i in range(len(s) - 1):
                if s[i:i + 2] not in _CJK_STOP:
                    out.setdefault(s[i:i + 2], (f"cjk{ri}", part.start() + i))
    return out


def tokens(text: str) -> set[str]:
    return set(_terms(text))


def _sentence_words(text: str) -> int:
    """Words as typed: one per space-separated chunk of English (an identifier
    like `codex_day_usage` is one word, though it is three tokens), and CJK by
    the characters its bigrams cover, two to a word, as `_words` counts them."""
    n = 0
    for chunk in (text or "").split():
        t = _terms(chunk)
        cjk = {k: v for k, v in t.items() if v[1] >= 0}
        n += (_words(list(cjk), cjk) if cjk else 0) + (len(t) > len(cjk))
    return n


# A note that QUOTES the sentence may not be about it: session-manager's brief
# quoted the visa test sentence and bound it, every word shared. Most quoted
# text is the subject, though (commands, paths, CI job names, 一车一桩), so
# quotes stay in the prose; `match` only refuses to bind on an echo of the
# sentence (see ECHO_SHARE).
_QUOTED = re.compile(r"`([^`\n]+)`|\"([^\"\n]+)\"|“([^”\n]+)”|「([^」\n]+)」|『([^』\n]+)』")


def quoted_spans(text: str) -> list[str]:
    """The outermost quoted spans of one piece of prose, left to right. A quote
    inside another (`match "x y"`) stays part of the outer span."""
    return [next(g for g in m.groups() if g is not None) for m in _QUOTED.finditer(text or "")]


def prose(parts: list[str]) -> dict:
    """`{_text, _plain, _quoted}` for a candidate. Each part (a title, one
    thread, a goal) is read on its own: joined, an unclosed quote in one
    part paired with the next part's and swallowed the prose between."""
    plain: set[str] = set()
    quoted: list[set[str]] = []
    for p in parts:
        quoted += [s for s in map(tokens, quoted_spans(p)) if s]
        plain |= tokens(_QUOTED.sub(" ", p or ""))
    return {"_text": plain.union(*quoted), "_plain": plain, "_quoted": quoted}


def _words(hit: list[str], terms: dict[str, tuple[str, int]]) -> int:
    """How many words `hit` tokens of the query make. Overlapping CJK bigrams
    count by the characters they cover, two to a word: 聊天记录 (3 bigrams) is
    two words, 数据库 (2 bigrams) is one."""
    ascii_words = {terms[t][0] for t in hit if terms[t][1] < 0}
    chars: dict[str, set[int]] = {}
    for t in hit:
        unit, off = terms[t]
        if off >= 0:
            chars.setdefault(unit, set()).update((off, off + 1))
    return len(ascii_words) + sum(max(1, len(c) // 2) for c in chars.values())


# ASCII-only boundaries: `\w` matches CJK, so `(?<![\w-])` refused the slug in
# "继续cable-drum的图", where Chinese runs straight into the English word.
_EDGE_L, _EDGE_R = r"(?<![A-Za-z0-9_-])", r"(?![A-Za-z0-9_-])"


def _mentions(text: str, name: str) -> bool:
    return len(name) >= 3 and bool(
        re.search(_EDGE_L + re.escape(name.lower()) + _EDGE_R, text.lower()))


def match_candidates(board: dict, plan_rows: dict[str, dict], crashed: list[dict] = ()) -> list[dict]:
    """Everything a sentence could continue, before scoring. `plan_rows` is
    `open_plan_rows()`; `crashed` is `check` results to offer back."""
    owners = board["projects"]["owners"]
    plan_owner = {pl: r["id"] for r in board["projects"]["rows"] for pl in r["plans"]}
    holders = {(p["plan"], c["id"]): c for p in board["plans"] for c in p["claims"]}
    problem = {p["plan"]: p.get("problem", "") for p in board["plans"]}
    age = {t["slug"]: t["age_days"] for t in board["tracks"]}
    out = []
    for t in board["tracks"]:
        own = owners.get(t["slug"], [])
        out.append({
            "kind": "track", "project": own[0] if own else "", "track": t["slug"], "plan": "", "row": "",
            "title": t["purpose"] or t["title"] or t["slug"],
            "note": {"live": "a session is on it now",
                     "parked": f"parked: {t['parked_reason'] or ''}".rstrip(": "),
                     "dormant": f"untouched {t['age_days']} days"}.get(t["lane"], ""),
            "command": f"/eos-session-resume {t['slug']}", "age": t["age_days"],
            "_name": tokens(t["slug"]),
            **prose([t["title"] or "", t["purpose"] or ""] + [th["text"] for th in t["threads"]]),
            "_say": [(t["slug"], EXACT_BOOST)]})
    for plan, d in plan_rows.items():
        done = {r["id"] for r in d["rows"] if r["status"] == "done"}
        track = d["track"]
        for r in d["rows"]:
            claim = holders.get((plan, r["id"]))
            if r["status"] == "queued":
                waits = [x for x in r["deps"] if x not in done]
                note = f"waits on {', '.join(waits)}" if waits else "claimable"
            elif r["status"] == "active" and claim and not claim.get("holder_live"):
                note = f"claimed by #{claim['sid'] or '?'} with no live session: ask before taking it"
            else:
                continue
            own = plan_owner.get(plan) or (owners.get(track) or [""])[0]
            out.append({
                "kind": "plan-row", "project": own, "track": track, "plan": plan, "row": r["id"],
                "title": r.get("task", ""), "note": note,
                "command": f"/eos-session-resume {track} {plan}:{r['id']}" if track else "",
                "age": age.get(track, 999),
                # The row id is part of the row's name, so "cable-pulling-hosted 的 T8"
                # picks T8: without it every row of the plan tied and the first won.
                "_name": tokens(plan) | tokens(r["id"]),
                **prose([r.get("task", ""), problem.get(plan, "")]),
                # Naming the plan names every row; the row id (a name word above) picks one.
                "_say": [(plan, EXACT_BOOST)]})
    for p in board["projects"]["rows"]:
        out.append({
            "kind": "project", "project": p["id"], "track": (p["tracks"] or [""])[0], "plan": "", "row": "",
            "title": (p.get("goal") or "").split("\n")[0][:160] or p["id"],
            "note": "" if p["tracks"] else "no track yet",
            "command": f"/eos-session-resume {p['tracks'][0]}" if p["tracks"] else "",
            "age": min((age.get(t, 999) for t in p["tracks"]), default=999),
            "_name": tokens(p["id"]),
            **prose([p.get("goal") or "", p["next_session_task"], p["next_personal_task"]]),
            "_say": [(p["id"], EXACT_BOOST)]})
    for c in crashed:
        if c["state"] != BAD or not c["transcript"]:
            continue
        out.append({
            "kind": "unhandled-session", "project": "", "track": (c["tests"]["remembered"]["briefs"] or [""])[0],
            "plan": "", "row": "", "title": c["title"] or "(untitled)", "note": c["reason"],
            "command": c["offer"], "age": 0, "session": c["sid"],
            "_name": {c["sid"]}, "_text": tokens(c["title"]),
            "_say": [(c["sid"], EXACT_BOOST)]})
    return out


def match(text: str, candidates: list[dict], limit: int = 8) -> dict:
    """`{verdict, pick, candidates}` — verdict `confident` (bind the pick),
    `unsure` (offer the top groups), or `new` (nothing above MATCH_MIN)."""
    n = len(candidates) or 1
    df: dict[str, int] = {}
    for c in candidates:
        for t in c["_name"] | c["_text"]:
            df[t] = df.get(t, 0) + 1
    idf = {t: math.log(1 + n / (1 + k)) for t, k in df.items()}
    rarest = math.log(1 + n)
    terms = _terms(text)
    asked = set(terms)
    q = [t for t in asked if t in idf]
    long_enough = _sentence_words(text) >= ECHO_WORDS
    # An English word no candidate has still says the sentence is about
    # something else ("hiking trip to the blue mountains" matched a track on
    # "trip" + "plan"), so it weighs in the denominator at half the rarest
    # weight. CJK bigrams do not: one unknown word splits into several, and
    # "微信聊天导出 visa" would drown its one real word.
    unknown = [t for t in asked if t not in idf and t.isascii()]
    denom = sum(idf[t] for t in q) + OOV_WEIGHT * rarest * len(unknown)
    scored = []
    for c in candidates:
        hits = {t: idf[t] * (NAME_WEIGHT if t in c["_name"] else 1.0)
                for t in q if t in c["_name"] or t in c["_text"]}
        mass = sum(hits.values())
        # A hit found only inside a quote that holds the sentence: the note may
        # quote the sentence rather than be about it, so it is asked, never
        # bound. A word of its own name in the sentence settles it ("stream-json
        # output format aura" retypes aura-voice's quoted command).
        echo = long_enough and not asked & c["_name"] and any(
            len(s & asked) >= ECHO_SHARE * len(asked) and hits.keys() & (s - c.get("_plain", set()))
            for s in c.get("_quoted", ()))
        said = [s for s, _ in c["_say"] if _mentions(text, s)]
        boost = max((b for s, b in c["_say"] if s in said), default=0.0)
        # One rare word in a candidate's prose is a coincidence ("bake sourdough
        # bread" against a kitchen brief that mentions a bread maker): it takes a
        # word of the candidate's own name, two shared words, or naming it
        # outright. Words, not tokens: one CJK word is several bigrams.
        if not said and (mass < MIN_MASS * rarest
                         or not (_words(list(hits), terms) >= 2 or any(t in c["_name"] for t in hits))):
            continue
        score = (mass / denom if denom else 0.0) + boost
        score += RECENCY_BOOST * max(0.0, 1 - c["age"] / DORMANT_DAYS)
        # The score is coverage, so one word in one name always scores
        # NAME_WEIGHT however common it is ("emptyos" bound release-tiers).
        # Binding without a name said outright takes two specific words.
        specific = _words([t for t in hits if idf[t] >= SPECIFIC * rarest], terms)
        why = [f"names {s!r}" for s in said[:1]]
        if hits:
            why.append("shares " + ", ".join(sorted(hits, key=hits.get, reverse=True)[:5]))
        if echo:
            why.append("it may only quote this sentence")
        if c["note"]:
            why.append(c["note"])
        row = {k: v for k, v in c.items() if not k.startswith("_") and k != "age"}
        row.update(score=round(score, 3), why="; ".join(why), exact=bool(said), specific_words=specific,
                   quotes_sentence=bool(echo),
                   group=c["project"] or c["track"] or c["plan"] or c.get("session", ""))
        scored.append(row)
    kind_rank = {"plan-row": 0, "track": 1, "project": 2, "unhandled-session": 3}
    scored.sort(key=lambda r: (-r["score"], kind_rank[r["kind"]]))
    best: dict[str, dict] = {}
    for r in scored:
        best.setdefault(r["group"], r)
    groups = list(best.values())
    top = groups[0] if groups else None
    second = groups[1] if len(groups) > 1 else None
    named = {r["group"] for r in scored if r["exact"]}   # groups the sentence names outright
    if top is None or top["score"] < MATCH_MIN:
        verdict = "new"
    elif top["exact"] and len(named) == 1:
        verdict = "confident"  # one group named outright, and no other
    elif (not named and not top["quotes_sentence"]
          and top["specific_words"] >= CONFIDENT_WORDS and top["score"] >= CONFIDENT
          and (second is None or top["score"] >= MARGIN * second["score"])):
        verdict = "confident"
    else:
        verdict = "unsure"
    return {"verdict": verdict, "pick": top if verdict == "confident" else None,
            "groups": [g["group"] for g in groups[:3]], "candidates": scored[:limit]}


def render_match(m: dict) -> str:
    L = [f"verdict: {m['verdict']}"]
    if m["pick"]:
        L.append(f"bind: {m['pick']['command'] or '(no resume command: ' + m['pick']['kind'] + ')'}")
    for r in m["candidates"]:
        where = " · ".join(x for x in (r["project"], r["track"],
                                       f"{r['plan']}:{r['row']}" if r["plan"] else "") if x)
        L.append(f"  {r['score']:.2f}  {r['kind']:<17} {where}")
        L.append(f"        {_cell(r['title'], 100)}")
        L.append(f"        {r['why']}")
        if r["command"]:
            L.append(f"        → {r['command']}")
    return "\n".join(L) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--write", action="store_true", help=f"render _next/{BOARD_NAME}")
    ap.add_argument("--live-minutes", type=int, default=120)
    ap.add_argument("--log-dir", default="", help="override the vault log dir (testing)")
    sub = ap.add_subparsers(dest="cmd")
    for name in ("park", "unpark", "close"):
        sp = sub.add_parser(name)
        sp.add_argument("slug")
        sp.add_argument("--apply", action="store_true")
        if name == "park":
            sp.add_argument("--reason", default="")
        if name == "close":
            sp.add_argument("--disposition", default="")
    sp = sub.add_parser("merge")
    sp.add_argument("into")
    sp.add_argument("src")
    sp.add_argument("--apply", action="store_true")
    sp = sub.add_parser("dispatch")
    # Accepted after the subcommand as well; SUPPRESS keeps the top-level value.
    sp.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    sp.add_argument("--live-minutes", type=int, default=argparse.SUPPRESS)
    sp.add_argument("--project", default=None)
    sp.add_argument("--slots", type=int, default=None, help="open at most N (never above the free slots)")
    sp.add_argument("--not-counted", action="append", default=[], metavar="SID8",
                    help="a session that is not work in progress (the supervisor); repeatable")
    sp = sub.add_parser("match", help="rank the tasks a sentence could continue")
    sp.add_argument("text")
    sp.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    sp.add_argument("--limit", type=int, default=8)
    sp = sub.add_parser("check", help="is a session bound / remembered / landed / ended?")
    sp.add_argument("--session", default="", metavar="SID8", help="one session; default every recent one")
    sp.add_argument("--hours", type=int, default=RECENT_HOURS)
    sp.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    sp.add_argument("--live-minutes", type=int, default=argparse.SUPPRESS)
    args = ap.parse_args()

    log = Path(args.log_dir) if args.log_dir else log_dir()
    if args.cmd == "check":
        opened = open_claude_sessions()
        tc = load_transcript_cache()
        if args.session:
            try:
                res = [check(args.session, log, open_sessions=opened, transcripts=tc,
                             live_minutes=args.live_minutes)]
            except ValueError as e:
                raise SystemExit(str(e)) from None
        else:
            res = check_recent(log, hours=args.hours, open_sessions=opened, transcripts=tc,
                               live_minutes=args.live_minutes)
        save_transcript_cache(tc)
        if args.json:
            counts = {s: sum(r["state"] == s for r in res) for s in (OK, WARN, BAD)}
            return emit_json(True, "ok", " · ".join(f"{k} {v}" for k, v in counts.items()), {"sessions": res})
        print(render_check(res), end="")
        return 0
    if args.cmd == "match":
        board = scan(log, args.live_minutes)
        tc = load_transcript_cache()
        crashed = check_recent(log, open_sessions=open_claude_sessions(), transcripts=tc, ended_only=True,
                               live_minutes=args.live_minutes)
        save_transcript_cache(tc)
        m = match(args.text, match_candidates(board, open_plan_rows(log / "_plans"), crashed), args.limit)
        if args.json:
            return emit_json(True, "ok", f"{m['verdict']}: {len(m['candidates'])} candidate(s)", m)
        print(render_match(m), end="")
        return 0
    if args.cmd == "dispatch":
        board = scan(log, args.live_minutes)
        d = dispatch(board, open_plan_rows(log / "_plans"), project=args.project, slots=args.slots,
                     commit_gb=commit_charge_gb(), not_counted=tuple(args.not_counted),
                     open_sessions=open_claude_sessions())
        if args.project and not d["roadmap"]:
            raise SystemExit(f"no listed project named exactly {args.project!r}")
        if args.json:
            return emit_json(True, "ok", f"{len(d['open_now'])} to open · {d['free']} free", d)
        print(render_dispatch(d), end="")
        return 0
    if args.cmd:
        mode, plan = mutate(args, log)
        if args.json:
            return emit_json(True, mode, f"{args.cmd}: {len(plan)} step(s)", {"steps": plan})
        print(f"[{mode}] {args.cmd}")
        for s in plan:
            print("  -", s)
        if mode == "dry-run":
            print("  (nothing written — rerun with --apply)")
        return 0

    board = scan(log, args.live_minutes)
    if args.write:
        atomic_write_text(log / "_next" / BOARD_NAME,
                          render(board, datetime.datetime.now().strftime("%Y-%m-%d %H:%M")))
    if args.json:
        lanes = board["lanes"]
        return emit_json(True, "ok", " · ".join(f"{k} {v}" for k, v in lanes.items()), board)
    print(" · ".join(f"{LANE_HEAD[k]} {v}" for k, v in board["lanes"].items()))
    print(f"live sessions: {len(board['live'])} · plans: {len(board['plans'])} · "
          f"decision queue: {sum(th['kind'] == 'kevin' for t in board['tracks'] for th in t['threads'])}")
    if args.write:
        print(f"wrote {log / '_next' / BOARD_NAME}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
