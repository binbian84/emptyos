"""``agent:done`` carries the whole turn's usage, every tool round included.

Behavioural: drives the real ``run_turn`` with a scripted provider. Before
2026-10-12 ``agent:done`` carried only the LAST round-trip's ``turn.usage``,
so every consumer — the agent page / portal / ``eos chat`` footers, cockpit's
eos-agent sessions, model-bench's eos runs — under-counted a tool-using turn
by every round but the last. Pure: no daemon, no LLM.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from emptyos.capabilities.providers._tool_capable import AgentTurn, TextBlock, ToolUse, ToolUseBlock
from emptyos.sdk.agent_loop import (
    AgentSession,
    add_usage,
    error_was_reported,
    run_native_turn,
    run_turn,
)


class _Events:
    def __init__(self):
        self.seen: list[tuple[str, dict]] = []
        self.arrived: dict[str, asyncio.Event] = {}

    async def emit(self, etype, data, source="agent"):
        self.seen.append((etype, dict(data)))
        self.arrival(etype).set()

    def arrival(self, etype) -> asyncio.Event:
        return self.arrived.setdefault(etype, asyncio.Event())


class _ScriptedProvider:
    name = "scripted"
    model = "scripted-model"
    kind = "openai"

    def __init__(self, turns):
        self._turns = list(turns)

    async def execute_tools(self, *, messages, system, tools, temperature):
        return self._turns.pop(0)


def _tool_round(usage):
    tu = ToolUse(id="t1", name="Nope", input={})  # unregistered: answered with an error result
    return AgentTurn(assistant_blocks=[ToolUseBlock(id="t1", name="Nope", input={})],
                     tool_uses=[tu], stop_reason="tool_use", usage=usage)


def _final(usage):
    return AgentTurn(assistant_blocks=[TextBlock(text="done")], stop_reason="end_turn", usage=usage)


async def _run(turns, flags=None, max_iters=None):
    events = _Events()
    sess = AgentSession(id="s", messages=[], provider_kind="openai")
    cfg = dict(flags or {})
    app = SimpleNamespace(id="agent", kernel=SimpleNamespace(
        config=SimpleNamespace(get=lambda k, d=None: cfg.get(k, d))))
    kw = {"max_iters": max_iters} if max_iters else {}
    await run_turn(session=sess, user_text="go", provider=_ScriptedProvider(turns), tools={},
                   tool_consent=None, events=events, app_ref=app, **kw)
    return events.seen


async def _done_usage(turns, flags=None):
    (done,) = [d for t, d in await _run(turns, flags) if t == "agent:done"]
    return done["usage"]


@pytest.mark.asyncio
async def test_done_carries_every_round_of_the_turn():
    u = await _done_usage([
        _tool_round({"model": "m1", "prompt_tokens": 1000, "completion_tokens": 50,
                     "cached_tokens": 800, "cost": 0.01}),
        _tool_round({"model": "m1", "prompt_tokens": 1200, "completion_tokens": 40,
                     "cached_tokens": 1000, "cost": 0.02}),
        _final({"model": "m2", "prompt_tokens": 1300, "completion_tokens": 9,
                "cached_tokens": 1200, "cost": 0.03}),
    ])
    assert (u["prompt_tokens"], u["completion_tokens"], u["cached_tokens"]) == (3500, 99, 3000)
    assert u["cost"] == pytest.approx(0.06)
    assert (u["model"], u["rounds"]) == ("m2", 3)


@pytest.mark.asyncio
async def test_a_turn_with_no_tool_round_is_its_one_round():
    u = await _done_usage([_final({"input_tokens": 5, "output_tokens": 7})])
    assert (u["input_tokens"], u["output_tokens"], u["rounds"]) == (5, 7, 1)


@pytest.mark.asyncio
async def test_a_gate_nudged_round_is_part_of_the_turn():
    """The no-action gate answers an empty finish with a nudge and another
    paid round; that round's usage belongs to the turn too."""
    empty = AgentTurn(assistant_blocks=[], stop_reason="end_turn",
                      usage={"prompt_tokens": 100, "completion_tokens": 1})
    u = await _done_usage([empty, _final({"prompt_tokens": 150, "completion_tokens": 20})],
                          flags={"apps.agent.feature.no-action-gate.enabled": True})
    assert (u["prompt_tokens"], u["completion_tokens"], u["rounds"]) == (250, 21, 2)


