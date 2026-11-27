"""A request sent twice with the same Idempotency-Key is done once."""

from __future__ import annotations

import asyncio
import json

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from emptyos.sdk import idempotency
from emptyos.sdk.decorators import web_route
from emptyos.sdk.idempotency import Ledger, Refused, once
from emptyos.web.server import _add_route

KEY = "phone-outbox-0001"
ADD = "POST /x/api/add"


class Counter:
    """Stands in for a route that adds something."""

    def __init__(self, answer=None, delay: float = 0.0):
        self.calls = 0
        self.answer = answer
        self.delay = delay

    async def __call__(self):
        self.calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        return self.answer if self.answer is not None else {"id": self.calls}


def run(coro):
    return asyncio.run(coro)


def test_a_repeat_gets_the_first_answer_and_does_not_run_again(tmp_path):
    ledger, add = Ledger(tmp_path / "app.json"), Counter()
    first = run(once(ledger, ADD, KEY, b'{"text":"a"}', add))
    again = run(once(ledger, ADD, KEY, b'{"text":"a"}', add))
    assert first == ({"id": 1}, False)
    assert again == ({"id": 1}, True)
    assert add.calls == 1


def test_without_a_key_every_request_runs(tmp_path):
    ledger, add = Ledger(tmp_path / "app.json"), Counter()
    run(once(ledger, ADD, None, b"{}", add))
    run(once(ledger, ADD, None, b"{}", add))
    assert add.calls == 2
    assert not (tmp_path / "app.json").exists()


def test_a_repeat_is_recognised_after_a_restart(tmp_path):
    add = Counter()
    run(once(Ledger(tmp_path / "app.json"), ADD, KEY, b"{}", add))
    # a new Ledger over the same file is what a restarted daemon has
    answer, replayed = run(once(Ledger(tmp_path / "app.json"), ADD, KEY, b"{}", add))
    assert (answer, replayed, add.calls) == ({"id": 1}, True, 1)


def test_the_same_key_with_a_different_body_is_refused_not_replayed(tmp_path):
    ledger, add = Ledger(tmp_path / "app.json"), Counter()
    run(once(ledger, ADD, KEY, b'{"text":"a"}', add))
    with pytest.raises(Refused) as refused:
        run(once(ledger, ADD, KEY, b'{"text":"b"}', add))
    assert refused.value.status == 409 and "different request" in refused.value.message
    assert add.calls == 1


def test_a_key_belongs_to_the_address_it_was_sent_to(tmp_path):
    ledger, add = Ledger(tmp_path / "app.json"), Counter()
    run(once(ledger, "POST /reader/api/originals/book-1/annotations", KEY, b"{}", add))
    # another book, and the same book with another query, are other requests
    assert run(once(ledger, "POST /reader/api/originals/book-2/annotations", KEY, b"{}", add)) == ({"id": 2}, False)
    assert run(once(ledger, "POST /reader/api/originals/book-1/annotations?x=1", KEY, b"{}", add)) == ({"id": 3}, False)
    assert run(once(ledger, "POST /reader/api/originals/book-1/annotations", KEY, b"{}", add)) == ({"id": 1}, True)


def test_an_answer_about_one_vault_is_not_given_for_another(tmp_path):
    add = Counter()
    run(once(Ledger(tmp_path / "app.json", scope="D:/vault-a"), ADD, KEY, b"{}", add))
    answer, replayed = run(once(Ledger(tmp_path / "app.json", scope="D:/vault-b"), ADD, KEY, b"{}", add))
    assert (answer, replayed, add.calls) == ({"id": 2}, False, 2)
    assert run(once(Ledger(tmp_path / "app.json", scope="D:/vault-a"), ADD, KEY, b"{}", add)) == ({"id": 1}, True)


def test_a_failure_is_not_remembered_so_the_same_key_can_succeed_later(tmp_path):
    ledger = Ledger(tmp_path / "app.json")
    failing = Counter(answer={"error": "text is required"})
    assert run(once(ledger, ADD, KEY, b"{}", failing)) == ({"error": "text is required"}, False)
    working = Counter()
    assert run(once(ledger, ADD, KEY, b"{}", working)) == ({"id": 1}, False)
    assert run(once(ledger, ADD, KEY, b"{}", working)) == ({"id": 1}, True)


def test_an_error_response_is_not_remembered(tmp_path):
    """The shape a route answers "not found" or "conflict" with."""
    ledger = Ledger(tmp_path / "app.json")
    refusing = Counter(answer=JSONResponse({"error": "source changed"}, status_code=409))
    answer, replayed = run(once(ledger, ADD, KEY, b"{}", refusing))
    assert answer.status_code == 409 and not replayed
    working = Counter()
    assert run(once(ledger, ADD, KEY, b"{}", working)) == ({"id": 1}, False)


