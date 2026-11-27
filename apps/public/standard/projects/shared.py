"""projects — module-level constants + pure helpers shared across helper modules.

Extracted from app.py so helper modules (reading) can import these directly
without cycling through the spine `.app` module.

Pure functions only — no `self`, no kernel access, no I/O.
"""

from __future__ import annotations
import re
from datetime import date

from emptyos.sdk.project_meta import KV_LINE, markdown_section
from emptyos.sdk.source_set import CLIENT_SOURCE_TAG  # noqa: F401 — re-export


# Subdirectories are created LAZILY on first write (self.write / mkdir with
# parents=True at the write site) — never eagerly at project creation, so the
# vault-structure scanner's empty-dir pruning (scripts/check_vault_structure.py)
# and project scaffolding don't fight.
PROJECT_STRUCTURE = {
    "main": "{id}/{id}.md",  # Main project note (frontmatter + tasks + notes)
    "docs": "{id}/docs/",  # Specs, meeting notes, research
    "assets": "{id}/assets/",  # Attachments (images, PDFs, exports)
    "log": "{id}/log/",  # Activity logs, changelogs, decision records
}

# One lifecycle vocabulary for every project read/write surface. `spec-ready`
# is the deliberate handoff into Reactor -> App Builder; `archived` remains a
# real terminal state rather than a UI-only column.
PROJECT_STATUSES = (
    "idea",
    "active",
    "spec-ready",
    "blocked",
    "shelved",
    "completed",
    "archived",
)

# The area model (vault `30_Resources/EmptyOS/projects/areas.md`): a note with
# `kind: area-home` is an area's data home, not a project — listed, but never
# counted as one (no deadline, no progress, no "stale").
AREA_HOME = "area-home"

# ASCII digits only — `\d` would also accept full-width ones.
_ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")

# Characters some reader of the note treats as a line break: C0 controls and
# DEL, plus NEL / LS / PS, which YAML 1.1 parsers split on.
_LINE_BREAKS = frozenset(chr(c) for c in range(32)) | {"\x7f", "\x85", "\u2028", "\u2029"}


def is_area_home(p: dict) -> bool:
    return (p.get("kind") or "").strip().lower().replace("_", "-") == AREA_HOME


def line_error(field: str, value) -> str | None:
    """A frontmatter scalar must be one string on one line. Checked on the RAW
    value — the writer writes it as given, so stripping first would wave a
    leading newline through. A list is refused: `str(list)` hides its newlines."""
    if value is None:
        return None
    if not isinstance(value, str):
        return f"{field} must be a string"
    if any(c in _LINE_BREAKS for c in value):
        return f"{field} must be a single line"
    return None


def area_error(value, areas: list[str]) -> str | None:
    """Why *value* can't be written as `area:`, or None when it can.

    Empty clears the field. An empty vocabulary (no `areas.md` in this vault)
    accepts any single-line value: a vault without the model must still work,
    and refusing every value there would make the field unusable rather than
    checked. (Reporting a missing vocabulary is the project guard's job, P8.)
    """
    err = line_error("area", value)
    if err:
        return err
    v = (value or "").strip()
    # The board's "No area" column key is backtick-quoted; an area can never be.
    if "`" in v:
        return "area cannot contain a backtick"
    if not v or not areas or v in areas:
        return None
    return f"unknown area '{v}'. Use one of: {', '.join(areas)}"


def date_error(field: str, value) -> str | None:
    """A real `YYYY-MM-DD` calendar date, or empty; anything else is refused
    before it is written."""
    err = line_error(field, value)
    if err:
        return err
    v = (value or "").strip()
    if not v:
        return None
    if _ISO_DATE.fullmatch(v):
        try:
            date.fromisoformat(v)
            return None
        except ValueError:
            pass
    return f"{field} must be a YYYY-MM-DD date, got '{v}'"


def resolve_inherited_areas(projects: list[dict]) -> None:
    """Fill `area` on subprojects that set none, from the nearest ancestor
    (via `parent:`) that does, and mark them `area_inherited`. In place.

    A `parent:` cycle or a parent outside *projects* stops the walk — the row
    keeps `area: None` rather than looping or guessing.
    """
    by_id = {p["id"]: p for p in projects}
    for p in projects:
        if p.get("area"):
            continue
        seen = {p["id"]}
        cur = by_id.get(p.get("parent") or "")
        while cur is not None and cur["id"] not in seen:
            if cur.get("area"):
                p["area"] = cur["area"]
                p["area_inherited"] = True
                break
            seen.add(cur["id"])
            cur = by_id.get(cur.get("parent") or "")