@pytest.mark.asyncio
async def test_a_turn_that_runs_out_of_iterations_still_reports_its_usage():
    """No agent:done follows max_iters, so the usage rides on that event."""
    seen = await _run([_tool_round({"input_tokens": 10}), _tool_round({"input_tokens": 20})],
                      max_iters=2)
    assert not [d for t, d in seen if t == "agent:done"]
    (mi,) = [d for t, d in seen if t == "agent:max_iters"]
    assert (mi["usage"]["input_tokens"], mi["usage"]["rounds"]) == (30, 2)


class _FailsSecond(_ScriptedProvider):
    async def execute_tools(self, *, messages, system, tools, temperature):
        if self._turns:
            return self._turns.pop(0)
        raise RuntimeError("provider went away")


@pytest.mark.asyncio
async def test_a_turn_that_fails_reports_the_rounds_it_paid_for():
    events = _Events()
    sess = AgentSession(id="s", messages=[], provider_kind="openai")
    app = SimpleNamespace(id="agent", kernel=SimpleNamespace(
        config=SimpleNamespace(get=lambda k, d=None: d)))
    with pytest.raises(RuntimeError) as raised:
        await run_turn(session=sess, user_text="go", tools={}, tool_consent=None,
                       provider=_FailsSecond([_tool_round({"input_tokens": 10})]),
                       events=events, app_ref=app)
    (err,) = [d for t, d in events.seen if t == "agent:error"]
    assert error_was_reported(raised.value)  # so the app does not send it again
    assert (err["usage"]["input_tokens"], err["usage"]["rounds"]) == (10, 1)


@pytest.mark.asyncio
async def test_a_cancelled_turn_reports_the_rounds_it_paid_for():
    events = _Events()
    sess = AgentSession(id="s", messages=[], provider_kind="openai")

    class _CancelsAfterFirst(_ScriptedProvider):
        async def execute_tools(self, **kw):
            sess.cancel_event.set()  # the user pressed stop while this call ran
            return await super().execute_tools(**kw)

    app = SimpleNamespace(id="agent", kernel=SimpleNamespace(
        config=SimpleNamespace(get=lambda k, d=None: d)))
    with pytest.raises(asyncio.CancelledError):
        await run_turn(session=sess, user_text="go", tools={}, tool_consent=None,
                       provider=_CancelsAfterFirst([_tool_round({"input_tokens": 7})]),
                       events=events, app_ref=app)
    (cancelled,) = [d for t, d in events.seen if t == "agent:cancelled"]
    assert (cancelled["usage"]["input_tokens"], cancelled["usage"]["rounds"]) == (7, 1)


@pytest.mark.asyncio
async def test_a_turn_cancelled_between_rounds_reports_the_rounds_it_paid_for():
    """Stop pressed during a round that called no tool: the loop notices at the
    top of the next round, the other place it can stop."""
    events = _Events()
    sess = AgentSession(id="s", messages=[], provider_kind="openai")
    empty = AgentTurn(assistant_blocks=[], stop_reason="end_turn", usage={"input_tokens": 9})

    class _CancelsDuringEmptyRound(_ScriptedProvider):
        async def execute_tools(self, **kw):
            sess.cancel_event.set()
            return await super().execute_tools(**kw)

    cfg = {"apps.agent.feature.no-action-gate.enabled": True}  # nudges, so a next round starts
    app = SimpleNamespace(id="agent", kernel=SimpleNamespace(
        config=SimpleNamespace(get=lambda k, d=None: cfg.get(k, d))))
    with pytest.raises(asyncio.CancelledError):
        await run_turn(session=sess, user_text="go", tools={}, tool_consent=None,
                       provider=_CancelsDuringEmptyRound([empty, _final({})]),
                       events=events, app_ref=app)
    (cancelled,) = [d for t, d in events.seen if t == "agent:cancelled"]
    assert (cancelled["usage"]["input_tokens"], cancelled["usage"]["rounds"]) == (9, 1)