def test_an_exception_is_not_remembered_either(tmp_path):
    ledger = Ledger(tmp_path / "app.json")

    async def broken():
        raise RuntimeError("disk full")

    with pytest.raises(RuntimeError):
        run(once(ledger, ADD, KEY, b"{}", broken))
    add = Counter()
    assert run(once(ledger, ADD, KEY, b"{}", add)) == ({"id": 1}, False)


def test_two_copies_arriving_together_run_once(tmp_path):
    ledger, add = Ledger(tmp_path / "app.json"), Counter(delay=0.05)

    async def both():
        return await asyncio.gather(once(ledger, ADD, KEY, b"{}", add), once(ledger, ADD, KEY, b"{}", add))

    results = run(both())
    assert add.calls == 1
    assert sorted(replayed for _answer, replayed in results) == [False, True]
    assert {json.dumps(answer) for answer, _ in results} == {'{"id": 1}'}


def test_a_copy_arriving_while_a_waiter_is_about_to_run_still_waits(tmp_path):
    """First one fails, a second was waiting, a third arrives as the second starts.

    The lock must still be the one the second holds; handing the third a fresh lock would
    let both run.
    """
    ledger = Ledger(tmp_path / "app.json")
    running = 0
    most = 0
    calls = 0

    async def handler():
        nonlocal running, most, calls
        calls += 1
        mine = calls
        running += 1
        most = max(most, running)
        await asyncio.sleep(0.03)
        running -= 1
        return {"error": "try again"} if mine == 1 else {"id": mine}

    async def scenario():
        first = asyncio.ensure_future(once(ledger, ADD, KEY, b"{}", handler))
        await asyncio.sleep(0.005)
        second = asyncio.ensure_future(once(ledger, ADD, KEY, b"{}", handler))
        await first                      # fails: nothing remembered, the lock is handed to the second
        await asyncio.sleep(0)           # the second is running now, or about to
        third = asyncio.ensure_future(once(ledger, ADD, KEY, b"{}", handler))
        return await asyncio.gather(second, third)

    results = run(scenario())
    assert most == 1, "two requests with one key ran at the same time"
    assert calls == 2, "the third was answered from the ledger, not run"
    assert sorted(replayed for _answer, replayed in results) == [False, True]
    assert ledger._locks == {}, "no lock is kept once nobody holds or waits for it"


@pytest.mark.parametrize("bad", ["", "short", "has space in it", "x" * 129, "naïve-key-0001", "../../etc/passwd"])
def test_something_that_is_not_a_key_is_refused_rather_than_ignored(tmp_path, bad):
    """A caller that sent the header believes it is protected."""
    ledger, add = Ledger(tmp_path / "app.json"), Counter()
    with pytest.raises(Refused) as refused:
        run(once(ledger, ADD, bad, b"{}", add))
    assert refused.value.status == 400 and "Idempotency-Key" in refused.value.message
    assert add.calls == 0


def test_an_oversized_body_is_refused_before_anything_runs(tmp_path):
    ledger, add = Ledger(tmp_path / "app.json"), Counter()
    with pytest.raises(Refused) as refused:
        run(once(ledger, ADD, KEY, b"x" * (idempotency.MAX_BODY_BYTES + 1), add))
    assert refused.value.status == 413 and add.calls == 0


def test_old_entries_are_dropped_and_then_run_again(tmp_path):
    clock = [1_000_000.0]
    ledger, add = Ledger(tmp_path / "app.json", now=lambda: clock[0]), Counter()
    run(once(ledger, ADD, KEY, b"{}", add))
    clock[0] += (idempotency.KEEP_DAYS + 1) * 86400
    run(once(ledger, ADD, "another-key-0002", b"{}", add))  # a write is what prunes
    kept = json.loads((tmp_path / "app.json").read_text(encoding="utf-8"))
    assert [slot.split("\n")[-1] for slot in kept] == ["another-key-0002"], "the old entry is gone from the file"
    answer, replayed = run(once(ledger, ADD, KEY, b"{}", add))
    assert not replayed and add.calls == 3


def test_an_unreadable_ledger_is_started_over_not_fatal(tmp_path):
    (tmp_path / "app.json").write_text("{ not json", encoding="utf-8")
    add = Counter()
    assert run(once(Ledger(tmp_path / "app.json"), ADD, KEY, b"{}", add)) == ({"id": 1}, False)


def test_the_decorator_records_the_flag_and_defaults_to_off():
    @web_route("POST", "/api/add", idempotent=True)
    def protected(self, request): ...

    @web_route("POST", "/api/other")
    def plain(self, request): ...

    assert protected._eos_web["idempotent"] is True
    assert plain._eos_web["idempotent"] is False


