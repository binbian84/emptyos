"""Undo of a phone expense — the real `voice_add_expense` ↔ `voice_undo_add_expense`
contract (tg-life-surface T13), daemon-free.

Expense was 27 of the 50 actions the phone bot ran up to 2026-11-26, and until
it declared an inverse every one arrived as an Apply card. These run the actual
wrappers against in-memory ledger files, so a key renamed on one side, or an
undo that deletes a row it did not write, goes red here, not on a phone.
"""

from __future__ import annotations

import asyncio
import contextlib
import tomllib
from datetime import date
from pathlib import Path

from helpers import load_app_module

_mod = load_app_module("expense", "app")
ExpenseApp, VOICE = _mod.ExpenseApp, _mod.VOICE_SOURCE
MANIFEST = Path(__file__).resolve().parents[1] / "apps/public/standard/expense/manifest.toml"
HEADER = "| Date | Amount | Description | Category | Source |\n|---|---|---|---|---|"
TODAY = date.today()


def _app(ledgers: dict | None = None):
    app = ExpenseApp.__new__(ExpenseApp)
    app.files = {str(y): text for y, text in (ledgers or {TODAY.year: HEADER}).items()}
    app._log_path = lambda year=0: str(year or TODAY.year)   # one file per year, keyed by year

    async def read(path):
        return app.files[path]

    async def write(path, text):
        app.files[path] = text

    async def emit(*a, **k):
        return None

    async def no_nudge(*a, **k):
        return None

    app.read, app.write, app.emit, app._maybe_budget_nudge = read, write, emit, no_nudge
    app.note_lock = lambda path: contextlib.nullcontext()
    return app


def _rows(app, year=TODAY.year):
    return [line for line in app.files[str(year)].split("\n") if line.startswith("| 20")]


def _desc(app):
    return [r.split(" | ")[2] for r in _rows(app)]


def _add(app, amount, desc, cat="Food"):
    return asyncio.run(app.voice_add_expense(amount=amount, description=desc, category=cat))


def _undo(app, out):
    return asyncio.run(app.voice_undo_add_expense(**out["undo_args"]))


def test_add_hands_back_exactly_what_the_undo_needs():
    app = _app()
    out = _add(app, 12, "milktea")
    iso = TODAY.isoformat()
    assert out["undo_args"] == {"row": f"| {iso} | $12.00 | milktea | Food | {VOICE} |", "entry_date": iso}
    assert _rows(app) == [out["undo_args"]["row"]]
    assert _undo(app, out) == {"say": "Removed that expense."}
    assert _rows(app) == []


def test_undo_never_takes_a_typed_row_that_reads_the_same():
    typed = f"| {TODAY.isoformat()} | $5.00 | coffee | Food | EmptyOS |"
    app = _app({TODAY.year: HEADER + "\n" + typed})
    out = _add(app, 5, "coffee")
    app.files[str(TODAY.year)] = app.files[str(TODAY.year)].replace(out["undo_args"]["row"] + "\n", "")  # deleted on the web
    assert "error" in _undo(app, out)
    assert _rows(app) == [typed]


def test_undo_leaves_another_expense_with_the_same_date_and_amount():
    app = _app()
    out = _add(app, 12, "milktea")
    _add(app, 12, "lunch")
    _undo(app, out)
    assert _desc(app) == ["lunch"]


def test_undo_removes_only_the_newest_of_two_identical_expenses():
    app = _app()
    first = _add(app, 5, "coffee")
    _add(app, 9, "lunch")
    _add(app, 5, "coffee")
    _undo(app, first)
    assert _desc(app) == ["coffee", "lunch"]


def test_undo_refuses_once_the_row_was_edited_and_changes_nothing():
    for edit in (("| dinner |", "| dinner with Sam |"), ("| Food |", "| Social |"), (f"| {VOICE} |", "| EmptyOS |")):
        app = _app()
        out = _add(app, 40, "dinner")
        app.files[str(TODAY.year)] = app.files[str(TODAY.year)].replace(*edit)
        before = app.files[str(TODAY.year)]
        assert "error" in _undo(app, out), edit
        assert app.files[str(TODAY.year)] == before


def test_undo_reaches_the_year_the_expense_was_logged_in():
    app = _app({2025: HEADER, TODAY.year: HEADER})
    row = f"| 2025-12-31 | $8.00 | snack | Food | {VOICE} |"
    app.files["2025"] += "\n" + row
    app.files[str(TODAY.year)] += "\n" + row.replace("2025-12-31", TODAY.isoformat())
    asyncio.run(app.voice_undo_add_expense(row=row, entry_date="2025-12-31"))
    assert _rows(app, 2025) == [] and len(_rows(app)) == 1


def test_an_expense_that_was_not_logged_offers_no_undo():
    app = _app()
    for amount, desc in ((0, "x"), (5, ""), (float("nan"), "x"), (float("inf"), "x"), ("abc", "x")):
        assert "undo_args" not in _add(app, amount, desc)
    assert _rows(app) == []


def test_undo_refuses_a_row_without_the_voice_source_or_without_arguments():
    app = _app()
    assert "error" in asyncio.run(app.voice_undo_add_expense())
    typed = f"| {TODAY.isoformat()} | $5.00 | coffee | Food | EmptyOS |"
    app.files[str(TODAY.year)] += "\n" + typed
    assert "error" in asyncio.run(app.voice_undo_add_expense(row=typed, entry_date=TODAY.isoformat()))
    assert _rows(app) == [typed]


def test_other_writers_keep_their_own_source():
    app = _app()
    asyncio.run(app.add(7.0, "rent share", "Housing"))
    assert _rows(app)[0].endswith("| EmptyOS |")


def test_the_voice_entry_declares_the_undo_as_its_inverse():
    verbs = tomllib.loads(MANIFEST.read_text(encoding="utf-8"))["provides"]["verbs"]
    entry = next(v for v in verbs if (v.get("voice") or {}).get("method") == "voice_add_expense")
    assert entry["voice"]["inverse"] == "voice_undo_add_expense"
    assert entry["eligibility"] == "stable"
    assert hasattr(ExpenseApp, "voice_undo_add_expense")
