"""The argv that actually limits a spawned ``claude -p`` to a tool list.

Stdlib-only and top-level so the kernel's claude-cli provider, the
agent-runtime plugin and a daemon-free test can all import it without pulling
in ``emptyos.sdk`` (see .claude/rules/top-level-modules.md).

Why this exists: every spawn passed ``--dangerously-skip-permissions
--allowedTools <list>`` and treated the list as the limit. It is not one.
``--allowedTools`` only names tools that run without a permission prompt, and
skip-permissions removes every prompt, so the list changed nothing. Measured
2026-11-13 on claude 2.1.323 by reading the ``tools`` array of the stream-json
init event:

    --allowedTools "Read"                 30 built-in tools, 68 MCP tools
    --tools "Read,Grep"                    2 built-in tools, 93 MCP tools
    --tools "Read,Grep" --strict-mcp-config  2 built-in tools, 0 MCP tools

The MCP tools were the operator's own connectors (mail send, file share,
calendar, a browser), started for every think call. ``--tools`` limits the
built-in set; ``--strict-mcp-config`` drops every MCP server except the ones
named by a ``--mcp-config`` on the same command line. Both are needed.

A name the CLI does not know is dropped without an error, so a typo in a tool
list removes that tool rather than failing the spawn. And naming ``Task``
removes ``WebFetch`` from the parent's own tools (measured the same day:
``--tools "WebFetch,Read,Grep,Glob,Write,Task"`` started without WebFetch), so
a list that needs the web must not also name ``Task``.

The config-file deny (``spawn_settings``) binds the built-in Read and Edit
tools only. An agent whose list grants ``Bash`` can still read the file from a
shell, and so can a think call with the MCP bridge on (``mcp_enabled``), whose
``mcp__emptyos__Bash`` / ``Write`` tools the rule does not cover. Glob
characters in the path (``[ ] * ? { }``) are not escaped, and case or 8.3
spellings of the same file are unmeasured.
"""

from __future__ import annotations

import fnmatch
import json
import ntpath
import os
import posixpath
import re
from collections.abc import Iterable
from pathlib import PurePosixPath, PureWindowsPath

MCP_PREFIX = "mcp__"
# Built-in helpers the CLI starts alongside any MCP server (seen in real init
# events from claude 2.1.238 with an MCP config); they read MCP resources and
# are not named in a tool list.
MCP_RESOURCE_TOOLS = frozenset({"ListMcpResourcesTool", "ReadMcpResourceTool", "ReadMcpResourceDirTool"})
_TOOL_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]*")
_DRIVE = re.compile(r"[A-Za-z]:")


def deny_rule_path(path: str) -> str:
    """An absolute file path in permission-rule form: ``//c/dir/file``.

    A rule path starting with ``//`` is absolute; a Windows drive letter is
    written lower-case as the first segment. Measured 2026-11-13: a
    ``Read(//c/.../emptyos.toml)`` deny passed through ``--settings`` refused
    the read, and the same run without it returned the file.
    """
    # The kernel's Config keeps the path it was opened with, which is the
    # relative "emptyos.toml" by default. A relative rule is read against the
    # settings source, not this process's cwd, so it would deny nothing: the
    # first live check (2026-11-13) read the config straight through it.
    if not (PureWindowsPath(path).is_absolute() or path.startswith("/")):
        path = os.path.abspath(path)
    win = PureWindowsPath(path)
    if _DRIVE.fullmatch(win.drive):
        # normpath is pure: it folds "." and ".." so one file has one rule.
        win = PureWindowsPath(ntpath.normpath(path))
        return "//" + "/".join([win.drive[0].lower(), *win.parts[1:]])
    if win.drive:
        # \\server\share\... or \\?\D:\...: no measured rule form exists, and
        # a wrong one denies nothing without saying so.
        raise ValueError(f"no deny-rule form for a network or device path: {path!r}")
    return "/" + PurePosixPath(posixpath.normpath(path)).as_posix()


def spawn_settings(*, disable_hooks: bool = False, deny_paths: Iterable[str] = ()) -> str:
    """The ``--settings`` JSON for a spawned claude.

    ``deny_paths`` are files the spawned agent's Read and Edit tools refuse: a
    deny rule binds in every permission mode, skip-permissions included. It
    does not bind a shell, so it protects only an agent with no ``Bash``. The
    caller names the machine's config file here, which holds its login token
    and password in plain text.
    """
    if isinstance(deny_paths, (str, os.PathLike)):
        deny_paths = [deny_paths]  # a bare string would iterate per character
    settings: dict = {}
    if disable_hooks:
        settings["disableAllHooks"] = True
    rules = []
    for p in deny_paths:
        if p:
            rule = deny_rule_path(str(p))
            rules += [f"Read({rule})", f"Edit({rule})"]
    if rules:
        settings["permissions"] = {"deny": rules}
    return json.dumps(settings)


