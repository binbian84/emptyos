"""Expense delete/edit pick the row the caller means, not the first one on the
same day for the same amount.

`_delete_entry` used to match on date + amount only, so with two A$280 rows on
one day, deleting the second removed the first (a different expense), and
`api_edit` then appended its replacement even when nothing had been removed.
Daemon-free: runs the real methods against an in-memory ledger.
"""

from __future__ import annotations

import asyncio
import contextlib

from helpers import load_app_module

ExpenseApp = load_app_module("expense", "app").ExpenseApp
HEADER = "| Date | Amount | Description | Category | Source |\n|---|---|---|---|---|"
GLASSES = "| 2026-11-30 | $280.00 | glasses | Health | EmptyOS |"
LESSON = "| 2026-11-30 | $280.00 | driving lesson | Education | EmptyOS |"
RENT = "| 2026-11-30 | $2800.00 | rent | Housing | EmptyOS |"


def _app(*rows):
    app = ExpenseApp.__new__(ExpenseApp)
    app.files = {"2026": "\n".join([HEADER, *rows]) + "\n"}
    app._log_path = lambda year=0: str(year)

    async def read(path):
        return app.files[path]

    async def write(path, text):
        app.files[path] = text

    async def noop(*a, **k):
        return None

    app.read, app.write, app.emit, app._maybe_budget_nudge = read, write, noop, noop
    app.note_lock = lambda path: contextlib.nullcontext()
    return app


def _rows(app):
    return [line for line in app.files["2026"].split("\n") if line.startswith("| 20")]


def _entry(desc, cat, amount=280.0):
    return {"date": "2026-11-30", "amount": amount, "description": desc,
            "category": cat, "source": "EmptyOS"}


class _Req:
    def __init__(self, body):
        self._body = body

    async def json(self):
        return self._body


def test_delete_takes_the_named_row_not_the_first_same_day_same_amount():
    app = _app(GLASSES, LESSON, RENT)
    out = asyncio.run(app._delete_entry(_entry("driving lesson", "Education")))
    assert out == {"deleted": True}
    assert _rows(app) == [GLASSES, RENT]


def test_delete_refuses_when_the_description_differs():
    app = _app(GLASSES, RENT)
    out = asyncio.run(app._delete_entry(_entry("driving lesson", "Education")))
    assert out == {"deleted": False}
    assert _rows(app) == [GLASSES, RENT]


def test_delete_refuses_when_a_sent_category_differs():
    app = _app(GLASSES)
    out = asyncio.run(app._delete_entry(_entry("glasses", "Education")))
    assert out == {"deleted": False}
    assert _rows(app) == [GLASSES]


def test_delete_without_a_description_is_refused_not_guessed():
    app = _app(GLASSES, LESSON)
    out = asyncio.run(app._delete_entry({"date": "2026-11-30", "amount": 280}))
    assert "error" in out
    assert _rows(app) == [GLASSES, LESSON]


def test_delete_accepts_the_amount_as_text_and_without_category():
    app = _app(GLASSES, LESSON)
    out = asyncio.run(app._delete_entry({"date": "2026-11-30", "amount": "280", "description": "glasses"}))
    assert out == {"deleted": True}
    assert _rows(app) == [LESSON]


def test_edit_replaces_only_the_named_row():
    app = _app(GLASSES, LESSON)
    original = _entry("driving lesson", "Education")
    updated = dict(original, category="Transport")
    out = asyncio.run(app.api_edit(_Req({"original": original, "updated": updated})))
    assert out["category"] == "Transport"
    assert _rows(app) == [GLASSES, "| 2026-11-30 | $280.00 | driving lesson | Transport | EmptyOS |"]


def test_delete_refuses_the_same_description_at_another_amount():
    app = _app(GLASSES)
    out = asyncio.run(app._delete_entry(_entry("glasses", "Health", amount=28.0)))
    assert out == {"deleted": False}
    assert _rows(app) == [GLASSES]