@pytest.mark.asyncio
async def test_a_cancelled_native_turn_reports_the_usage_it_was_sent():
    from emptyos.capabilities.providers._tool_capable import NativelyAgenticProvider

    events = _Events()
    sess = AgentSession(id="s", messages=[], provider_kind="native")

    class _Native(NativelyAgenticProvider):
        name = "native-double"

        async def execute(self, *a, **k):
            return ""

        async def execute_stream(self, **kw):
            yield {"usage": {"input_tokens": 40}, "done": False}
            sess.cancel_event.set()  # stop pressed while the CLI was still running
            yield {"text": "more", "done": False}

    with pytest.raises(asyncio.CancelledError):
        await run_native_turn(session=sess, user_text="go", provider=_Native(), events=events)
    (cancelled,) = [d for t, d in events.seen if t == "agent:cancelled"]
    assert cancelled["usage"] == {"input_tokens": 40}


def _app():
    return SimpleNamespace(id="agent", kernel=SimpleNamespace(
        config=SimpleNamespace(get=lambda k, d=None: d)))


class _HangsAfter(_ScriptedProvider):
    """Answers its scripted rounds, then never returns: the task is cancelled
    while this call runs, as Ctrl+C in ``eos chat`` or a turn timeout does."""

    async def execute_tools(self, **kw):
        if self._turns:
            return self._turns.pop(0)
        await asyncio.Event().wait()


@pytest.mark.asyncio
async def test_a_cancelled_task_reports_the_rounds_it_paid_for():
    events = _Events()
    sess = AgentSession(id="s", messages=[], provider_kind="openai")
    task = asyncio.create_task(run_turn(
        session=sess, user_text="go", tools={}, tool_consent=None, events=events,
        provider=_HangsAfter([_tool_round({"input_tokens": 11, "cost": 0.5})]), app_ref=_app()))
    await events.arrival("agent:tool_result").wait()
    for _ in range(5):
        await asyncio.sleep(0)  # into the second, never-ending provider call
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    (cancelled,) = [d for t, d in events.seen if t == "agent:cancelled"]
    assert (cancelled["usage"]["input_tokens"], cancelled["usage"]["rounds"]) == (11, 1)
    assert cancelled["usage"]["cost"] == pytest.approx(0.5)


class _CancelsDone(_Events):
    async def emit(self, etype, data, source="agent"):
        await super().emit(etype, data, source)
        if etype == "agent:done":
            raise asyncio.CancelledError()  # the stop lands while done is being sent


@pytest.mark.asyncio
async def test_a_cancel_after_the_turn_ended_is_not_a_second_ending():
    events = _CancelsDone()
    sess = AgentSession(id="s", messages=[], provider_kind="openai")
    with pytest.raises(asyncio.CancelledError):
        await run_turn(session=sess, user_text="go", tools={}, tool_consent=None,
                       provider=_ScriptedProvider([_final({"input_tokens": 3})]),
                       events=events, app_ref=_app())
    assert [t for t, _ in events.seen if t in ("agent:done", "agent:cancelled")] == ["agent:done"]


class _CancelsOn(_Events):
    def __init__(self, on):
        super().__init__()
        self.on = on

    async def emit(self, etype, data, source="agent"):
        await super().emit(etype, data, source)
        if etype == self.on:
            raise asyncio.CancelledError()  # the stop lands while this ending is sent


def _endings(events):
    ends = ("agent:done", "agent:max_iters", "agent:error", "agent:cancelled")
    return [t for t, _ in events.seen if t in ends]


@pytest.mark.asyncio
async def test_a_cancel_while_max_iters_is_sent_is_not_a_second_ending():
    events = _CancelsOn("agent:max_iters")
    sess = AgentSession(id="s", messages=[], provider_kind="openai")
    with pytest.raises(asyncio.CancelledError):
        await run_turn(session=sess, user_text="go", tools={}, tool_consent=None,
                       provider=_ScriptedProvider([_tool_round({"input_tokens": 3})]),
                       events=events, app_ref=_app(), max_iters=1)
    assert _endings(events) == ["agent:max_iters"]


