"""Receipts record review cost and yield (review-tiering T1).

Drives `review_receipt.main()` with a faked staged key, so the real index is
never touched. The fields are additions: a receipt without them still opens
the gate, and none of them enters the key.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import review_receipt as rr  # noqa: E402


@pytest.fixture()
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(rr, "RECEIPT_DIR", tmp_path / "receipts")
    monkeypatch.setattr(rr, "staged_key",
                        lambda paths_only=None, repo=None: ("abc123def456", ["a.py"]))
    monkeypatch.setattr(rr, "toplevel", lambda start=None: tmp_path)
    return tmp_path


def _main(monkeypatch, *argv):
    monkeypatch.setattr(sys, "argv", ["review_receipt.py", *argv])
    return rr.main()


def _receipt(store):
    return json.loads((store / "receipts" / "abc123def456.json").read_text(encoding="utf-8"))


def test_receipt_records_class_findings_and_minutes(store, monkeypatch):
    clock = iter([1000.0, 1000.0 + 12 * 60])
    monkeypatch.setattr(rr.time, "time", lambda: next(clock))
    assert _main(monkeypatch, "start") == 0
    rc = _main(monkeypatch, "write", "--summary", "2 findings", "--class", "security",
               "--finding", "real-defect:fixed",
               "--finding", "style:waived:renaming churns the diff")
    assert rc == 0
    rec = _receipt(store)
    assert rec["review_minutes"] == 12.0
    assert rec["change_class"] == "security"
    assert rec["findings"] == [
        {"kind": "real-defect", "disposition": "fixed", "note": ""},
        {"kind": "style", "disposition": "waived", "note": "renaming churns the diff"},
    ]


def test_clock_is_consumed_by_write(store, monkeypatch):
    clock = iter([1000.0, 1060.0, 9999.0])
    monkeypatch.setattr(rr.time, "time", lambda: next(clock))
    _main(monkeypatch, "start")
    _main(monkeypatch, "write", "--summary", "x", "--class", "docs")
    assert _receipt(store)["review_minutes"] == 1.0
    _main(monkeypatch, "write", "--summary", "y", "--class", "docs")
    assert _receipt(store)["review_minutes"] is None   # no stale clock reused


def test_old_style_write_still_succeeds(store, monkeypatch, capsys):
    assert _main(monkeypatch, "write", "--summary", "plain") == 0
    rec = _receipt(store)
    assert rec["change_class"] == "unclassified"
    assert rec["findings"] == []
    assert rec["review_minutes"] is None
    assert "unclassified" in capsys.readouterr().err


@pytest.mark.parametrize("bad", [
    "real-defect",                    # no disposition
    "bug:fixed",                      # unknown kind
    "style:ignored",                  # unknown disposition
    "style:waived",                   # waived without a reason
])
def test_bad_finding_is_refused_and_writes_nothing(store, monkeypatch, bad):
    assert _main(monkeypatch, "write", "--summary", "s", "--finding", bad) == 1
    assert not (store / "receipts" / "abc123def456.json").exists()


def test_unknown_class_is_refused(store, monkeypatch):
    with pytest.raises(SystemExit):
        _main(monkeypatch, "write", "--summary", "s", "--class", "vibes")


def test_abandoned_clock_is_not_attributed(store, monkeypatch):
    clock = iter([1000.0, 1000.0 + 9 * 3600])
    monkeypatch.setattr(rr.time, "time", lambda: next(clock))
    _main(monkeypatch, "start")
    _main(monkeypatch, "write", "--summary", "s", "--class", "docs")
    assert _receipt(store)["review_minutes"] is None


def test_each_work_tree_has_its_own_clock(store):
    assert rr._start_marker(Path("/repo/a")) != rr._start_marker(Path("/repo/b"))
    assert rr._start_marker(Path("/repo/a")).parent == store / "receipts" / "started"