def builtin_tool_names(allowed_tools: str) -> list[str]:
    """Built-in tool names from a comma/space separated allow list.

    A scoped rule keeps only its tool name (``Bash(git *)`` -> ``Bash``):
    ``--tools`` takes names, and a scope is not a containment boundary. MCP
    names are left out, because ``--tools`` does not govern MCP tools.
    """
    if isinstance(allowed_tools, (list, tuple)):
        allowed_tools = ",".join(str(t) for t in allowed_tools)
    names: list[str] = []
    depth = 0
    token = ""

    def flush() -> None:
        name = token.split("(", 1)[0].strip()
        # A name must look like a tool name. That keeps out the CLI's own
        # keyword ``default`` (the whole default set) and ``*``, either of
        # which would widen the list instead of naming one tool.
        if (
            _TOOL_NAME.fullmatch(name)
            and name.lower() != "default"
            and not name.lower().startswith(MCP_PREFIX)
            and name not in names
        ):
            names.append(name)

    for ch in allowed_tools or "":
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        if depth == 0 and (ch == "," or ch.isspace()):
            flush()
            token = ""
        else:
            token += ch
    # An unclosed "(" leaves the tail in one token; its tool name still counts,
    # or a typo would start the agent with no tools and no error.
    flush()
    return names


def tool_limit_args(allowed_tools: str) -> list[str]:
    """argv fragment that confines a spawned claude to ``allowed_tools``.

    ``--tools`` with an empty value disables every built-in tool, which is what
    a list with no built-in name asks for. ``--allowedTools`` is kept so a run
    without skip-permissions still has its tools pre-approved, and so MCP tools
    the caller named stay pre-approved; it limits nothing.
    """
    if isinstance(allowed_tools, (list, tuple)):
        allowed_tools = ",".join(str(t) for t in allowed_tools)
    return [
        "--tools",
        ",".join(builtin_tool_names(allowed_tools)),
        "--strict-mcp-config",
        "--allowedTools",
        allowed_tools or "",
    ]


def init_event(line: str | bytes) -> dict | None:
    """The stream-json ``system``/``init`` event on ``line``, else None.

    A ``--output-format stream-json --verbose`` run prints it early but not
    first: SessionStart hook events come before it (line 6 of 6+ in a real
    run's stream read 2026-11-18, claude 2.1.326), so a reader must look at
    every line until it arrives. It is the only place the CLI says which tools
    it actually started: ``{"type": "system", "subtype": "init", "tools":
    [...], ...}``. ``--output-format json`` and ``text`` runs print no such
    event, so their limits cannot be observed.
    """
    if isinstance(line, bytes):
        line = line.decode("utf-8", errors="replace")
    line = line.strip()
    if '"init"' not in line:  # cheap pre-filter: this runs on every line
        return None
    try:
        event = json.loads(line)
    except ValueError:
        return None
    if (
        isinstance(event, dict)
        and event.get("type") == "system"
        and event.get("subtype") == "init"
        and isinstance(event.get("tools"), list)
    ):
        return event
    return None


def tool_limit_report(event: dict, allowed_tools: str) -> dict:
    """What a spawn asked for against what its init event says it started.

    Borrowed from Odysseus's containment rule (``docs/OPEN-SOURCE-BORROWING-PLAN.md``
    § Odysseus): a run reports the limits that took effect, not the ones it
    requested. ``extra`` lists started tools the list did not grant: a widened
    limit. ``missing`` lists granted built-in tools that did not start, which is
    how an unknown name or the ``Task``-drops-``WebFetch`` interaction shows up
    (both are silent in the CLI). ``tools_enforced`` covers the tool set only:
    it is true when nothing is extra, and says nothing about the config-file
    deny (``spawn_settings``), which an init event cannot show. Names match
    exactly; an MCP grant also matches an ``fnmatch`` pattern, and a
    server-level grant ``mcp__<server>`` covers that server's tools. The CLI's
    MCP resource helpers (``ListMcpResourcesTool`` and kin, not ``mcp__``
    names) count as granted whenever any MCP tool is, since they come with an
    MCP config rather than from the tool list.
    """
    if isinstance(allowed_tools, (list, tuple)):
        allowed_tools = ",".join(str(t) for t in allowed_tools)
    builtin = builtin_tool_names(allowed_tools)
    mcp_grants = [
        t.strip()
        for t in re.split(r"[,\s]+", allowed_tools or "")
        if t.strip().lower().startswith(MCP_PREFIX)
    ]
    started = [str(t) for t in event.get("tools") or []]

    def granted(tool: str) -> bool:
        if tool.lower().startswith(MCP_PREFIX):
            return any(
                fnmatch.fnmatchcase(tool, g)
                # A server-level grant has no tool part: "mcp__<server>".
                or (g.count("__") == 1 and tool.startswith(g + "__"))
                for g in mcp_grants
            )
        if tool in MCP_RESOURCE_TOOLS:
            return bool(mcp_grants)
        return tool in builtin

    extra = [t for t in started if not granted(t)]
    return {
        "observed": True,
        "tools_enforced": not extra,
        "tools": started,
        "extra": extra,
        "missing": [t for t in builtin if t not in started],
    }


def tool_limit_summary(report: dict) -> str:
    """One line naming what is wrong in a ``tool_limit_report``, or ``""``.

    Shared by every place that surfaces the report (agent-runtime's syslog
    warning, dogfood-agent's run record, the claude-cli provider's stream,
    model-bench's run notes), so
    a widened limit and a silently dropped tool read the same everywhere.
    """
    problems = []
    if report.get("extra"):
        problems.append(f"started tools its list did not grant: {', '.join(report['extra'])}")
    if report.get("missing"):
        problems.append(f"granted tools that did not start: {', '.join(report['missing'])}")
    return "; ".join(problems)
