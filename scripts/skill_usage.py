#!/usr/bin/env python3
"""How often each skill was actually used, by Claude and by Codex.

Reads session transcripts on this machine, never the network, and reports per
skill the number of SESSIONS that used it in the last N days, split by channel:

  claude_skill   Claude called the Skill tool with it
  claude_typed   the user typed `/<skill>` (a `<command-name>` record)
  claude_read    Claude opened `skills/<skill>/SKILL.md` with Read, or named it
                 in a Bash / PowerShell command (`cat`, `Get-Content`, ...)
  codex_read     a Codex tool call (shell command) named `skills/<skill>/SKILL.md`

A SESSION is Claude's `sessionId` (a subagent's transcript under
`<session>/subagents/` carries its parent's) and, for Codex, the root thread (a
forked or spawned thread's first `session_meta` names its parent, and the
history it replays then lands in the parent's session). Keyed by file instead,
the 2026-11-28 hostile review measured a ~36% overcount. Left over: a fork
re-stamps the replayed records with its own time, so a parent older than the
window can count as recent. That only ever overcounts, never hides a use.

A tool call naming 3 or more distinct skills is a scan over the trees (`rg`, a
loop) and counts for none of them. The read channels still count a session that
opened a single skill's file to EDIT it rather than follow it.

A session counts once per channel however many times it used the skill.
Codex has no Skill tool: it is shown a skill list at session start and opens the
SKILL.md it needs, so only tool-call arguments count. The skill list itself is
in a developer message and is never read as use.

"Known" skills are every directory holding a SKILL.md under `.claude/skills`,
`.agents/skills`, `skills/` (repo) and the two user stores (`~/.claude/skills`,
`~/.codex/skills`); `never_used` lists the known ones with no session at all.
That list is a candidate list, not a verdict: a skill used only on another
machine, or followed from inside another skill's text, does not show here.

Window: a transcript is read when its mtime is inside the window, and each
record is counted only when its own timestamp is too.

Graduated 2026-11-28 from a hand count (skill upkeep cycle 1, T3). Pure file
I/O, no kernel import. `--json` prints one agent-cli envelope.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
HOME = Path.home()
CHANNELS = ("claude_skill", "claude_typed", "claude_read", "codex_read")

SKILL_MD = re.compile(r"skills[/\\]+([A-Za-z0-9_.-]+)[/\\]+SKILL\.md")
COMMAND = re.compile(r"<command-name>/?([A-Za-z0-9:_.-]+)</command-name>")


def skill_roots() -> list[Path]:
    return [REPO / ".claude" / "skills", REPO / ".agents" / "skills", REPO / "skills",
            HOME / ".claude" / "skills", HOME / ".codex" / "skills"]


def known_skills(roots: list[Path]) -> set[str]:
    return {p.parent.name for r in roots if r.is_dir() for p in r.glob("*/SKILL.md")
            if not p.parent.name.startswith((".", "_"))}


def _bare(name: str) -> str:
    """`plugin:skill` -> `skill`, so a plugin-qualified call matches the directory."""
    return name.rsplit(":", 1)[-1]


def _in_window(record: dict, since: float) -> bool:
    ts = record.get("timestamp")
    if not isinstance(ts, str):
        return True  # no timestamp on the record: the file's mtime already passed
    try:
        when = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return True
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when.timestamp() >= since


def _records(path: Path):
    with path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if ("SKILL.md" not in line and '"Skill"' not in line
                    and "<command-name>" not in line and '"session_meta"' not in line):
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(rec, dict):
                yield rec


def _text_items(content) -> list[str]:
    if isinstance(content, str):
        return [content]
    if isinstance(content, list):
        return [c.get("text", "") for c in content
                if isinstance(c, dict) and c.get("type") == "text"]
    return []


BULK = 3  # a call naming this many distinct skills is a scan over the trees, not a use


def _reads(text: str) -> list[str]:
    """Skills a single tool call opens; none when it names BULK or more (an `rg`
    or a loop over the skill trees names every skill and follows none)."""
    names = sorted(set(SKILL_MD.findall(text)))
    return names if len(names) < BULK else []


Use = tuple[str, str]  # (channel, skill)


def claude_uses(rec: dict) -> list[Use]:
    msg = rec.get("message")
    if not isinstance(msg, dict):
        return []
    out: list[Use] = []
    content = msg.get("content")
    if rec.get("type") == "user":
        for text in _text_items(content):
            out += [("claude_typed", _bare(m)) for m in COMMAND.findall(text)]
    if rec.get("type") == "assistant" and isinstance(content, list):
        for item in content:
            if not (isinstance(item, dict) and item.get("type") == "tool_use"):
                continue
            inp, name = item.get("input") or {}, item.get("name")
            if name == "Skill" and isinstance(inp.get("skill"), str):
                out.append(("claude_skill", _bare(inp["skill"])))
            elif name == "Read" and isinstance(inp.get("file_path"), str):
                out += [("claude_read", m) for m in _reads(inp["file_path"])]
            elif name in ("Bash", "PowerShell") and isinstance(inp.get("command"), str):
                out += [("claude_read", m) for m in _reads(inp["command"])]
    return out


def codex_uses(rec: dict) -> list[Use]:
    p = rec.get("payload")
    if rec.get("type") != "response_item" or not isinstance(p, dict):
        return []
    if p.get("type") not in ("function_call", "custom_tool_call", "local_shell_call"):
        return []
    args = p.get("arguments") or p.get("input") or p.get("action") or ""
    if not isinstance(args, str):
        args = json.dumps(args)
    return [("codex_read", m) for m in _reads(args)]


def session_key(rec: dict, source: str) -> str | None:
    """The session a record belongs to, or None when this record does not say.

    Claude: `sessionId`, which a subagent's transcript (`<session>/subagents/`)
    shares with its parent. Codex: the FIRST `session_meta` of a file names the
    thread; a forked or spawned thread names its root in `parent_thread_id` /
    `forked_from_id`, so it joins the parent's session."""
    if source == "claude":
        sid = rec.get("sessionId")
        return sid if isinstance(sid, str) else None
    if rec.get("type") == "session_meta" and isinstance(rec.get("payload"), dict):
        p = rec["payload"]
        for k in ("parent_thread_id", "forked_from_id", "id"):
            if isinstance(p.get(k), str) and p[k]:
                return p[k]
    return None


