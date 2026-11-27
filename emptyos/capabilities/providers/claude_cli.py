"""Claude CLI provider — uses Claude Code CLI (free with Max subscription).

Calls the `claude` command as a subprocess. Same interface as any provider.
Apps call self.think() and don't know it's a subprocess underneath.

Features absorbed from AI Phone Agent:
- stream-json output format for tool-use status events
- Global lock (CLI can only handle one call at a time)
- Per-line idle timeout + absolute max timeout
- Tool status formatting (Reading file.md, Searching for '...')
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
import time

from emptyos.capabilities.providers._tool_capable import NativelyAgenticProvider
from emptyos.claude_argv import (
    init_event,
    spawn_settings,
    tool_limit_args,
    tool_limit_report,
    tool_limit_summary,
)

# Semaphore — Claude CLI can only handle one concurrent call
_claude_sem = asyncio.Semaphore(1)

# A think call is a text answer, not a coding session, but a bare `claude -p`
# loads every hook in the operator's user settings and plugins. Measured
# 2026-09-30: security-guidance's Stop hook reviews the git diff of the cwd (the
# vault is a repo), and when it flags something the model's final message
# becomes a reply to the flag, so the caller gets an unrelated answer (2 of 58
# Telegram-bridge eval turns). The fleet hooks also posted an agent-fleet
# session to :9000 per think. `disableAllHooks` drops user and plugin hooks
# alike (hook events measured: 2/3/4 on SessionStart/UserPromptSubmit/Stop
# without it, 0 with it) and leaves the rest of user settings and the OAuth
# login alone. `--bare` also skips hooks but never reads the OAuth login, so a
# think would fail without an API key or bill one with it.
_HOOKLESS_SETTINGS = spawn_settings(disable_hooks=True)

# Substrings that identify a Claude usage/rate-limit response. These appear in
# stdout (not stderr) on a Max-plan limit hit, sometimes with exit code 0 — so
# we can't rely on returncode alone to decide "this isn't a real answer".
_LIMIT_MARKERS = (
    "hit your limit",
    "usage limit",
    "rate limit",
    "· resets ",
    "resets at ",
    "5-hour limit",
    "weekly limit",
    "quota exceeded",
    "credit balance",
)


def _parse_json_result(raw: str) -> tuple[str, dict | None, str]:
    """``claude -p --output-format json`` stdout → (answer text, usage, error).

    The JSON result carries the answer in ``result`` plus the call's token
    usage and ``total_cost_usd``. The cost is what the tokens would cost on
    the API — a subscription call costs nothing per call — so it travels as
    ``api_equiv_cost`` and billing never counts it as spend. An error result
    (``is_error``, e.g. subtype ``error_max_turns``) has no ``result`` and
    returns its reason as ``error``, never the raw JSON as an answer
    (measured 2026-10-11 with ``--max-turns 1``: exit 1, ``is_error: true``,
    ``errors: ["Reached maximum number of turns (1)"]``). Anything that is
    not a result object (an older CLI, a plain-text limit message) passes
    through unchanged as the answer with no usage.
    """
    try:
        obj = json.loads(raw)
    except ValueError:
        return raw, None, ""
    if not isinstance(obj, dict) or ("result" not in obj and obj.get("type") != "result"):
        return raw, None, ""
    text = str(obj.get("result") or "").strip()
    error = ""
    if obj.get("is_error") or "result" not in obj:
        errs = obj.get("errors") if isinstance(obj.get("errors"), list) else []
        error = "; ".join(str(e) for e in errs) or text or str(obj.get("subtype") or "error")
    u = obj.get("usage") if isinstance(obj.get("usage"), dict) else {}
    usage = {k: u[k] for k in ("input_tokens", "output_tokens", "cache_creation_input_tokens",
                               "cache_read_input_tokens") if isinstance(u.get(k), int)}
    if isinstance(obj.get("total_cost_usd"), (int, float)):
        usage["api_equiv_cost"] = float(obj["total_cost_usd"])
    models = obj.get("modelUsage")
    if isinstance(models, dict) and models:
        # The model that did the work: the one with the largest cost. A
        # helper model (a cheap one used for a side task) may come first.
        def _cost(m):
            v = models[m].get("costUSD") if isinstance(models[m], dict) else None
            return v if isinstance(v, (int, float)) else 0

        usage["model"] = max(models, key=_cost)
    return text, (usage or None), error


def _looks_like_limit_error(text: str) -> bool:
    if not text:
        return False
    low = text.lower()
    return any(m in low for m in _LIMIT_MARKERS)


def _extract_images_to_temp(messages: list[dict]) -> tuple[list[dict], str | None]:
    """Walk OpenAI-style messages, extract `image_url` content blocks to temp
    PNG files, replace each block with a Read-tool directive embedded in the
    message text. Returns `(cleaned_messages, tempdir_or_None)`.

    Why this exists: claude-cli is a stdio wrapper around a CLI binary, not a
    structured API client — it can't transmit base64 image_url blocks. But
    Claude Code's Read tool CAN read PNG/JPG files from disk and pass them
    to the model as multimodal content. So the trick is:
      1. Decode each base64 image to a temp PNG.
      2. Replace the block with text that tells Claude to Read the file.
      3. After the subprocess returns, remove the temp dir.

    `cleaned_messages` always has string `content` (block lists are
    flattened to text + Read directives), so `_messages_to_prompt` works
    unchanged on the result.

    `tempdir_or_None` is None when no images were found — caller skips the
    cleanup branch.
    """
    if not messages:
        return messages, None
    import base64
    import os
    import tempfile

    tempdir: str | None = None
    cleaned: list[dict] = []
    for m in messages:
        content = m.get("content")
        if not isinstance(content, list):
            # Already string content — nothing to extract.
            cleaned.append(m)
            continue
        text_parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                text_parts.append(block)
            elif isinstance(block, dict) and block.get("type") == "text":
                text_parts.append(str(block.get("text", "")))
            elif isinstance(block, dict) and block.get("type") == "image_url":
                url = (block.get("image_url") or {}).get("url", "")
                if not url.startswith("data:image/"):
                    # http(s) URLs aren't fetched here — would need a network
                    # round-trip; the robot-modeller critic always uses data URLs.
                    continue
                comma = url.find(",")
                if comma < 0 or ";base64" not in url[5:comma]:
                    continue
                try:
                    raw = base64.b64decode(url[comma + 1:], validate=True)
                except Exception:
                    continue
                if tempdir is None:
                    tempdir = tempfile.mkdtemp(prefix="claude-cli-img-")
                mime = url[5:comma].split(";", 1)[0].strip()
                ext = ".png" if mime.endswith("png") else (".jpg" if "jp" in mime else ".bin")
                # File names are positional so the model sees them in the
                # same order the caller appended them — useful when multiple
                # images are paired with multiple text blocks.
                fname = os.path.join(tempdir, f"img-{len([n for n in os.listdir(tempdir)]):02d}{ext}")
                with open(fname, "wb") as f:
                    f.write(raw)
                text_parts.append(
                    f"\n[Use the Read tool to view this image, then "
                    f"reason about it: {fname}]\n"
                )
            # Unknown block types are dropped silently.
        cleaned.append({**m, "content": "".join(text_parts)})
    return cleaned, tempdir


def _cleanup_image_tempdir(tempdir: str | None) -> None:
    """Best-effort temp-dir removal. Never raises — cleanup failures are
    never worth bubbling past the caller's actual work."""
    if not tempdir:
        return
    import shutil
    shutil.rmtree(tempdir, ignore_errors=True)