def test_delete_refuses_the_same_description_on_another_day():
    app = _app(GLASSES)
    out = asyncio.run(app._delete_entry(dict(_entry("glasses", "Health"), date="2026-11-29")))
    assert out == {"deleted": False}
    assert _rows(app) == [GLASSES]


def test_delete_needs_the_whole_description_not_part_of_it():
    green = "| 2026-11-30 | $5.00 | green tea | Dining | EmptyOS |"
    app = _app(green)
    out = asyncio.run(app._delete_entry({"date": "2026-11-30", "amount": 5, "description": "tea"}))
    assert out == {"deleted": False}
    assert _rows(app) == [green]


def test_delete_refuses_when_a_sent_source_differs():
    app = _app(GLASSES)
    out = asyncio.run(app._delete_entry(dict(_entry("glasses", "Health"), source="voice")))
    assert out == {"deleted": False}
    assert _rows(app) == [GLASSES]


def test_api_delete_refusal_is_a_failed_status_so_the_page_does_not_say_deleted():
    app = _app(GLASSES)
    resp = asyncio.run(app.api_delete(_Req({"entry": _entry("driving lesson", "Education")})))
    assert getattr(resp, "status_code", 200) == 404
    assert _rows(app) == [GLASSES]


def test_edit_of_a_missing_row_adds_nothing_and_fails_the_request():
    app = _app(GLASSES)
    original = _entry("driving lesson", "Education")
    out = asyncio.run(app.api_edit(_Req({"original": original, "updated": dict(original, category="Transport")})))
    assert getattr(out, "status_code", 200) == 409
    assert _rows(app) == [GLASSES]


def test_edit_with_a_cleared_amount_keeps_the_row():
    app = _app(GLASSES, LESSON)
    original = _entry("glasses", "Health")
    out = asyncio.run(app.api_edit(_Req({"original": original, "updated": dict(original, amount=None)})))
    assert getattr(out, "status_code", 200) == 400
    assert _rows(app) == [GLASSES, LESSON]


def test_edit_with_a_bad_date_keeps_the_row():
    for bad in ("30/11/2026", "20261130", "2026-W48-1"):  # the last two parse as ISO on 3.11+
        app = _app(GLASSES)
        original = _entry("glasses", "Health")
        out = asyncio.run(app.api_edit(_Req({"original": original, "updated": dict(original, date=bad)})))
        assert getattr(out, "status_code", 200) == 400, bad
        assert _rows(app) == [GLASSES], bad


def test_edit_without_a_date_keeps_the_original_date():
    old = "| 2026-01-15 | $280.00 | glasses | Health | EmptyOS |"   # not today, so "today" cannot pass
    app = _app(old)
    original = dict(_entry("glasses", "Health"), date="2026-01-15")
    updated = {k: v for k, v in original.items() if k != "date"}
    out = asyncio.run(app.api_edit(_Req({"original": original, "updated": dict(updated, category="Shopping")})))
    assert out["date"] == "2026-01-15"
    assert _rows(app) == ["| 2026-01-15 | $280.00 | glasses | Shopping | EmptyOS |"]


def test_api_delete_success_is_a_plain_ok():
    app = _app(GLASSES, LESSON)
    out = asyncio.run(app.api_delete(_Req({"entry": _entry("glasses", "Health")})))
    assert out == {"deleted": True}
    assert _rows(app) == [LESSON]


def test_board_edit_takes_the_whole_description_not_part_of_it():
    green = "| 2026-11-30 | $5.00 | green tea | Dining | EmptyOS |"
    tea = "| 2026-11-30 | $5.00 | tea | Dining | EmptyOS |"
    app = _app(green, tea)
    app.list_expenses = lambda year=0: asyncio.sleep(0, result=app._parse_vault_expenses(app.files["2026"]))
    out = asyncio.run(app.set_field("2026-11-30|5.00|tea", "category", "Groceries"))
    assert out == {"ok": True}
    assert _rows(app) == [green, "| 2026-11-30 | $5.00 | tea | Groceries | EmptyOS |"]