@pytest.mark.asyncio
async def test_a_cancel_while_the_error_is_sent_is_not_a_second_ending():
    events = _CancelsOn("agent:error")
    sess = AgentSession(id="s", messages=[], provider_kind="openai")
    with pytest.raises(asyncio.CancelledError):
        await run_turn(session=sess, user_text="go", tools={}, tool_consent=None,
                       provider=_FailsSecond([_tool_round({"input_tokens": 3})]),
                       events=events, app_ref=_app())
    assert _endings(events) == ["agent:error"]


@pytest.mark.asyncio
async def test_a_failure_outside_the_provider_call_reports_what_was_paid():
    """A tool's own permission check raising on the model's malformed input
    used to end the turn with no event at all."""
    def _permission_for(inp):
        return inp.get("command")  # the model sent a string, not an object

    tool = SimpleNamespace(permission_for=_permission_for, permission="ask",
                           to_wire=lambda kind: {"name": "Bash"})
    tu = ToolUse(id="t1", name="Bash", input="ls")
    bad = AgentTurn(assistant_blocks=[ToolUseBlock(id="t1", name="Bash", input={})],
                    tool_uses=[tu], stop_reason="tool_use", usage={"input_tokens": 13})
    events = _Events()
    sess = AgentSession(id="s", messages=[], provider_kind="openai")
    with pytest.raises(AttributeError) as raised:
        await run_turn(session=sess, user_text="go", tools={"Bash": tool}, tool_consent=None,
                       provider=_ScriptedProvider([bad]), events=events, app_ref=_app())
    assert error_was_reported(raised.value)
    (err,) = [d for t, d in events.seen if t == "agent:error"]
    assert (err["type"], err["usage"]["input_tokens"], err["usage"]["rounds"]) == (
        "AttributeError", 13, 1)
    assert _endings(events) == ["agent:error"]


@pytest.mark.asyncio
async def test_a_cancelled_native_task_reports_the_usage_it_was_sent():
    from emptyos.capabilities.providers._tool_capable import NativelyAgenticProvider

    events = _Events()
    sess = AgentSession(id="s", messages=[], provider_kind="native")

    class _Native(NativelyAgenticProvider):
        name = "native-double"

        async def execute(self, *a, **k):
            return ""

        async def execute_stream(self, **kw):
            yield {"usage": {"input_tokens": 25}, "done": False}
            await asyncio.Event().wait()  # the CLI is still running
            yield {"text": "never", "done": False}

    task = asyncio.create_task(
        run_native_turn(session=sess, user_text="go", provider=_Native(), events=events))
    await events.arrival("agent:usage").wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    (cancelled,) = [d for t, d in events.seen if t == "agent:cancelled"]
    assert cancelled["usage"] == {"input_tokens": 25}


def test_add_usage_sums_numbers_and_keeps_the_latest_label():
    t = add_usage({}, {"model": "a", "input_tokens": 3, "cost": 0.5})
    t = add_usage(t, None)  # a round with no usage changes nothing
    t = add_usage(t, {"model": "b", "input_tokens": 4, "output_tokens": 1})
    assert t == {"model": "b", "input_tokens": 7, "cost": 0.5, "output_tokens": 1, "rounds": 2}


def test_add_usage_does_not_sum_a_flag_or_change_its_input():
    first = {"input_tokens": 1}
    t = add_usage(first, {"input_tokens": 2, "native": True})
    assert t["native"] is True and t["input_tokens"] == 3
    assert first == {"input_tokens": 1}


@pytest.mark.asyncio
async def test_a_failed_native_turn_marks_its_error_reported():
    from emptyos.capabilities.providers._tool_capable import NativelyAgenticProvider

    class _Native(NativelyAgenticProvider):
        name = "native-double"

        async def execute(self, *a, **k):
            return ""

        async def execute_stream(self, **kw):
            yield {"usage": {"input_tokens": 5}, "done": False}
            raise RuntimeError("cli died")

    events = _Events()
    sess = AgentSession(id="s", messages=[], provider_kind="native")
    with pytest.raises(RuntimeError) as raised:
        await run_native_turn(session=sess, user_text="go", provider=_Native(), events=events)
    (err,) = [d for t, d in events.seen if t == "agent:error"]
    assert err["usage"] == {"input_tokens": 5}
    assert error_was_reported(raised.value)


def test_an_unreported_error_is_not_marked():
    assert not error_was_reported(RuntimeError("before the loop"))