def _messages_to_prompt(messages: list[dict], prompt: str = "") -> str:
    """Flatten a chat messages array into a single prompt the CLI can accept.

    The last message (if role=user) becomes the live question; everything
    before it is a labeled transcript so the model has turn context.
    """
    if not messages:
        return prompt
    msgs = list(messages)
    # Find last user message — that's the live question
    last_user_idx = None
    for i in range(len(msgs) - 1, -1, -1):
        if msgs[i].get("role") == "user":
            last_user_idx = i
            break
    history = msgs[:last_user_idx] if last_user_idx is not None else msgs
    current = msgs[last_user_idx].get("content", "") if last_user_idx is not None else prompt

    lines = []
    if history:
        lines.append("[Prior conversation]")
        for m in history:
            role = m.get("role", "")
            content = m.get("content", "")
            if not content:
                continue
            label = {"user": "User", "assistant": "Assistant", "system": "System"}.get(
                role, role.title()
            )
            lines.append(f"{label}: {content}")
        lines.append("")
        lines.append("[Current message]")
    lines.append(current)
    return "\n".join(lines)


# Windows CreateProcess caps the command line at ~32767 chars. Stay well under
# so `--append-system-prompt` + other args + prompt still fit; above the cap,
# we pipe the prompt through stdin instead. Applied on every platform because
# Linux limits are much higher and the stdin path is uniformly safe.
_ARG_LIMIT_BYTES = 28000