PROJECT_TYPES = {
    "personal": {
        "label": "Personal",
        "stages": [],
        "labels": {},
        "templates": ["standard", "learning", "creative", "migration"],
    },
    "engineering": {
        "label": "Engineering",
        "stages": ["concept", "design", "calculation", "review", "approval", "construction"],
        "labels": {
            "concept": "Concept",
            "design": "Design",
            "calculation": "Calculation",
            "review": "Review",
            "approval": "Approval",
            "construction": "Construction",
        },
        "templates": ["engineering", "cable-design"],
    },
    "development": {
        "label": "Development",
        "stages": ["planning", "development", "testing", "review", "release"],
        "labels": {
            "planning": "Planning",
            "development": "Development",
            "testing": "Testing",
            "review": "Review",
            "release": "Release",
        },
        "templates": ["development"],
    },
}

PROJECT_FEATURES = {
    "tasks": {
        "label": "Tasks",
        "tab": True,
        "order": 10,
        "default_on": ["personal", "engineering", "development"],
    },
    "docs": {
        "label": "Docs",
        "tab": True,
        "order": 20,
        "default_on": ["personal", "engineering", "development"],
    },
    "stages": {
        "label": "Stages",
        "tab": False,
        "order": 5,
        "default_on": ["engineering", "development"],
    },
    "code": {"label": "Code", "tab": True, "order": 30, "default_on": ["development"]},
    "sprints": {"label": "Sprints", "tab": True, "order": 25, "default_on": ["development"]},
    "milestones": {"label": "Milestones", "tab": True, "order": 35, "default_on": ["development"]},
    "releases": {"label": "Releases", "tab": True, "order": 40, "default_on": ["development"]},
    "tools": {"label": "Tools", "tab": True, "order": 50, "default_on": ["engineering"]},
    "calculations": {
        "label": "Calculations",
        "tab": True,
        "order": 55,
        "default_on": ["engineering"],
    },
}

# Task metadata prefixes (indented lines under a task)
META_PREFIXES = {
    "info", "need", "calc", "ref", "depends_on", "blocks", "sprint", "milestone",
    "assigned",  # "<agent_id>:<job_id>" — set by assign_task_to_agent (dispatch bridge to staff)
}

_META_RE = re.compile(r"\s+- (" + "|".join(META_PREFIXES) + r"):\s*(.+)")

# Tag on a client document registered for one project. kb owns it
# (`apps/public/standard/kb/shared.py` SOURCE_TAG); projects does not depend on
# kb, so CLIENT_SOURCE_TAG (imported above) comes from the SDK's source sets,
# which flag such notes; the kb and SDK spellings are pinned equal by a test.


def scan_task_meta_block(lines: list[str], line_num: int) -> dict:
    """Scan the indented metadata lines directly under task `line_num`.

    Shared by every task-meta writer/reader (add-meta, task-assignee) so
    "where does this task's metadata block end" and "which line already
    holds type X" are answered once, not re-scanned per call site.

    Returns {"insert_at": <index past the last meta line — append here for
    a NEW line of any type>, "by_type": {<type>: <last line index seen for
    that type>}}. Multiple lines of the same type are legal (e.g. several
    `info:` notes); `by_type` deliberately keeps only the last, which is
    exactly what a caller enforcing "at most one live line" (task-assignee's
    `assigned:`) wants to find and replace.
    """
    insert_at = line_num + 1
    by_type: dict[str, int] = {}
    while insert_at < len(lines):
        m = _META_RE.match(lines[insert_at])
        if not m:
            break
        by_type[m.group(1)] = insert_at
        insert_at += 1
    return {"insert_at": insert_at, "by_type": by_type}


# ── Markdown section parsing (shared by dev_features + workspace) ──
# Pure helpers for reading `## Section` blocks and the `### Sprint N: …` shape.
# Live here (not in a helper module) so any helper can import them without a
# helper-to-helper dependency (.claude/rules/multi-module-apps.md §4/§6).
_NEXT_H2 = re.compile(r"^##\s+", re.MULTILINE)
_SPRINT_HEADING = re.compile(
    r"###\s+Sprint\s+(\d+):\s*(.+?)\s*\((\d{4}-\d{2}-\d{2})\s*[—–-]\s*(\d{4}-\d{2}-\d{2})\)"
)