# ── through a real route ────────────────────────────────────────────────────────────────


def _client(tmp_path, *, protected: bool):
    added: list[tuple[str, str]] = []

    async def add(request):
        data = await request.json()
        if data.get("text") == "conflict":
            return JSONResponse({"error": "source changed"}, status_code=409)
        if not data.get("text"):
            return {"error": "text is required"}
        added.append((request.path_params["book"], data["text"]))
        return {"book": request.path_params["book"], "text": data["text"], "count": len(added)}

    server = FastAPI()
    ledger = Ledger(tmp_path / "demo.json") if protected else None
    _add_route(server, "POST", "/demo/api/{book}/add", add, "demo", ledger=ledger)
    return TestClient(server), added


def test_a_protected_route_adds_once_for_a_resent_request(tmp_path):
    client, added = _client(tmp_path, protected=True)
    headers = {"Idempotency-Key": KEY}
    first = client.post("/demo/api/b1/add", json={"text": "milk"}, headers=headers)
    again = client.post("/demo/api/b1/add", json={"text": "milk"}, headers=headers)
    assert first.json() == again.json() == {"book": "b1", "text": "milk", "count": 1}
    assert added == [("b1", "milk")]
    assert "Idempotent-Replay" not in first.headers and again.headers["Idempotent-Replay"] == "true"
    # the handler still read its body on the first pass, after the body was read to bind the key
    other = client.post("/demo/api/b1/add", json={"text": "eggs"}, headers={"Idempotency-Key": "phone-outbox-0002"})
    assert other.json()["count"] == 2


def test_the_same_key_for_another_book_is_another_request(tmp_path):
    """The route has a parameter in its path: the pattern is one, the addresses are many."""
    client, added = _client(tmp_path, protected=True)
    headers = {"Idempotency-Key": KEY}
    client.post("/demo/api/b1/add", json={"text": "milk"}, headers=headers)
    second = client.post("/demo/api/b2/add", json={"text": "milk"}, headers=headers)
    assert second.json()["book"] == "b2" and "Idempotent-Replay" not in second.headers
    assert added == [("b1", "milk"), ("b2", "milk")]


def test_a_protected_route_without_the_header_behaves_as_before(tmp_path):
    client, added = _client(tmp_path, protected=True)
    client.post("/demo/api/b1/add", json={"text": "milk"})
    client.post("/demo/api/b1/add", json={"text": "milk"})
    assert len(added) == 2


def test_a_route_that_is_not_protected_ignores_the_header(tmp_path):
    """The header promises nothing there; the phone only queues for routes declared protected."""
    client, added = _client(tmp_path, protected=False)
    for _ in range(2):
        client.post("/demo/api/b1/add", json={"text": "milk"}, headers={"Idempotency-Key": KEY})
    assert len(added) == 2


def test_a_refused_request_does_not_use_the_key_up(tmp_path):
    """After a failure the same key and the same body must be able to succeed.

    The body is the same in both sends, so the route is made to fail the first time only.
    """
    client, added = _client(tmp_path, protected=True)
    headers = {"Idempotency-Key": KEY}
    conflict = client.post("/demo/api/b1/add", json={"text": "conflict"}, headers=headers)
    assert conflict.status_code == 409 and added == []
    # nothing was remembered for this key, so it is still free: even a new body is accepted
    fixed = client.post("/demo/api/b1/add", json={"text": "milk"}, headers=headers)
    assert fixed.status_code == 200 and fixed.json()["count"] == 1, "the failed attempt must not have claimed the key"
    assert "Idempotent-Replay" not in fixed.headers


def test_what_the_wrapper_refuses_is_an_error_on_the_wire(tmp_path):
    """A caller that reads only the status must not take a refusal for the thing being done."""
    client, added = _client(tmp_path, protected=True)
    bad = client.post("/demo/api/b1/add", json={"text": "milk"}, headers={"Idempotency-Key": "short"})
    assert bad.status_code == 400 and "Idempotency-Key" in bad.json()["error"]
    client.post("/demo/api/b1/add", json={"text": "milk"}, headers={"Idempotency-Key": KEY})
    reused = client.post("/demo/api/b1/add", json={"text": "eggs"}, headers={"Idempotency-Key": KEY})
    assert reused.status_code == 409
    big = client.post("/demo/api/b1/add", content=b"x" * (idempotency.MAX_BODY_BYTES + 1),
                      headers={"Idempotency-Key": "phone-outbox-0003", "Content-Type": "application/json"})
    assert big.status_code == 413
    assert added == [("b1", "milk")]
