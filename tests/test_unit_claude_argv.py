"""A spawned `claude -p` must be confined by `--tools` + `--strict-mcp-config`.

`--allowedTools` only names tools that skip the permission prompt, and every
spawn here also passes `--dangerously-skip-permissions`, so on its own the list
limits nothing. Measured 2026-11-13 on claude 2.1.323 (stream-json init event):
`--allowedTools "Read"` started 30 built-in tools and 68 MCP tools, the
operator's mail/drive/calendar connectors among them. `--tools "Read,Grep"
--strict-mcp-config` started 2 and 0.

Offline: the provider's `create_subprocess_exec` is replaced by a stub that
records the argv and aborts, so no real `claude` runs.
"""

from __future__ import annotations

import ast
import asyncio
import importlib.util
import json
import sys
from pathlib import Path

import pytest

from emptyos.capabilities.providers.claude_cli import ClaudeCLIThinkProvider
from emptyos.claude_argv import (
    builtin_tool_names,
    deny_rule_path,
    init_event,
    spawn_settings,
    tool_limit_args,
    tool_limit_report,
)

REPO = Path(__file__).resolve().parent.parent


def _value(argv: list[str], flag: str) -> str:
    return argv[argv.index(flag) + 1]


def _assert_confined(argv: list[str], expected_tools: str):
    assert "--tools" in argv, argv
    assert _value(argv, "--tools") == expected_tools
    assert "--strict-mcp-config" in argv, argv


# ── the helper ───────────────────────────────────────────────────────────


def test_tools_flag_carries_the_builtin_names():
    args = tool_limit_args("Read,Grep,Glob")
    _assert_confined(args, "Read,Grep,Glob")
    # Kept for a run without skip-permissions; it is not the limit.
    assert _value(args, "--allowedTools") == "Read,Grep,Glob"


def test_mcp_names_stay_out_of_tools_but_stay_preapproved():
    allowed = "Read,mcp__emptyos__Bash,mcp__emptyos__Write"
    args = tool_limit_args(allowed)
    _assert_confined(args, "Read")
    assert _value(args, "--allowedTools") == allowed


def test_a_scoped_rule_contributes_its_tool_name_once():
    assert builtin_tool_names("Bash(git log *), Read  Bash(npm run test),Edit") == [
        "Bash",
        "Read",
        "Edit",
    ]


def test_a_comma_inside_a_scope_does_not_split_the_rule():
    assert builtin_tool_names("Bash(echo a,b),Read") == ["Bash", "Read"]


def test_an_unclosed_scope_still_names_its_tool():
    # Without the final flush the tail stays in one token and the agent starts
    # with no tools and no error.
    assert builtin_tool_names("Read,Bash(git log") == ["Read", "Bash"]


@pytest.mark.parametrize("widener", ["default", "Default", "*", "Read;Grep", '"Read"'])
def test_a_keyword_or_junk_name_never_reaches_tools(widener):
    # `default` is the CLI's keyword for the whole default set, so passing it
    # through would undo the limit.
    assert builtin_tool_names(f"Grep,{widener}") == ["Grep"]


def test_a_list_is_accepted_like_its_comma_form():
    assert tool_limit_args(["Read", "Grep"]) == tool_limit_args("Read,Grep")


@pytest.mark.parametrize("allowed", ["", "mcp__x__y"])
def test_no_builtin_name_disables_every_builtin_tool(allowed):
    args = tool_limit_args(allowed)
    # `--tools ""` is the CLI's spelling of "no built-in tools"; omitting the
    # flag would hand back the whole default set.
    _assert_confined(args, "")


# ── the config-file deny rule ────────────────────────────────────────────
#
# Measured 2026-11-13: `Read(//c/<dir>/emptyos.toml)` passed through --settings
# refused the read of a dummy file; the same run without it returned the file.


@pytest.mark.parametrize(
    "path, rule",
    [
        (r"D:\emptyos\emptyos.toml", "//d/emptyos/emptyos.toml"),
        ("C:/Users/A B/emptyos.toml", "//c/Users/A B/emptyos.toml"),
        ("/app/emptyos.toml", "//app/emptyos.toml"),
    ],
)
def test_deny_rule_path_is_the_absolute_rule_form(path, rule):
    assert deny_rule_path(path) == rule


