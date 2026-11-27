"""last_provenance() names the call this request made, not a concurrent one.

think() records which provider answered, then awaits the think:executed emit
before returning. With the record kept only on the app instance, a second
request's think() on the same app could finish inside that await and
overwrite it, so the first request's chip named the other call's model (hub's
"Which app?" chooser vs its Next-move card was the case that surfaced it).

Each test here makes request A's emit wait until request B's think() has fully
finished — the exact interleaving of the bug — and then asserts what A reads.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from emptyos.sdk.base_app import BaseApp


class _Provider:
    def __init__(self, name):
        self.name, self.model, self.is_cloud = name, f"{name}-model", False
        self._current_load = 0

    async def available(self):
        return True

    async def execute(self, prompt="", **kwargs):
        return f"answer from {self.name}"


class _Chain:
    """The capability chain: the provider is named after the prompt, so each
    request's think() is answered by a provider only it uses. Prompt "FAIL"
    raises once request B is done; "dom-*" providers sit only in a domain
    subchain (the second loop of _think_with_provider)."""

    def __init__(self, events):
        self.events = events
        self.providers = [_Provider("pinned-a"), _Provider("pinned-b")]
        self._domains = {"text": [_Provider("dom-a"), _Provider("dom-b")]}

    async def execute(self, *, prompt="", **kwargs):
        if prompt == "FAIL":
            await self.events.b_done.wait()
            raise RuntimeError("provider down")
        return SimpleNamespace(value=f"answer {prompt}", provider=f"prov-{prompt}",
                               model=None, is_cloud=False, under_powered=False)


class _GatedEvents:
    """think:executed for request A waits until request B's think() is done."""

    def __init__(self):
        self.b_done = asyncio.Event()

    async def emit(self, event_type, data, source=None):
        if data.get("provider") in ("prov-A", "pinned-a", "dom-a"):
            await self.b_done.wait()


def _app() -> tuple[BaseApp, _GatedEvents]:
    events = _GatedEvents()
    chain = _Chain(events)
    app = BaseApp.__new__(BaseApp)
    app.kernel = SimpleNamespace(
        config=SimpleNamespace(cloud_locked=False),
        services=SimpleNamespace(get_optional=lambda name: None),
        capability=lambda name: chain,
        capabilities=SimpleNamespace(get=lambda name: chain),
        events=events,
    )
    app.manifest = SimpleNamespace(id="probe")
    return app, events


async def _race(app, events, *, a, b):
    """Run A and B concurrently; B finishes while A sits in its emit."""
    async def request_b():
        await asyncio.sleep(0)  # let A reach its emit first
        prov = await b()
        events.b_done.set()
        return prov

    return await asyncio.gather(a(), request_b())


def test_a_concurrent_think_cannot_overwrite_this_requests_provenance():
    app, events = _app()

    async def call(prompt):
        await app.think(prompt)
        return app.last_provenance()

    prov_a, prov_b = asyncio.run(_race(app, events, a=lambda: call("A"), b=lambda: call("B")))
    assert prov_a["provider"] == "prov-A", prov_a
    assert prov_b["provider"] == "prov-B", prov_b


def test_citations_stay_with_the_request_that_registered_them():
    app, events = _app()

    async def call(prompt, ref):
        app.cite("vault_note", ref)
        await app.think(prompt)
        return app.last_provenance()

    prov_a, prov_b = asyncio.run(_race(
        app, events, a=lambda: call("A", "a.md"), b=lambda: call("B", "b.md"),
    ))
    assert [c["ref"] for c in prov_a["citations"]] == ["a.md"], prov_a
    assert [c["ref"] for c in prov_b["citations"]] == ["b.md"], prov_b


@pytest.mark.parametrize("a_name,b_name", [
    ("pinned-a", "pinned-b"),   # the chain's own providers: first loop
    ("dom-a", "dom-b"),         # a domain subchain's providers: second loop
])
def test_a_settings_routed_think_is_scoped_to_its_request_too(a_name, b_name):
    # provider= goes through _think_with_provider, which records in two loops.
    app, events = _app()

    async def call(provider):
        await app.think("x", provider=provider)
        return app.last_provenance()

    prov_a, prov_b = asyncio.run(_race(
        app, events, a=lambda: call(a_name), b=lambda: call(b_name),
    ))
    assert prov_a["provider"] == a_name, prov_a
    assert prov_b["provider"] == b_name, prov_b


def test_citations_are_the_requests_own_even_when_its_think_fails():
    # A's think() never records a provider, so the provider falls back to the
    # app-wide record (B's); the citations A registered must not.
    app, events = _app()

    async def a():
        app.cite("vault_note", "a.md")
        try:
            await app.think("FAIL")
        except RuntimeError:
            pass
        return app.last_provenance()

    async def b():
        app.cite("vault_note", "b.md")
        await app.think("B")
        return app.last_provenance()

    prov_a, _ = asyncio.run(_race(app, events, a=a, b=b))
    assert [c["ref"] for c in prov_a["citations"]] == ["a.md"], prov_a


def test_a_child_task_cannot_leak_its_record_into_its_parent_or_siblings():
    # Children of gather() run in copies of the parent's context, which share
    # the parent's dict object: the record must be replaced, never mutated.
    app, events = _app()
    events.b_done.set()

    async def parent():
        await app.think("PARENT")

        async def sibling():
            await asyncio.sleep(0)  # read after the child has recorded
            return app.last_provenance()

        _, sib = await asyncio.gather(app.think("CHILD"), sibling())
        return sib, app.last_provenance()

    sib, mine = asyncio.run(parent())
    assert sib["provider"] == "prov-PARENT", sib
    assert mine["provider"] == "prov-PARENT", mine


def test_no_app_writes_the_shared_provider_field_directly():
    # A direct write records for the instance only, so that call's chip is
    # back to racing. Every write goes through _record_think_provider.
    root = Path(__file__).resolve().parents[1]
    direct = re.compile(r"\._last_think_provider\s*=(?!=)")
    offenders = [
        f"{path.relative_to(root)}:{n}"
        for top in ("apps", "emptyos", "plugins")
        for path in (root / top).rglob("*.py")
        if path.name != "base_app_think.py"
        for n, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1)
        if direct.search(line)
    ]
    assert offenders == [], offenders


def test_a_think_under_wait_for_is_read_back_by_its_caller():
    # company's parallel workers (and hub's catalog match) wrap think() in
    # wait_for; on 3.12+ that runs in the calling task, so the record is seen.
    app, events = _app()

    async def call(prompt):
        await asyncio.wait_for(app.think(prompt), timeout=5)
        return app.last_provenance()

    prov_a, _ = asyncio.run(_race(app, events, a=lambda: call("A"), b=lambda: call("B")))
    assert prov_a["provider"] == "prov-A", prov_a


def test_a_parent_reading_after_gather_still_gets_a_provenance():
    # Each gathered think runs in a copy of the parent's context, so the
    # parent recorded nothing itself: it falls back to the app-wide last call
    # (model-bench reads its frozen-oracle provider this way).
    app, events = _app()
    events.b_done.set()

    async def parent():
        await asyncio.gather(app.think("A"), app.think("B"))
        return app.last_provenance()

    prov = asyncio.run(parent())
    assert prov.get("provider") in ("prov-A", "prov-B"), prov


def test_no_think_yet_reads_empty():
    app, _ = _app()
    assert app.last_provenance() == {}