# Section + key-value primitives live in the SDK since the milestone parser moved
# there (emptyos/sdk/project_meta.py). `_NEXT_H2` above stays for
# dev_features' `_append_to_section`.
_KV_LINE = KV_LINE
_parse_section = markdown_section


def _parse_sprints(content: str) -> list[dict]:
    """Parse the ## Sprints section into structured sprint objects."""
    section = _parse_section(content, "Sprints")
    if not section:
        return []

    sprints = []
    current = None
    for line in section.split("\n"):
        m = _SPRINT_HEADING.match(line.strip())
        if m:
            if current:
                sprints.append(current)
            current = {
                "num": int(m.group(1)),
                "name": m.group(2).strip(),
                "start": m.group(3),
                "end": m.group(4),
                "status": "active",
                "goal": "",
            }
        elif current:
            kv = _KV_LINE.match(line)
            if kv:
                key, val = kv.group(1), kv.group(2).strip()
                if key in ("status", "goal"):
                    current[key] = val
    if current:
        sprints.append(current)
    return sprints


def insert_task_line(content: str, task_line: str) -> str:
    """Return *content* with *task_line* placed at the end of its `## Tasks` section.

    Three shapes, and the third is the one that used to 500. The section is
    found, and:

    - another `## ` heading follows it -> insert after the section's last
      content line, above any blank lines and one-line `<!-- ... -->` markers
      that sit just over that heading (they belong to it), so a new task lands
      inside Tasks, on its own line, rather than at the bottom of the note;
    - nothing follows it -> append at the end;
    - **the heading is the last line and carries no trailing newline** -> also
      append at the end. `add_task_to_project` used to reach for
      ``content.index("\\n", idx)`` here, which raises ``ValueError: substring
      not found`` on a note ending exactly `## Tasks`. That is not a
      hypothetical: `54-day-safe-projects.md` is an 8-byte note of precisely
      that shape, and being alphabetically first it is `items[0]` of
      `/projects/api/list` — so every test that grabs the first project hit a
      500 (`tests/test_sys_projects.py`, red since at least 2026-08-30).

    No `## Tasks` at all -> the section is created. Pure: no `self`, no I/O.
    """
    if "## Tasks" not in content:
        return content.rstrip() + "\n\n## Tasks\n" + task_line + "\n"

    idx = content.index("## Tasks")
    end_of_heading = content.find("\n", idx)
    # `find`, not `index` — a missing newline is a shape to handle, not an
    # error. Guard the next-section search too: with end_of_heading == -1 the
    # `+ 1` would restart the scan at 0 and could match a heading *above*
    # Tasks, splicing the task into an earlier section.
    next_section = content.find("\n## ", end_of_heading + 1) if end_of_heading >= 0 else -1
    if next_section > 0:
        # Blank lines and one-line `<!-- ... -->` markers just above the next
        # heading belong to that heading, so the task goes above them. Slicing
        # at the heading used to glue the task onto whatever line came last —
        # a marker (`...-->- [ ] task`) or another task (`- [ ] a- [ ] task`),
        # where no task scanner sees it (2026-11-02).
        lines = content[:next_section].split("\n")
        carried: list[str] = []
        while len(lines) > 1 and _belongs_to_next_heading(lines[-1]):
            carried.insert(0, lines.pop())
        head = "\n".join(lines + [task_line])
        return "\n".join([head, *carried]) + content[next_section:]
    return content.rstrip() + "\n" + task_line + "\n"


def _belongs_to_next_heading(line: str) -> bool:
    s = line.strip()
    return not s or (s.startswith("<!--") and s.endswith("-->"))


def without_task_line(content: str, task_line: str) -> str | None:
    """Return *content* minus the last line equal to *task_line*, or ``None``.

    The inverse of `insert_task_line`, for undoing an add. Exact match only
    (trailing whitespace aside): a task the user has since ticked, edited or
    re-dated no longer matches, so undo refuses instead of deleting something
    that is no longer the thing that was added. Pure: no `self`, no I/O.
    """
    want = task_line.rstrip()
    if not want:
        return None
    lines = content.split("\n")
    for i in range(len(lines) - 1, -1, -1):
        if lines[i].rstrip() == want:
            del lines[i]
            return "\n".join(lines)
    return None