def test_dot_segments_fold_so_one_file_has_one_rule():
    assert deny_rule_path(r"D:\emptyos\.\sub\..\emptyos.toml") == "//d/emptyos/emptyos.toml"


@pytest.mark.parametrize("path", [r"\\server\share\emptyos.toml", "\\\\?\\D:\\emptyos.toml"])
def test_a_network_or_device_path_is_refused_not_guessed(path):
    # A made-up rule would deny nothing and say nothing.
    with pytest.raises(ValueError):
        deny_rule_path(path)


def test_a_single_path_is_one_rule_pair_not_one_per_character():
    assert _deny(spawn_settings(deny_paths=r"D:\emptyos\emptyos.toml")) == [
        "Read(//d/emptyos/emptyos.toml)",
        "Edit(//d/emptyos/emptyos.toml)",
    ]


def test_a_relative_config_path_becomes_an_absolute_rule(tmp_path, monkeypatch):
    # Config("emptyos.toml") is what the daemon really holds. The first live
    # check after this shipped read the config through a relative rule.
    monkeypatch.chdir(tmp_path)
    rule = deny_rule_path("emptyos.toml")
    assert rule == deny_rule_path(str(tmp_path / "emptyos.toml"))
    assert rule.startswith("//") and rule.endswith("/emptyos.toml")
    assert rule != "//emptyos.toml"


def _deny(settings_json: str) -> list[str]:
    return json.loads(settings_json).get("permissions", {}).get("deny", [])


def test_spawn_settings_denies_read_and_edit_of_each_path():
    assert _deny(spawn_settings(deny_paths=[r"D:\emptyos\emptyos.toml"])) == [
        "Read(//d/emptyos/emptyos.toml)",
        "Edit(//d/emptyos/emptyos.toml)",
    ]


def test_spawn_settings_without_paths_adds_no_permissions_block():
    assert json.loads(spawn_settings(disable_hooks=True)) == {"disableAllHooks": True}
    assert json.loads(spawn_settings(deny_paths=[""])) == {}


# ── the think provider ───────────────────────────────────────────────────


class _Spawned(Exception):
    pass


@pytest.fixture
def spawn(monkeypatch):
    seen: list[list[str]] = []

    async def fake_exec(*args, **kwargs):
        seen.append([str(a) for a in args])
        raise _Spawned

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    return seen


def _provider(**kw):
    p = ClaudeCLIThinkProvider(model="opus", **kw)
    p._claude_path = "/fake/claude"
    return p


# The literal, not ClaudeCLIThinkProvider.ALLOWED_TOOLS: a think call reads the
# web, so adding a shell or a write tool to that constant must fail a test.
THINK_TOOLS = "Read,Grep,Glob,WebSearch,WebFetch"


@pytest.mark.asyncio
async def test_execute_confines_the_think_call(spawn):
    with pytest.raises(_Spawned):
        await _provider().execute(prompt="hi")
    _assert_confined(spawn[0], THINK_TOOLS)
    assert spawn[0].count("--tools") == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("stream_json", [False, True])
async def test_execute_stream_confines_the_think_call(spawn, stream_json):
    with pytest.raises(_Spawned):
        async for _ in _provider().execute_stream(prompt="hi", stream_json=stream_json):
            pass
    _assert_confined(spawn[0], THINK_TOOLS)
    assert spawn[0].count("--tools") == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["execute", "stream"])