def _plan_prompt_channel(prompt: str, system: str, other_args_bytes: int) -> tuple[bool, str, str]:
    """Decide whether to pass the prompt as a CLI arg or via stdin.

    Returns (use_stdin, effective_prompt, effective_system).
    If system alone still pushes total over the limit, fold it into the prompt
    body and drop `--append-system-prompt` (system is returned as "").
    """
    prompt_b = len(prompt.encode("utf-8", errors="replace"))
    system_b = len(system.encode("utf-8", errors="replace"))

    # Fits entirely on the command line
    if other_args_bytes + system_b + prompt_b < _ARG_LIMIT_BYTES:
        return (False, prompt, system)

    # Prompt via stdin; if system still fits as a CLI arg, keep it there
    if other_args_bytes + system_b < _ARG_LIMIT_BYTES:
        return (True, prompt, system)

    # System prompt itself is too big — fold into prompt body
    folded = f"[System]\n{system}\n\n[User]\n{prompt}" if system else prompt
    return (True, folded, "")


def _call_timeout(requested, default: int, ceiling: int) -> int:
    """Per-call timeout for `execute`: a caller's `timeout_s`, capped at the
    provider's absolute max, else the configured default.

    The configured default is the think chain's global timeout (30 s here),
    which is right for a one-shot answer and fatal for a tool-using run: an
    agent that searches the web needs minutes, and at 30 s it is killed and
    the chain falls through to a provider with no web tools, which then makes
    its answer up (Job Scout, every night until 2026-09-28).
    """
    try:
        # A bool is an int in Python; True would silently mean a 1 s budget.
        seconds = 0 if isinstance(requested, bool) else int(requested or 0)
    except (TypeError, ValueError):
        seconds = 0
    return min(seconds, ceiling) if seconds > 0 else default


def _format_tool_status(tool_name: str, tool_input: dict) -> str:
    """Format a tool call into a human-readable status line."""
    if tool_name == "Read":
        path = tool_input.get("file_path", "")
        return f"Reading {path.split('/')[-1]}" if path else "Reading file"
    elif tool_name == "Edit":
        path = tool_input.get("file_path", "")
        return f"Editing {path.split('/')[-1]}" if path else "Editing file"
    elif tool_name == "Write":
        path = tool_input.get("file_path", "")
        return f"Writing {path.split('/')[-1]}" if path else "Writing file"
    elif tool_name == "Grep":
        return f"Searching for '{tool_input.get('pattern', '')[:30]}'"
    elif tool_name == "Glob":
        return f"Finding files: {tool_input.get('pattern', '')[:30]}"
    elif tool_name == "Bash":
        return f"Running: {tool_input.get('command', '')[:40]}"
    elif tool_name == "WebSearch":
        return f"Searching web: {tool_input.get('query', '')[:30]}"
    elif tool_name == "WebFetch":
        return f"Fetching: {tool_input.get('url', '')[:40]}"
    else:
        return f"Using {tool_name}"