def scan(claude_dir: Path, codex_dir: Path, days: int, known: set[str],
         now: float | None = None) -> dict:
    since = (now or time.time()) - days * 86400
    sessions: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    files = {"claude": 0, "codex": 0}
    for source, root, reader in (("claude", claude_dir, claude_uses),
                                 ("codex", codex_dir, codex_uses)):
        if not root.is_dir():
            continue
        for path in root.rglob("*.jsonl"):
            try:
                if path.stat().st_mtime < since:
                    continue
            except OSError:
                continue
            files[source] += 1
            key: str | None = None
            for rec in _records(path):
                if key is None:
                    key = session_key(rec, source)
                if not _in_window(rec, since):
                    continue
                for channel, name in reader(rec):
                    if name not in known:  # drops /clear, /model and other built-ins
                        continue
                    sessions[name][channel].add(f"{source}:{key or path}")
    rows = []
    for name, by in sessions.items():
        counts = {c: len(by.get(c, ())) for c in CHANNELS}
        total = len(set().union(*by.values()))
        rows.append({"skill": name, "sessions": total, **counts})
    rows.sort(key=lambda r: (-r["sessions"], r["skill"]))
    return {"days": days, "files_read": files, "known": len(known), "used": rows,
            "never_used": sorted(known - set(sessions))}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--days", type=int, default=60)
    ap.add_argument("--json", action="store_true", help="agent-cli envelope on stdout")
    ap.add_argument("--claude-dir", type=Path, default=HOME / ".claude" / "projects")
    ap.add_argument("--codex-dir", type=Path, default=HOME / ".codex" / "sessions")
    args = ap.parse_args(argv)
    if args.days < 1:
        ap.error("--days must be at least 1")

    result = scan(args.claude_dir, args.codex_dir, args.days, known_skills(skill_roots()))
    msg = (f"{len(result['used'])} of {result['known']} skills used in {args.days} days "
           f"({result['files_read']['claude']} Claude + {result['files_read']['codex']} "
           f"Codex transcripts)")
    if args.json:
        print(json.dumps({"ok": True, "code": "ok", "message": msg, "data": result},
                         ensure_ascii=False))
        return 0
    print(f"{'skill':40} {'sess':>5} {'skill':>6} {'typed':>6} {'read':>5} {'codex':>6}")
    for r in result["used"]:
        print(f"{r['skill']:40} {r['sessions']:>5} {r['claude_skill']:>6} "
              f"{r['claude_typed']:>6} {r['claude_read']:>5} {r['codex_read']:>6}")
    print(f"\nnever used ({len(result['never_used'])}): " + ", ".join(result["never_used"]))
    print(msg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