async def test_mcp_bridge_keeps_its_own_server_under_strict_config(spawn, path):
    # strict-mcp-config drops every server except the ones named by
    # --mcp-config, so the bridge must still pass its config on the same argv.
    # model="": nothing single-valued follows, so the prompt is the last token.
    p = _provider(mcp_enabled=True)
    p.model = ""
    with pytest.raises(_Spawned):
        if path == "execute":
            await p.execute(prompt="the prompt")
        else:
            async for _ in p.execute_stream(prompt="the prompt"):
                pass
    argv = spawn[0]
    _assert_confined(argv, THINK_TOOLS)
    assert "mcp__emptyos__Bash" in _value(argv, "--allowedTools")
    # --mcp-config takes several values: whatever follows its path must be a
    # flag, or a prompt on argv would be read as a second config file.
    after_config = argv[argv.index("--mcp-config") + 2]
    assert after_config.startswith("--"), argv
    assert argv[-1] == "the prompt"
    assert argv[-2] != _value(argv, "--mcp-config")


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["execute", "stream"])
async def test_think_call_cannot_read_the_config_file(spawn, path):
    p = _provider(deny_paths=[r"D:\emptyos\emptyos.toml"])
    with pytest.raises(_Spawned):
        if path == "execute":
            await p.execute(prompt="hi")
        else:
            async for _ in p.execute_stream(prompt="hi"):
                pass
    settings = _value(spawn[0], "--settings")
    assert "Read(//d/emptyos/emptyos.toml)" in _deny(settings)
    # The deny rides in the same settings object as the hook switch; a second
    # --settings would replace the first.
    assert json.loads(settings)["disableAllHooks"] is True
    assert spawn[0].count("--settings") == 1


def test_setup_hands_the_provider_the_config_path():
    # The provider only denies what it is given; the wiring is in setup.py.
    src = (REPO / "emptyos" / "capabilities" / "setup.py").read_text(encoding="utf-8")
    calls = [
        n
        for n in ast.walk(ast.parse(src))
        if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "ClaudeCLIThinkProvider"
    ]
    assert calls, "setup.py no longer constructs ClaudeCLIThinkProvider"
    for call in calls:
        value = next((k.value for k in call.keywords if k.arg == "deny_paths"), None)
        assert value is not None, "deny_paths not passed"
        # The value must be built from config.path, not None, [] or another path.
        assert "config.path" in ast.unparse(value), ast.unparse(value)


# ── agent-runtime (rooms, mail routines, dogfood, fix-agent) ─────────────


