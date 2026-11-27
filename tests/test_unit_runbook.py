"""Runbook — offline unit tests (``test_unit_`` prefix → runs without daemon).

Covers the pure layers: the eos-block parse/serialize round-trip, the safe
expression evaluator (incl. escape attempts), the run-state sidecar, and the
staleness rule in ``engine.block_statuses`` (driven by a fake app holding a
temp data dir). Block execution + gating run against the live daemon in
``test_sys_runbook.py``.
"""

import importlib.util
import pathlib
import sys
import tempfile
import types

import pytest

_BASE = pathlib.Path(__file__).resolve().parent.parent / "apps/public/standard/runbook"
_PKG = "rbpkg_test"


def _load_pkg():
    if _PKG in sys.modules:
        return sys.modules[_PKG]
    pkg = types.ModuleType(_PKG)
    pkg.__path__ = [str(_BASE)]
    sys.modules[_PKG] = pkg
    for name in ("shared", "calc", "runs", "blocks", "engine", "routes"):
        spec = importlib.util.spec_from_file_location(f"{_PKG}.{name}", _BASE / f"{name}.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[f"{_PKG}.{name}"] = mod
        spec.loader.exec_module(mod)
    return pkg


_load_pkg()
shared = sys.modules[f"{_PKG}.shared"]
calc = sys.modules[f"{_PKG}.calc"]
runs = sys.modules[f"{_PKG}.runs"]
blocks = sys.modules[f"{_PKG}.blocks"]
engine = sys.modules[f"{_PKG}.engine"]
routes = sys.modules[f"{_PKG}.routes"]


_SAMPLE = '''```eos-block
id = "txns"
type = "vault_query"
output = "txns"
---
tags = ["expense"]
```

```eos-block
id = "total"
type = "calculate"
output = "total"
inputs = { rows = "txns" }
---
sum(r.amount for r in rows)
```

```eos-block
id = "draft"
type = "write_draft"
output = "draft"
path = "x/y.md"
---
Total {{total}}
```'''


class TestParse:
    def test_parse_shape(self):
        b = shared.parse_blocks(_SAMPLE)
        assert [x.type for x in b] == ["vault_query", "calculate", "write_draft"]
        assert b[1].inputs == {"rows": "txns"}
        # write_draft is auto-marked side-effecting; the others aren't.
        assert b[2].side_effect is True
        assert b[0].side_effect is False

    def test_serialize_is_fixed_point(self):
        s = shared.serialize_blocks(shared.parse_blocks(_SAMPLE))
        assert shared.serialize_blocks(shared.parse_blocks(s)) == s

    def test_invalid_block_fails_soft(self):
        bad = "```eos-block\nid = \"x\"\ntype = \"bogus\"\n---\nbody\n```"
        b = shared.parse_blocks(bad)
        assert b[0].type == "invalid" and b[0].parse_error

    def test_template(self):
        out = shared.render_template("T {{total}} @ {{now.date}}",
                                     {"total": 9.5, "now": {"date": "2026-06-05"}})
        assert out == "T 9.5 @ 2026-06-05"


class TestCalc:
    def test_comprehension_attr_and_subscript(self):
        rows = [{"amount": 3}, {"amount": 4.5}, {"amount": 2}]
        assert calc.safe_eval("sum(r.amount for r in rows)", {"rows": rows}) == 9.5
        assert calc.safe_eval("sorted([r['amount'] for r in rows])", {"rows": rows}) == [2, 3, 4.5]

    @pytest.mark.parametrize("expr", [
        "__import__('os')",
        "(1).__class__",
        "[].__class__.__base__",
        "len.__globals__",
        "lambda x: x",
        "(x := 5)",
        "open('x')",
    ])
    def test_escapes_blocked(self, expr):
        with pytest.raises(calc.CalcError):
            calc.safe_eval(expr, {})


class TestRunStore:
    def test_set_and_cache(self):
        d = pathlib.Path(tempfile.mkdtemp())
        store = runs.RunStore(d)
        store.set_block("rb", "a", status="ok", type="number")
        assert store.block_state("rb", "a")["status"] == "ok"
        store.cache_output("rb", "a", [1, 2, 3])
        assert store.cached_output("rb", "a") == [1, 2, 3]


class TestThinkBlockProvenance:
    """The run view shows a think block's stored preview later, from a request
    that runs no think() — so the block records who wrote it, and a later
    non-model result clears it (set_block replaces the block's whole state)."""

    @pytest.mark.asyncio
    async def test_think_output_carries_its_provenance_into_the_run_store(self, tmp_path):
        # The record changes on each think(), so a read taken before the call
        # would see the previous block's provider, not this one's.
        state = {"prov": {"mode": "cloud", "provider": "previous-block"}}

        async def think(prompt, **kw):
            state["prov"] = {"mode": "local", "provider": "this-block"}
            return "a model answer"
        app = types.SimpleNamespace(data_dir=str(tmp_path), think=think,
                                    last_provenance=lambda: dict(state["prov"]))
        think_block = shared.parse_blocks('```eos-block\nid="t"\ntype="think"\n---\nSay hi\n```')[0]
        st = await engine.run_block(app, "rb", think_block, {"outputs": {}})
        want = {"mode": "local", "provider": "this-block"}
        assert st["provenance"] == want and st["output_preview"] == "a model answer"
        assert runs.RunStore(tmp_path).load("rb")["blocks"]["t"]["provenance"] == want

    @pytest.mark.asyncio
    async def test_a_non_model_result_clears_a_stored_chip(self, tmp_path):
        store = runs.RunStore(tmp_path)
        store.set_block("rb", "c", status="ok", provenance={"mode": "local"})
        # A provider record exists on the app, so a stamp taken from it on
        # every result (instead of from the think block's own result) shows.
        app = types.SimpleNamespace(data_dir=str(tmp_path),
                                    last_provenance=lambda: {"mode": "cloud", "provider": "stale"})
        calc_block = shared.parse_blocks('```eos-block\nid="c"\ntype="calculate"\n---\n1 + 1\n```')[0]
        await engine.run_block(app, "rb", calc_block, {"outputs": {}})
        assert store.load("rb")["blocks"]["c"].get("provenance") is None

    @pytest.mark.asyncio
    async def test_a_failed_run_drops_the_cached_output(self, tmp_path):
        """A block that ran ok and then fails must not keep serving (or feeding
        downstream) the value from the run that succeeded."""
        store = runs.RunStore(tmp_path)
        app = types.SimpleNamespace(data_dir=str(tmp_path))
        ok = shared.parse_blocks('```eos-block\nid="c"\ntype="calculate"\n---\n1 + 1\n```')[0]
        await engine.run_block(app, "rb", ok, {"outputs": {}})
        assert store.cached_output("rb", "c") == 2
        broken = shared.parse_blocks('```eos-block\nid="c"\ntype="calculate"\n---\n1 / 0\n```')[0]
        st = await engine.run_block(app, "rb", broken, {"outputs": {}})
        assert st["status"] == "error"
        assert store.cached_output("rb", "c") is None

    @pytest.mark.parametrize("status,error", [
        ("blocked", "upstream block failed"),
        ("awaiting-upstream", "upstream 'x' awaits review/grant"),
    ])
    def test_set_block_leaves_a_skipped_blocks_cache_to_the_engine(self, tmp_path, status, error):
        """Only the engine knows whether a skipped block depends on the failure,
        so set_block itself drops a cache only for a block that ran and failed."""
        store = runs.RunStore(tmp_path)
        store.cache_output("rb", "t3", "still valid")
        store.set_block("rb", "t3", status=status, type="text", error=error)
        assert store.cached_output("rb", "t3") == "still valid"

    def test_an_error_after_a_skipped_run_still_drops_the_cache(self, tmp_path):
        """ok -> blocked -> error: the error, not the previous state, decides."""
        store = runs.RunStore(tmp_path)
        store.set_block("rb", "c", status="ok", type="number")
        store.cache_output("rb", "c", 4)
        store.set_block("rb", "c", status="blocked", type="text", error="upstream block failed")
        store.set_block("rb", "c", status="error", type="text", error="boom")
        assert store.cached_output("rb", "c") is None

    @staticmethod
    def _blk(bid, body, inputs="", extra=""):
        head = f'id="{bid}"\ntype="calculate"\noutput="{bid}"\n'
        if inputs:
            head += f"inputs = {{ {inputs} }}\n"
        return "```eos-block\n" + head + extra + "---\n" + body + "\n```\n\n"

    @staticmethod
    def _app(tmp_path, body):
        import contextlib

        class _App(types.SimpleNamespace):
            def vault_read_body(self, rel):
                return self.body

            def entity_lock(self, key):
                return contextlib.AsyncExitStack()

            def spawn_background(self, coro):
                coro.close()

            async def emit(self, *a, **k):
                return None

        return _App(data_dir=str(tmp_path), body=body)

    def _chain(self, a_body):
        """z (independent upstream) -> e; a -> b -> c; d stands alone."""
        return (self._blk("z", "5")
                + self._blk("a", a_body)
                + self._blk("b", "x + 1", 'x = "a"')
                + self._blk("c", "y * 10", 'y = "b"')
                + self._blk("e", "w * 2", 'w = "z"')
                + self._blk("d", "7"))

    @pytest.mark.asyncio
    async def test_a_failure_drops_only_the_caches_built_from_it(self, tmp_path):
        """Once A fails, B and C hold values computed from A's old output, so they
        lose them. E has an input too, but from Z, which A never touched, and D
        has none: both keep their last real output."""
        app = self._app(tmp_path, self._chain("1 + 1"))
        store = runs.RunStore(tmp_path)
        first = await engine.run_all(app, "rb")
        assert first["ok"], first
        assert [store.cached_output("rb", b) for b in "zabced"] == [5, 2, 3, 30, 10, 7]

        app.body = self._chain("1 / 0")
        second = await engine.run_all(app, "rb")
        assert {k: v["status"] for k, v in second["results"].items()} == {
            "z": "ok", "a": "error", "b": "blocked", "c": "blocked", "e": "blocked", "d": "blocked"}
        assert [store.cached_output("rb", b) for b in "zabced"] == [5, None, None, None, 10, 7]

    @pytest.mark.asyncio
    async def test_run_from_a_failing_block_drops_only_its_dependents(self, tmp_path):
        """The same rule on run_from's own stopped path, not only run_all's."""
        app = self._app(tmp_path, self._chain("1 + 1"))
        store = runs.RunStore(tmp_path)
        await engine.run_all(app, "rb")
        app.body = self._chain("1 / 0")
        res = await engine.run_from(app, "rb", "a")
        assert {k: v["status"] for k, v in res["results"].items()} == {
            "a": "error", "b": "blocked", "c": "blocked", "e": "blocked", "d": "blocked"}
        assert res["results"]["c"]["error"] == "upstream block failed"
        assert [store.cached_output("rb", b) for b in "zabced"] == [5, None, None, None, 10, 7]

    @pytest.mark.asyncio
    async def test_a_block_whose_input_is_gone_drops_its_cache(self, tmp_path):
        """run_from on C after B's output went away: C must refuse, and its own
        cache, computed from that output, must go too."""
        app = self._app(tmp_path, self._chain("1 + 1"))
        store = runs.RunStore(tmp_path)
        await engine.run_all(app, "rb")
        store.drop_cached_output("rb", "b")
        res = await engine.run_from(app, "rb", "c")
        assert res["results"]["c"]["status"] == "blocked"
        assert store.cached_output("rb", "c") is None
        assert store.cached_output("rb", "e") == 10

    @pytest.mark.asyncio
    async def test_a_skipped_failure_still_taints_what_reads_it(self, tmp_path):
        """A continues past its error, B (reading A) is blocked, then X fails and
        stops the run. C reads B, so its cache was built from A's chain: dropped.
        E reads only Z: kept."""
        def book(a_body):
            return (self._blk("z", "5")
                    + self._blk("a", a_body, extra="continue_on_error = true\n")
                    + self._blk("b", "x + 1", 'x = "a"')
                    + self._blk("x", "1 / q", 'q = "z"')
                    + self._blk("c", "y * 10", 'y = "b"')
                    + self._blk("e", "w * 2", 'w = "z"'))
        app = self._app(tmp_path, book("1 + 1"))
        store = runs.RunStore(tmp_path)
        # First run: x = 1/5 is fine, so everything caches.
        assert (await engine.run_all(app, "rb"))["ok"]
        app.body = book("1 / 0").replace("1 / q", "1 / (q - 5)")
        res = await engine.run_all(app, "rb")
        assert {k: v["status"] for k, v in res["results"].items()} == {
            "z": "ok", "a": "error", "b": "blocked", "x": "error", "c": "blocked", "e": "blocked"}
        assert store.cached_output("rb", "c") is None
        assert store.cached_output("rb", "e") == 10

    def test_a_body_reference_counts_as_a_dependency(self):
        """think/write/notify render {{name}} against the whole context, so a body
        reference is a read even with no declared input. {{now.*}} is the clock."""
        blk = shared.parse_blocks(
            '```eos-block\nid="t"\ntype="think"\noutput="t"\n---\n'
            'Summarize {{c}} and {{outputs.b}} as of {{now.date}}\n```')[0]
        assert engine._reads(blk) == {"b", "c"}

    def test_a_saved_none_output_is_present_not_missing(self, tmp_path):
        """_build_context must hand a dependent a legitimately None upstream value,
        or the dependent reads it as missing and drops its own good cache."""
        store = runs.RunStore(tmp_path)
        app = types.SimpleNamespace(data_dir=str(tmp_path))
        blocks = shared.parse_blocks(self._blk("z", "None") + self._blk("b", "x", 'x = "z"'))
        store.cache_output("rb", "z", None)
        ctx = engine._build_context(app, "rb", blocks, 1)
        assert "z" in ctx["outputs"] and ctx["outputs"]["z"] is None

    @pytest.mark.asyncio
    async def test_a_new_outcome_replaces_the_old_preview_error_and_chip(self, tmp_path):
        """set_block writes a block's whole state: a later blocked/error run must
        not show the earlier model text and chip, and a later success must not
        keep the earlier error."""
        store = runs.RunStore(tmp_path)
        # An earlier pending run's keys too, so a merge that pops only a few
        # display fields still leaves something behind and fails.
        store.set_block("rb", "c", status="pending", output_preview="old model text",
                        provenance={"mode": "local"}, pending_id="act-1", verb="task.add")
        app = types.SimpleNamespace(data_dir=str(tmp_path))
        blocked = shared.parse_blocks(
            '```eos-block\nid="c"\ntype="calculate"\ninputs = { x = "missing" }\n---\nx\n```')[0]
        await engine.run_block(app, "rb", blocked, {"outputs": {}})
        st = store.load("rb")["blocks"]["c"]
        assert st["status"] == "blocked"
        # Exactly the blocked state: no key from the earlier run survives.
        assert set(st) == {"status", "type", "error", "ran_at"}, st
        ok = shared.parse_blocks('```eos-block\nid="c"\ntype="calculate"\n---\n1 + 1\n```')[0]
        await engine.run_block(app, "rb", ok, {"outputs": {}})
        assert set(store.load("rb")["blocks"]["c"]) == {
            "status", "type", "output_preview", "value_kind", "provenance", "ran_at"}


class TestBlockExecutors:
    @pytest.mark.asyncio
    async def test_notify_targets_runbook_notification_wrapper(self):
        block = shared.parse_blocks(
            '```eos-block\nid="n"\ntype="notify"\npriority="warning"\n---\nHello {{name}}\n```'
        )[0]

        res = await blocks.execute_block(types.SimpleNamespace(), block, {"name": "Ada"})

        assert res == {
            "action": {
                "app": "runbook",
                "method": "send_notification",
                "args": {"text": "Hello Ada", "priority": "warning"},
            },
            "type": "text",
        }

    @pytest.mark.asyncio
    async def test_notify_stamps_scheduled_flag_in_scheduled_mode(self):
        block = shared.parse_blocks(
            '```eos-block\nid="n"\ntype="notify"\n---\nPing\n```'
        )[0]

        res = await blocks.execute_block(
            types.SimpleNamespace(), block, {"mode": "scheduled"}
        )

        assert res["action"]["args"] == {
            "text": "Ping", "priority": "info", "scheduled": True,
        }


class TestNotificationWrapper:
    @pytest.mark.asyncio
    async def test_send_notification_uses_notifications_service(self):
        sent = []

        class Notifier:
            async def send(self, message, priority="info", source="system"):
                sent.append((message, priority, source))

        fake = types.SimpleNamespace(
            service=lambda name: Notifier() if name == "notifications" else None
        )

        res = await engine.send_notification(fake, text="Ping", priority="warning")

        assert res == {"ok": True, "priority": "warning"}
        assert sent == [("Ping", "warning", "runbook")]

    @pytest.mark.asyncio
    async def test_scheduled_routes_via_proactive_gate(self):
        calls = []

        async def proactive_notify(kind, text, **kw):
            calls.append((kind, text, kw))
            return {"delivered": True, "reason": "ok", "channels": ["notify"]}

        fake = types.SimpleNamespace(
            proactive_notify=proactive_notify,
            service=lambda name: None,  # raw path must not be reached
        )

        res = await engine.send_notification(fake, text="Nightly done", scheduled=True)

        assert res == {"ok": True, "priority": "info", "via": "proactive"}
        assert calls == [("runbook", "Nightly done",
                          {"priority": "info", "urgency": "normal"})]

    @pytest.mark.asyncio
    async def test_scheduled_critical_maps_to_critical_urgency(self):
        calls = []

        async def proactive_notify(kind, text, **kw):
            calls.append(kw)
            return {"delivered": True, "reason": "ok", "channels": ["notify"]}

        fake = types.SimpleNamespace(proactive_notify=proactive_notify,
                                     service=lambda name: None)

        await engine.send_notification(
            fake, text="Backup FAILED", priority="critical", scheduled=True,
        )

        assert calls[0]["urgency"] == "critical"

    @pytest.mark.asyncio
    async def test_scheduled_real_suppression_is_honored(self):
        async def proactive_notify(kind, text, **kw):
            return {"delivered": False, "reason": "quiet-hours", "channels": []}

        sent = []

        class Notifier:
            async def send(self, message, priority="info", source="system"):
                sent.append(message)

        fake = types.SimpleNamespace(
            proactive_notify=proactive_notify,
            service=lambda name: Notifier() if name == "notifications" else None,
        )

        res = await engine.send_notification(fake, text="Ping", scheduled=True)

        assert res["suppressed"] == "quiet-hours"
        assert sent == []  # quiet-hours is a real suppression, no raw fallback

    @pytest.mark.asyncio
    async def test_scheduled_disabled_falls_back_to_raw(self):
        async def proactive_notify(kind, text, **kw):
            return {"delivered": False, "reason": "disabled", "channels": []}

        sent = []

        class Notifier:
            async def send(self, message, priority="info", source="system"):
                sent.append((message, priority, source))

        fake = types.SimpleNamespace(
            proactive_notify=proactive_notify,
            service=lambda name: Notifier() if name == "notifications" else None,
        )

        res = await engine.send_notification(fake, text="Ping", scheduled=True)

        assert res == {"ok": True, "priority": "info"}
        assert sent == [("Ping", "info", "runbook")]


class TestDraftTokenGuard:
    """from-session confirm takes a token from the request body and uses it as
    a filename — guard against path traversal."""
    def test_valid_token_resolves_inside_drafts(self):
        d = pathlib.Path(tempfile.mkdtemp())
        fake = types.SimpleNamespace(data_dir=str(d))
        p = routes._draft_path(fake, "0123456789ab")
        assert str(p).endswith("0123456789ab.json")
        assert str(p.parent).endswith("drafts")

    @pytest.mark.parametrize("bad", [
        "../../../etc/passwd", "..\\..\\win", "abc", "0123456789AB",
        "0123456789abc", "0123456789a", "../secret", "", "a/b/c",
    ])
    def test_bad_tokens_rejected(self, bad):
        fake = types.SimpleNamespace(data_dir=tempfile.mkdtemp())
        with pytest.raises(ValueError):
            routes._draft_path(fake, bad)


class TestStaleness:
    def test_downstream_stale_when_upstream_newer(self):
        d = pathlib.Path(tempfile.mkdtemp())
        store = runs.RunStore(d)
        # Write controlled timestamps: producer 'a' ran AFTER consumer 'b'.
        store._save("rb", {"blocks": {
            "a": {"status": "ok", "ran_at": "2026-01-01T00:00:02+00:00"},
            "b": {"status": "ok", "ran_at": "2026-01-01T00:00:01+00:00"},
        }, "runs": []})
        blocks = shared.parse_blocks(
            '```eos-block\nid="a"\ntype="calculate"\noutput="x"\n---\n1\n```\n\n'
            '```eos-block\nid="b"\ntype="calculate"\noutput="y"\ninputs={ v = "x" }\n---\nv\n```'
        )
        fake = types.SimpleNamespace(data_dir=str(d))
        rows = engine.block_statuses(fake, "rb", blocks)
        by = {r["id"]: r for r in rows}
        assert by["a"]["status"] == "ok"
        assert by["b"]["status"] == "stale"