class ClaudeCLIThinkProvider(NativelyAgenticProvider):
    """Think via Claude Code CLI subprocess — runs its own agent loop internally.

    Tagged `NativelyAgenticProvider`: the agent app delegates the whole turn to
    this provider's `execute_stream()` rather than driving a tool-use loop. The
    CLI uses its own built-in tools (Read, Grep, Glob, WebSearch, WebFetch),
    confined to that list by ``--tools`` + ``--strict-mcp-config``
    (``emptyos/claude_argv.py``). EmptyOS-level tool_consent does not apply.
    """

    name = "claude-cli"
    capacity = 1  # only one concurrent call

    @property
    def native_tool_summary(self) -> str:
        base = "Claude's built-in Read/Grep/Glob/WebSearch/WebFetch"
        if self.mcp_enabled:
            return base + " + EmptyOS MCP (Bash/Write/Edit/CallApp/VaultQuery/TaskList/Fetch)"
        return base

    # Tools Claude is allowed to use (built-in)
    ALLOWED_TOOLS = "Read,Grep,Glob,WebSearch,WebFetch"

    # MCP tools added when bridge is enabled (namespaced by MCP server name)
    MCP_SERVER_NAME = "emptyos"
    MCP_BRIDGE_TOOLS = ["Bash", "Write", "Edit", "CallApp", "VaultQuery", "TaskList", "Fetch"]

    # The CLI runs locally but delegates inference to Anthropic's API, so
    # from a data-egress standpoint this is a cloud provider.
    @property
    def is_cloud(self) -> bool:
        return True

    # Billed to a subscription, not per call: the monthly spend cap
    # (emptyos/capabilities/spend_cap.py) does not count or block it.
    metered = False

    # Auth is the local CLI's own session (typically a Max subscription) —
    # no API key passes through EmptyOS. Distinct from api-key/byok cloud.
    @property
    def auth_mode(self) -> str:
        return "login"

    def __init__(
        self,
        model: str = "",
        max_tokens: int = 4096,
        timeout: int = 0,
        cwd: str = "",
        effort: str = "low",
        mcp_enabled: bool = False,
        mcp_port: int = 9000,
        deny_paths: list[str] | None = None,
    ):
        self.model = model
        self.max_tokens = max_tokens
        self.timeout = timeout or 300  # per-line idle timeout (5 min)
        self.max_timeout = 900  # absolute max (15 min)
        self.cwd = cwd or ""  # working directory (vault path)
        self.effort = effort  # low, medium, high, max
        self.mcp_enabled = mcp_enabled  # bridge EmptyOS tools via MCP
        self.mcp_port = mcp_port  # EmptyOS daemon port for MCP proxy
        self._claude_path: str | None = None
        self._mcp_config_path: str | None = None  # path to temp mcp-config.json
        # Hooks off (see _HOOKLESS_SETTINGS) plus files the spawned agent may
        # never read or edit: the machine config, which holds the login token.
        self._settings = spawn_settings(disable_hooks=True, deny_paths=deny_paths or ())

    async def available(self) -> bool:
        if self._claude_path is None:
            self._claude_path = shutil.which("claude") or ""
        return bool(self._claude_path)

    async def health(self) -> dict:
        if self._claude_path is None:
            self._claude_path = shutil.which("claude") or ""
        if not self._claude_path:
            return {
                "available": False,
                "reason": "`claude` CLI not on PATH",
                "recovery": {
                    "kind": "service",
                    "id": "claude-cli",
                    "url": "",
                    "hint": "Install Claude Code CLI (https://claude.com/claude-code) and ensure `claude` is on PATH",
                },
            }
        return {"available": True, "reason": None, "recovery": None}

    def _mcp_args(self) -> list[str]:
        """Return extra CLI args for the MCP bridge, or [] if disabled/unavailable.

        Writes a temp mcp-config.json pointing to emptyos.mcp_server (stdio).
        The config is cached per provider instance; a new file is written on
        first call or if the port changed.
        """
        if not self.mcp_enabled:
            return []
        if self._mcp_config_path is None:
            config = {
                "mcpServers": {
                    self.MCP_SERVER_NAME: {
                        "command": sys.executable,
                        "args": ["-m", "emptyos.mcp_server"],
                        "env": {"EMPTYOS_PORT": str(self.mcp_port)},
                    }
                }
            }
            try:
                fd, path = tempfile.mkstemp(prefix="eos-mcp-", suffix=".json")
                with os.fdopen(fd, "w") as f:
                    json.dump(config, f)
                self._mcp_config_path = path
            except Exception:
                return []  # silently skip MCP on config write failure

        mcp_tool_names = ",".join(
            f"mcp__{self.MCP_SERVER_NAME}__{t}" for t in self.MCP_BRIDGE_TOOLS
        )
        allowed = f"{self.ALLOWED_TOOLS},{mcp_tool_names}"
        return ["--mcp-config", self._mcp_config_path, "--allowedTools", allowed]

    async def execute(
        self, *, prompt: str = "", system: str = "", messages: list[dict] | None = None, **kwargs
    ) -> str:
        if not await self.available():
            raise RuntimeError("claude CLI not found in PATH")

        # Pull any image_url blocks out of messages into temp files + Read
        # directives so the CLI (which can't transmit base64 blocks) still
        # gets multimodal grounding via the Read tool.
        cleaned_messages, img_tempdir = _extract_images_to_temp(messages) if messages else (None, None)
        effective_prompt = _messages_to_prompt(cleaned_messages, prompt) if cleaned_messages else prompt
        timeout = _call_timeout(kwargs.get("timeout_s"), self.timeout, self.max_timeout)

        # Bounded semaphore wait: if a prior call wedged and never released, the
        # acquire would block forever. wait_for raises TimeoutError so the
        # capability chain can fall through to the next provider.
        acquired = False
        proc = None
        try:
            await asyncio.wait_for(_claude_sem.acquire(), timeout=timeout)
            acquired = True
            mcp_extra = self._mcp_args()
            allowed = (
                mcp_extra[mcp_extra.index("--allowedTools") + 1]
                if "--allowedTools" in mcp_extra
                else self.ALLOWED_TOOLS
            )
            base_cmd = [
                self._claude_path,
                "-p",
                "--output-format",
                "json",
                "--no-session-persistence",
                "--settings",
                self._settings,
                "--dangerously-skip-permissions",
                # --tools + --strict-mcp-config are the limit; --allowedTools
                # alone limits nothing under skip-permissions (claude_argv.py).
                *tool_limit_args(allowed),
                "--effort",
                kwargs.get("effort", self.effort),
            ]
            if mcp_extra and "--mcp-config" in mcp_extra:
                # Right after -p, never last: --mcp-config takes several
                # values, and a prompt appended after it would be read as one.
                base_cmd[2:2] = ["--mcp-config", mcp_extra[mcp_extra.index("--mcp-config") + 1]]
            # Per-call model override. Falls back to the configured/default.
            #
            # --output-format json (since 2026-10-11, was text): the one result
            # object carries the answer plus token usage and total_cost_usd,
            # which billing records as API-equivalent cost; _parse_json_result
            # falls back to the raw stdout when it is not that object.
            #
            # NB: neither json nor text token-streams — but that is a property
            # of the FLAG, not the CLI.
            # `--output-format stream-json --include-partial-messages` does emit
            # incremental text deltas (measured 2026-07-12: 21 deltas over a
            # 3-paragraph reply). An earlier comment here asserted the CLI simply
            # "cannot token-stream" and that the model was therefore the only
            # latency lever; both were wrong, and that steered the voice loop into
            # optimizations that could never pay off.
            #
            # The real lever is that a one-shot `-p` spawn costs ~12-15s wall on a
            # TRIVIAL prompt (process startup, not model time, and unchanged by
            # --effort). So claude-cli is unsuited to any latency-sensitive path
            # regardless of streaming; voice now pins openai-mini via
            # think.app.voice-assistant. Streaming here would only help surfaces
            # that already tolerate the spawn (rooms/agent), and is not wired up.
            _model = kwargs.get("model") or self.model
            if _model:
                base_cmd.extend(["--model", _model])

            other_bytes = sum(len(s.encode("utf-8", errors="replace")) + 1 for s in base_cmd)
            use_stdin, eff_prompt, eff_system = _plan_prompt_channel(
                effective_prompt, system, other_bytes
            )

            cmd = list(base_cmd)
            if not use_stdin:
                cmd.append(eff_prompt)
            if eff_system:
                cmd.extend(["--append-system-prompt", eff_system])

            env = {k: v for k, v in os.environ.items() if k != "CLAUDECODE"}
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.PIPE if use_stdin else None,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
                cwd=self.cwd or None,
            )
            stdin_data = eff_prompt.encode("utf-8") if use_stdin else None
            try:
                stdout, stderr = await asyncio.wait_for(
                    proc.communicate(input=stdin_data), timeout=timeout
                )
            except (asyncio.TimeoutError, TimeoutError, asyncio.CancelledError):
                # Reap the subprocess so it can't hold OS resources or block
                # subsequent calls indirectly. wait_for cancels the communicate()
                # coroutine but does NOT signal the child — and neither does an
                # OUTER cancellation (a caller's own wait_for, e.g. the hub's
                # per-panel budget), which arrives here as CancelledError, not
                # TimeoutError. Before 2026-09-12 that branch released the
                # semaphore and left `claude` running until its stdout pipe
                # filled, so every budget-cancelled think leaked one process.
                try:
                    proc.kill()
                    await proc.communicate()
                except Exception:
                    pass
                raise

            raw = stdout.decode("utf-8", errors="replace").strip()
            err = stderr.decode("utf-8", errors="replace").strip()
            out, usage, result_error = _parse_json_result(raw)

            if proc.returncode != 0:
                raise RuntimeError(
                    f"claude CLI failed (exit {proc.returncode}): "
                    f"{(err or result_error or out)[:200]}"
                )

            # Usage-limit response on exit 0 — treat as failure so the capability
            # chain falls through to the next provider (openai, ollama, …).
            if _looks_like_limit_error(out) and len(out) < 400:
                raise RuntimeError(f"claude CLI usage limit: {out[:200]}")
            if result_error:
                raise RuntimeError(f"claude CLI error: {result_error[:200]}")

            # Stashed only on success: a failed call falls through to another
            # provider, which would otherwise inherit this call's usage.
            if usage:
                self.last_usage = usage
            return out
        finally:
            # Only release if acquire actually succeeded — otherwise we'd be
            # releasing a semaphore the next caller is holding.
            if acquired:
                _claude_sem.release()
            _cleanup_image_tempdir(img_tempdir)

    async def execute_stream(
        self, *, prompt: str = "", system: str = "", messages: list[dict] | None = None, **kwargs
    ):
        """Stream from Claude CLI — text mode for reliability, with tool events.

        Yields:
          {"text": str, "done": bool} — text content chunks
          {"tool_status": str, "tool": str} — tool-use status events (stream-json only)
        """
        if not await self.available():
            raise RuntimeError("claude CLI not found in PATH")

        # Mirror execute(): pull image_url blocks out of messages into temp
        # PNGs + Read directives before flattening. Cleaned up in finally.
        cleaned_messages, img_tempdir = _extract_images_to_temp(messages) if messages else (None, None)
        effective_prompt = _messages_to_prompt(cleaned_messages, prompt) if cleaned_messages else prompt

        # Bounded semaphore wait — same rationale as execute(). If acquire
        # times out, raise so the capability chain falls through.
        acquired = False
        proc = None
        try:
            await asyncio.wait_for(_claude_sem.acquire(), timeout=self.timeout)
            acquired = True
            use_stream_json = kwargs.get("stream_json", False)
            fmt = "stream-json" if use_stream_json else "text"

            mcp_extra = self._mcp_args()
            allowed = (
                mcp_extra[mcp_extra.index("--allowedTools") + 1]
                if "--allowedTools" in mcp_extra
                else self.ALLOWED_TOOLS
            )
            base_cmd = [
                self._claude_path,
                "-p",
                "--output-format",
                fmt,
                "--no-session-persistence",
                "--settings",
                self._settings,
                "--dangerously-skip-permissions",
                # --tools + --strict-mcp-config are the limit; --allowedTools
                # alone limits nothing under skip-permissions (claude_argv.py).
                *tool_limit_args(allowed),
                "--effort",
                kwargs.get("effort", self.effort),
            ]
            if mcp_extra and "--mcp-config" in mcp_extra:
                # Right after -p, never last — see execute().
                base_cmd[2:2] = ["--mcp-config", mcp_extra[mcp_extra.index("--mcp-config") + 1]]
            # stream-json requires --verbose to actually emit events; without
            # it, the CLI silently degrades to a single terminal result marker.
            if use_stream_json:
                base_cmd.append("--verbose")
            # Per-call model override — see execute(). Voice passes model="sonnet".
            _model = kwargs.get("model") or self.model
            if _model:
                base_cmd.extend(["--model", _model])

            other_bytes = sum(len(s.encode("utf-8", errors="replace")) + 1 for s in base_cmd)
            use_stdin, eff_prompt, eff_system = _plan_prompt_channel(
                effective_prompt, system, other_bytes
            )

            cmd = list(base_cmd)
            if not use_stdin:
                cmd.append(eff_prompt)
            if eff_system:
                cmd.extend(["--append-system-prompt", eff_system])

            env = {k: v for k, v in os.environ.items() if k != "CLAUDECODE"}
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.PIPE if use_stdin else None,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
                cwd=self.cwd or None,
                limit=1024 * 1024,
            )

            if use_stdin and proc.stdin is not None:
                try:
                    proc.stdin.write(eff_prompt.encode("utf-8"))
                    await proc.stdin.drain()
                    proc.stdin.close()
                except (BrokenPipeError, ConnectionResetError):
                    pass

            start_time = time.time()

            if use_stream_json:
                # stream-json mode: parse JSON events for tool status
                final_result = ""
                text_yielded = False
                limits_seen = False
                while True:
                    try:
                        raw_line = await asyncio.wait_for(
                            proc.stdout.readline(), timeout=self.timeout
                        )
                    except TimeoutError:
                        proc.kill()
                        yield {"text": f"\n[Timeout] Claude idle {self.timeout}s", "done": True}
                        return

                    if not raw_line:
                        break
                    if time.time() - start_time > self.max_timeout:
                        proc.kill()
                        yield {"text": f"\n[Timeout] {self.max_timeout}s max", "done": True}
                        return

                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line:
                        continue
                    if not limits_seen:
                        # The run's own account of the tools it started. A
                        # widened or silently dropped tool goes out as its own
                        # chunk key: a tool_status would be counted as a tool
                        # call (agent_loop, model-bench's eos+claude scoring).
                        init = init_event(line)
                        if init is not None:
                            limits_seen = True
                            problem = tool_limit_summary(tool_limit_report(init, allowed))
                            if problem:
                                yield {"limits_warning": f"Tool limits: {problem}", "done": False}
                            continue
                    try:
                        event = json.loads(line)
                        etype = event.get("type")
                        if etype == "assistant":
                            for block in event.get("message", {}).get("content", []):
                                if block.get("type") == "tool_use":
                                    yield {
                                        "tool_status": _format_tool_status(
                                            block.get("name", ""), block.get("input", {})
                                        ),
                                        "tool": block.get("name", ""),
                                        "done": False,
                                    }
                                elif block.get("type") == "text" and block.get("text"):
                                    yield {"text": block["text"], "done": False}
                                    text_yielded = True
                        elif etype == "content_block_delta":
                            delta = event.get("delta", {})
                            if delta.get("type") == "text_delta" and delta.get("text"):
                                yield {"text": delta["text"], "done": False}
                                text_yielded = True
                        elif etype == "result":
                            final_result = event.get("result", "")
                            # claude-cli's `result` event carries authoritative
                            # billing data (total_cost_usd + usage breakdown).
                            # Surface it as a usage chunk so the agent loop can
                            # forward it to the UI footer. Without this, the
                            # CLI footer shows no cost for native-mode turns.
                            result_usage = event.get("usage") or {}
                            total_cost = event.get("total_cost_usd")
                            if result_usage or total_cost is not None:
                                merged_usage = dict(result_usage)
                                if total_cost is not None:
                                    merged_usage["cost"] = total_cost
                                yield {"usage": merged_usage, "done": False}
                    except (json.JSONDecodeError, KeyError):
                        continue
                await proc.wait()
                # Check for usage-limit or non-zero exit before completing the stream
                if proc.returncode != 0 and not text_yielded:
                    stderr_data = await proc.stderr.read() if proc.stderr else b""
                    err = stderr_data.decode("utf-8", errors="replace").strip()
                    raise RuntimeError(
                        f"claude CLI failed (exit {proc.returncode}): {(err or final_result)[:200]}"
                    )
                if _looks_like_limit_error(final_result) and not text_yielded:
                    raise RuntimeError(f"claude CLI usage limit: {final_result[:200]}")
                if final_result and not text_yielded:
                    yield {"text": final_result, "done": False}
            else:
                # text mode: buffer the first output so we can detect a usage-limit
                # response (short message, maybe exit 0) BEFORE yielding it as the
                # answer. Once past the detection window, stream line-by-line.
                GUARD_BYTES = 256
                GUARD_TIMEOUT = 8.0  # seconds — if claude is thinking it'll exceed this
                buffer = ""
                guard_start = time.time()

                while True:
                    try:
                        chunk = await asyncio.wait_for(
                            proc.stdout.read(4096), timeout=GUARD_TIMEOUT
                        )
                    except TimeoutError:
                        # Real inference — drop guard, emit buffer, stream rest
                        break
                    if not chunk:
                        # Stream closed before we had enough to decide
                        break
                    buffer += chunk.decode("utf-8", errors="replace")
                    # If buffer is substantial, claude is actually answering — flush and move on
                    if len(buffer) >= GUARD_BYTES:
                        break
                    if time.time() - guard_start > GUARD_TIMEOUT:
                        break

                # At end-of-stream (short response) check for limit marker before yielding
                if proc.returncode is None:
                    # Might have just exited — let it settle
                    try:
                        await asyncio.wait_for(proc.wait(), timeout=0.5)
                    except TimeoutError:
                        pass

                if _looks_like_limit_error(buffer):
                    # Don't yield — let the capability fall back
                    raise RuntimeError(f"claude CLI usage limit: {buffer.strip()[:200]}")
                if proc.returncode is not None and proc.returncode != 0 and not buffer.strip():
                    stderr_data = await proc.stderr.read() if proc.stderr else b""
                    err = stderr_data.decode("utf-8", errors="replace").strip()
                    raise RuntimeError(f"claude CLI failed (exit {proc.returncode}): {err[:200]}")

                # Emit buffer as first output
                while "\n" in buffer:
                    line, buffer = buffer.split("\n", 1)
                    yield {"text": line + "\n", "done": False}
                if buffer:
                    yield {"text": buffer, "done": False}
                    buffer = ""

                # Continue streaming remaining output (if proc still running)
                if proc.returncode is None:
                    async for chunk in proc.stdout:
                        if time.time() - start_time > self.max_timeout:
                            proc.kill()
                            yield {"text": f"\n[Timeout] {self.max_timeout}s max", "done": True}
                            return
                        text = chunk.decode("utf-8", errors="replace")
                        buffer += text
                        while "\n" in buffer:
                            line, buffer = buffer.split("\n", 1)
                            yield {"text": line + "\n", "done": False}
                    if buffer:
                        yield {"text": buffer, "done": False}
                    await proc.wait()

                # Final returncode check — if claude exited non-zero after streaming
                # some content, we can't unsay it, but we can log for debugging.
                # Don't raise here (consumer already received content).

            yield {"text": "", "done": True}

        finally:
            # Always kill process if still running; only release lock if we
            # actually acquired it (acquire() may have timed out).
            if proc and proc.returncode is None:
                try:
                    proc.kill()
                except Exception:
                    pass
            if acquired:
                _claude_sem.release()
            _cleanup_image_tempdir(img_tempdir)