@pytest.fixture(scope="module")
def runtime_plugin():
    path = REPO / "plugins" / "agent-runtime" / "plugin.py"
    spec = importlib.util.spec_from_file_location("agent_runtime_argv_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod.AgentRuntimePlugin(kernel=None, manifest={})


def test_agent_runtime_confines_the_spawn(runtime_plugin):
    argv = runtime_plugin._build_claude_cmd(
        binary="/fake/claude",
        prompt="hi",
        system_prompt=None,
        allowed_tools="Read,Grep,Glob,WebFetch",
        model=None,
        effort=None,
        extra_args=None,
    )
    _assert_confined(argv, "Read,Grep,Glob,WebFetch")
    # The prompt stays the value of -p: a variadic flag placed before it would
    # swallow it.
    assert _value(argv, "-p") == "hi"
    # No kernel, no config path: nothing to deny, and no empty --settings.
    assert "--settings" not in argv


def test_agent_runtime_spawn_cannot_read_the_config_file(runtime_plugin, monkeypatch):
    class _Config:
        path = Path(r"D:\emptyos\emptyos.toml")

    class _Kernel:
        config = _Config()

    monkeypatch.setattr(runtime_plugin, "kernel", _Kernel(), raising=False)
    argv = runtime_plugin._build_claude_cmd(
        binary="/fake/claude",
        prompt="hi",
        system_prompt=None,
        allowed_tools="Read",
        model=None,
        effort=None,
        extra_args=None,
    )
    assert _deny(_value(argv, "--settings")) == [
        "Read(//d/emptyos/emptyos.toml)",
        "Edit(//d/emptyos/emptyos.toml)",
    ]


# ── what took effect: the init event against the grant ───────────────────

# Verbatim fields of the init event from a real agent-runtime run
# (data/apps/dogfood-agent/runs/20261117T143000-71b120/stream.jsonl, claude
# 2.1.326), granted "WebFetch,Bash,Read,Write,Edit".
_REAL_INIT = (
    '{"type":"system","subtype":"init","tools":["Bash","Edit","Read","WebFetch","Write"],'
    '"mcp_servers":[],"permissionMode":"bypassPermissions","claude_code_version":"2.1.326"}'
)


# A real stream prints SessionStart hook events before the init event (the
# init was on line 6 of the stream above), so the integration tests do too.
_HOOK_LINES = [
    '{"type":"system","subtype":"hook_started","hook_name":"SessionStart:startup"}',
    '{"type":"system","subtype":"hook_response","hook_name":"SessionStart:startup"}',
]


def _init(tools: list[str]) -> dict:
    return {"type": "system", "subtype": "init", "tools": tools}


def test_the_real_init_line_is_recognised_as_bytes_or_text():
    for line in (_REAL_INIT, _REAL_INIT.encode()):
        event = init_event(line)
        assert event is not None
        assert event["tools"] == ["Bash", "Edit", "Read", "WebFetch", "Write"]


@pytest.mark.parametrize(
    "line",
    [
        '{"type":"assistant","message":{"content":[{"type":"text","text":"init"}]}}',
        '{"type":"system","subtype":"init"}',  # no tools list: nothing to report
        # Another system event that happens to mention "init" and list tools.
        '{"type":"system","subtype":"status","tools":["Bash"],"note":"init"}',
        '{"type":"system","subtype":"init","tools":"Bash"}',
        "not json but mentions \"init\"",
        "",
    ],
)
def test_anything_but_an_init_event_with_a_tool_list_is_ignored(line):
    assert init_event(line) is None


def test_the_real_run_started_exactly_what_it_was_granted():
    report = tool_limit_report(init_event(_REAL_INIT), "WebFetch,Bash,Read,Write,Edit")
    assert report == {
        "observed": True,
        "tools_enforced": True,
        "tools": ["Bash", "Edit", "Read", "WebFetch", "Write"],
        "extra": [],
        "missing": [],
    }


def test_a_tool_the_list_did_not_grant_is_reported_as_a_widened_limit():
    report = tool_limit_report(_init(["Read", "Grep", "Bash"]), "Read,Grep")
    assert report["tools_enforced"] is False
    assert report["extra"] == ["Bash"]


def test_an_mcp_tool_counts_only_when_granted_by_name_or_pattern():
    started = ["Read", "mcp__emptyos__search", "mcp__emptyos__Bash", "mcp__gmail__send"]
    report = tool_limit_report(_init(started), "Read,mcp__emptyos__search")
    assert report["extra"] == ["mcp__emptyos__Bash", "mcp__gmail__send"]
    report = tool_limit_report(_init(started), "Read,mcp__emptyos__*")
    assert report["extra"] == ["mcp__gmail__send"]


def test_a_granted_tool_that_did_not_start_is_reported_missing_not_widened():
    # Naming Task drops WebFetch (measured 2026-11-13); the CLI says nothing.
    report = tool_limit_report(_init(["Read", "Task"]), "WebFetch,Read,Task")
    assert report["tools_enforced"] is True
    assert report["missing"] == ["WebFetch"]


class _Syslog:
    def __init__(self):
        self.warnings: list[tuple[str, str]] = []

    def warn(self, source, message, **_):
        self.warnings.append((source, message))


def _run_with_stdout(runtime_plugin, monkeypatch, lines: list[str], allowed: str):
    syslog = _Syslog()

    class _Kernel:
        pass

    kernel = _Kernel()
    kernel.syslog = syslog
    monkeypatch.setattr(runtime_plugin, "kernel", kernel, raising=False)
    monkeypatch.setattr(runtime_plugin, "resolve_claude_binary", lambda: "/fake/claude")

    async def fake_run(cmd, **kw):
        for line in lines:
            kw["on_stdout_line"](line.encode())
        return {"returncode": 0}

    monkeypatch.setattr(runtime_plugin, "run", fake_run)
    seen: list[bytes] = []
    result = asyncio.run(
        runtime_plugin.claude_cli_run(
            prompt="hi", allowed_tools=allowed, cwd=".", on_stdout_line=seen.append
        )
    )
    return result, syslog, seen


def test_claude_cli_run_reports_the_limits_the_run_started(runtime_plugin, monkeypatch):
    lines = [*_HOOK_LINES, _REAL_INIT, '{"type":"result","subtype":"success"}']
    result, syslog, seen = _run_with_stdout(
        runtime_plugin, monkeypatch, lines, "WebFetch,Bash,Read,Write,Edit"
    )
    assert result["tool_limits"]["observed"] is True
    assert result["tool_limits"]["tools_enforced"] is True
    assert syslog.warnings == []
    # The caller's own line handler still sees every line.
    assert seen == [line.encode() for line in lines]


def test_claude_cli_run_warns_when_the_run_started_more_than_granted(runtime_plugin, monkeypatch):
    result, syslog, _ = _run_with_stdout(
        runtime_plugin, monkeypatch, [*_HOOK_LINES, _REAL_INIT], "Read"
    )
    assert result["tool_limits"]["tools_enforced"] is False
    assert result["tool_limits"]["extra"] == ["Bash", "Edit", "WebFetch", "Write"]
    assert len(syslog.warnings) == 1
    source, message = syslog.warnings[0]
    assert source == "agent-runtime"
    assert "Bash, Edit, WebFetch, Write" in message


def test_claude_cli_run_without_an_init_event_says_unobserved(runtime_plugin, monkeypatch):
    result, syslog, _ = _run_with_stdout(
        runtime_plugin, monkeypatch, ['{"type":"result","subtype":"success"}'], "Read"
    )
    assert result["tool_limits"] == {"observed": False}
    assert syslog.warnings == []


def test_a_name_is_granted_only_by_itself_not_by_a_longer_name():
    report = tool_limit_report(_init(["Edit", "NotebookEdit"]), "NotebookEdit")
    assert report["extra"] == ["Edit"]
    report = tool_limit_report(_init(["mcp__emptyos__search_delete"]), "mcp__emptyos__search")
    assert report["extra"] == ["mcp__emptyos__search_delete"]


def test_a_list_grant_reads_like_its_comma_form():
    # rooms passes a participant's allowed_tools through as JSON, a list included.
    report = tool_limit_report(_init(["Read", "Bash"]), ["Read", "mcp__x__y"])
    assert report["extra"] == ["Bash"]


def test_claude_cli_run_logs_a_granted_tool_that_did_not_start(runtime_plugin, monkeypatch):
    lines = [*_HOOK_LINES, '{"type":"system","subtype":"init","tools":["Read","Task"]}']
    result, syslog, _ = _run_with_stdout(runtime_plugin, monkeypatch, lines, "WebFetch,Read,Task")
    assert result["tool_limits"]["missing"] == ["WebFetch"]
    assert len(syslog.warnings) == 1
    assert "did not start: WebFetch" in syslog.warnings[0][1]


def test_a_report_failure_never_costs_the_caller_a_line(runtime_plugin, monkeypatch):
    mod = sys.modules[type(runtime_plugin).__module__]

    def boom(*_a, **_k):
        raise RuntimeError("report failed")

    monkeypatch.setattr(mod, "tool_limit_report", boom)
    lines = [*_HOOK_LINES, _REAL_INIT]
    result, _, seen = _run_with_stdout(runtime_plugin, monkeypatch, lines, "Read")
    assert seen == [line.encode() for line in lines]
    assert result["tool_limits"] == {"observed": False}


def test_mcp_resource_helpers_ride_with_an_mcp_grant_only():
    started = ["Read", "ListMcpResourcesTool", "ReadMcpResourceTool"]
    assert tool_limit_report(_init(started), "Read,mcp__emptyos__search")["extra"] == []
    assert tool_limit_report(_init(started), "Read")["extra"] == [
        "ListMcpResourcesTool",
        "ReadMcpResourceTool",
    ]


def test_a_server_level_mcp_grant_covers_that_server_only():
    started = ["mcp__emptyos__search", "mcp__gmail__send"]
    report = tool_limit_report(_init(started), "mcp__emptyos")
    assert report["extra"] == ["mcp__gmail__send"]
    # A server whose name merely starts the same way is a different server.
    report = tool_limit_report(_init(["mcp__emptyos2__x"]), "mcp__emptyos")
    assert report["extra"] == ["mcp__emptyos2__x"]

