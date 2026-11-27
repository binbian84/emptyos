"""Billing — coding-agent token ingest + per-project cost ranking.

Extracted from app.py to keep the core spine atomic (P4 Atomic, CLAUDE.md
rule 4). Owns: reading coding-agent session transcripts (the Claude Code
``~/.claude/projects`` tree and Codex ``~/.codex/sessions`` rollouts) into the
``llm_usage`` table, the per-model list-price table that prices them, the
session → project tags, the MV cost-ledger reader, and the ``/api/projects``
ranking that the session-wrapup skill reads.

Subscription usage costs nothing per call, so it is priced two ways: at list
API rates ("API-equivalent", what the same tokens would have cost) and as a
share of each plan's monthly fee, split by each project's API-equivalent use
of that plan that month. Unknown is never 0: a model with no rate is reported
as ``unpriced_tokens`` and a ledger cell with no credit figure (未知, 待核, a
download count) as ``unknown_entries``.

Known overlap: a daemon codex call has no usage on its ``think:executed``
event, so billing estimates its tokens from the prompt length, and the
rollout file that call writes is ingested here too. The estimate shows in
the ``daemon:<app>`` row's tokens but never weights a fee split.

Module-level functions without ``self`` touch no kernel; the parsers and the
ranking are pure, while ``init_usage_tables``/``_write_batch`` take a DB
handle and ``repo_name``/``read_new_lines`` read the filesystem. All unit
test without a daemon (``tests/test_unit_billing_usage_ingest.py``).
Cross-module callers reach methods here via ``self.X`` after re-binding.
Reaches into app.py state only through ``self.db`` / settings helpers.
Do not import from ``.app`` (it imports us, which would cycle).
"""

from __future__ import annotations

import asyncio
import calendar
import json
import re
from dataclasses import dataclass, field
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from emptyos.sdk import ensure_column, web_route

try:  # optional (`pip install 'emptyos[codex-archives]'`): reads archived rollouts
    import zstandard as _zstd
except ImportError:
    _zstd = None

if TYPE_CHECKING:
    from .app import BillingApp  # noqa: F401 — for type hints only


# ─── Bind to BillingApp class as ─────────────────────────────────────
#   _init_usage_tables      = _usage._init_usage_tables
#   _ingest_usage           = _usage._ingest_usage
#   _usage_roots            = _usage._usage_roots
#   _effective_rates        = _usage._effective_rates
#   _plan_fees              = _usage._plan_fees
#   _ledger_rows            = _usage._ledger_rows
#   project_report          = _usage.project_report
#   tag_session             = _usage.tag_session
#   api_usage_ingest_start  = _usage.api_usage_ingest_start
#   api_usage_ingest_status = _usage.api_usage_ingest_status
#   api_projects            = _usage.api_projects
#   api_session_tags        = _usage.api_session_tags
#   api_tag_session         = _usage.api_tag_session
#   api_untag_session       = _usage.api_untag_session
#   api_model_rates         = _usage.api_model_rates
#   api_set_model_rates     = _usage.api_set_model_rates
# Adding a new method here? Add a matching binding line in app.py.
# ────────────────────────────────────────────────────────────────────


# List prices, USD per million tokens:
#   (input, output, cache write 5m, cache write 1h, cache read)
# Cache writes are 1.25x / 2x input; cache reads are 0.1x input except where
# a model's published read price differs (Fable 5.2/5.1, Opus 5.5, Sonnet 5.5).
# A row prices its own id and that id's dated snapshots (``rate_for``), never a
# later version sharing the prefix.
# Source: the claude-api skill's model notes (shared/models.md,
# shared/model-migration.md, shared/prompt-caching.md), read 2026-10-11;
# Fable/Mythos 5.2 (all five prices) and the Sonnet 5.5 $0.10 cache read
# re-read in the same files on 2026-11-13 (skill bundle 2.1.322).
# Only models whose price that source states are listed; any other model
# (Opus 4.7/4.6/4.5, Sonnet 4.5, every OpenAI model) is unpriced until an
# operator sets a rate (POST /billing/api/model-rates).
DEFAULT_MODEL_RATES: dict[str, tuple[float, float, float, float, float]] = {
    "claude-fable-5-2": (8.0, 40.0, 10.0, 16.0, 0.20),
    "claude-mythos-5-2": (8.0, 40.0, 10.0, 16.0, 0.20),
    "claude-fable-5-1": (10.0, 50.0, 12.5, 20.0, 0.25),
    "claude-mythos-5-1": (10.0, 50.0, 12.5, 20.0, 0.25),
    "claude-fable-5": (10.0, 50.0, 12.5, 20.0, 1.0),
    "claude-mythos-5": (10.0, 50.0, 12.5, 20.0, 1.0),
    "claude-opus-5-5": (4.0, 20.0, 5.0, 8.0, 0.20),
    "claude-opus-5": (5.0, 25.0, 6.25, 10.0, 0.50),
    "claude-opus-4-8": (5.0, 25.0, 6.25, 10.0, 0.50),   # "Opus 5 ... at Opus 4.8's pricing"
    "claude-sonnet-5-5": (2.0, 10.0, 2.5, 4.0, 0.10),   # read is 0.05x input
    "claude-sonnet-5": (2.0, 10.0, 2.5, 4.0, 0.20),
    "claude-sonnet-4-6": (3.0, 15.0, 3.75, 6.0, 0.30),
    "claude-haiku-5-5": (0.10, 0.50, 0.125, 0.20, 0.01),
    "claude-haiku-4-5": (1.0, 5.0, 1.25, 2.0, 0.10),
}

# Haiku 5.5 is priced by prompt size: $0.10/$0.50 up to 100K prompt tokens,
# $0.50/$2.50 above, caching at the same multiples. A usage row carries a
# ``long_ctx`` flag (its prompt — input + cache writes + reads — over 100K).
LONG_CONTEXT_TOKENS = 100_000
LONG_CONTEXT_RATES: dict[str, tuple[float, float, float, float, float]] = {
    "claude-haiku-5-5": (0.50, 2.50, 0.625, 1.0, 0.05),
}

# Fast mode bills at a multiple of the standard rate: Opus 5.5 $8/$40 against
# $4/$20, Opus 5 $10/$50 against $5/$25 ("2x the standard price"), Fable and
# Mythos 5.2 $16/$80 against $8/$40 (the skill's Fast Mode section; Messages
# API only, which is what Claude Code and claude-cli call). Only input
# and output are stated; the multiple is applied to the cache rates too
# because the source defines those as multiples of the base input price
# (shared/prompt-caching.md "Economics"), so doubling the base doubles them.
# Fast usage on any other model (Opus 4.8, a retired Opus 4.6 fast id) has
# no stated price, so it is unpriced.
SPEED_MULTIPLIER: dict[str, dict[str, float]] = {
    "fast": {"claude-opus-5-5": 2.0, "claude-opus-5": 2.0,
             "claude-fable-5-2": 2.0, "claude-mythos-5-2": 2.0},
}

# Daemon provider → the subscription plan that covers it. A provider absent
# here is billed per call and its cost is real ("actual").
PLAN_PROVIDERS = {"claude-cli": "claude", "codex": "codex"}

# Transcript source → plan. Both coding agents run on a subscription here.
SOURCE_PLANS = {"claude-code": "claude", "codex": "codex"}

# One scan pass reads at most this many bytes before handing rows back to
# the event loop to write, so a first ingest over gigabytes of transcripts
# commits in slices instead of holding everything in memory.
SCAN_BATCH_BYTES = 64 * 1024 * 1024
# One read from one file is capped too: Codex rollouts reach gigabytes, and a
# file larger than this is finished over several passes.
SCAN_CHUNK_BYTES = 32 * 1024 * 1024

# The LAST id, so a continued rollout `rollout-<time>-<thread>_<segment>.jsonl`
# keeps its own segment id: the file's key (`codex_state`, `codex_day_usage`,
# `codex_file_modes`). Giving every segment the thread's id would let a
# re-read of one segment delete its siblings' usage. Usage itself joins the
# thread through each response's own `thread_id` (`parse_codex_lines`).
_CODEX_SESSION_RE = re.compile(
    r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.jsonl(?:\.zst)?$", re.I
)
_CODEX_SEGMENT_RE = re.compile(r"[0-9a-f]{12}_[0-9a-f]{8}-[0-9a-f-]{27}\.jsonl(?:\.zst)?$", re.I)
# session_meta keys that say a rollout copies another's history, and so may
# open with its running total: a segment (history_base), a sub-agent
# (parent_thread_id, on 50 of 145 live rollouts 2026-11-09; 2 had a copied
# total before their first response) or a fork (forked_from_id).
_CODEX_CONTINUATION_KEYS = ("history_base", "parent_thread_id", "forked_from_id",
                            "subagent_history_start_ordinal")
# A Codex thread id is a UUIDv7, whose first 8 characters are a timestamp
# shared by every thread opened in the same ~65 s, so its sid8 is its LAST 8
# (tag_for_id again; a test pins the two together).
_UUID7 = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[0-9a-f]{4}-[0-9a-f]{12}")

_SCHEMA = """
    CREATE TABLE IF NOT EXISTS llm_usage (
        source TEXT NOT NULL,
        msg_id TEXT NOT NULL,
        session_id TEXT NOT NULL DEFAULT '',
        ts TEXT NOT NULL DEFAULT '',
        date TEXT NOT NULL DEFAULT '',
        cwd TEXT NOT NULL DEFAULT '',
        model TEXT NOT NULL DEFAULT '',
        speed TEXT NOT NULL DEFAULT '',
        in_tok INTEGER NOT NULL DEFAULT 0,
        out_tok INTEGER NOT NULL DEFAULT 0,
        cw5m_tok INTEGER NOT NULL DEFAULT 0,
        cw1h_tok INTEGER NOT NULL DEFAULT 0,
        cr_tok INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (source, msg_id)
    );
    CREATE INDEX IF NOT EXISTS idx_llm_usage_date ON llm_usage(date);
    CREATE TABLE IF NOT EXISTS codex_day_usage (
        session_id TEXT NOT NULL,
        date TEXT NOT NULL,
        ts TEXT NOT NULL DEFAULT '',
        cwd TEXT NOT NULL DEFAULT '',
        model TEXT NOT NULL DEFAULT '',
        in_tok INTEGER NOT NULL DEFAULT 0,
        out_tok INTEGER NOT NULL DEFAULT 0,
        cr_tok INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (session_id, date)
    );
    CREATE TABLE IF NOT EXISTS codex_state (
        session_id TEXT PRIMARY KEY,
        in_tok INTEGER NOT NULL DEFAULT 0,
        out_tok INTEGER NOT NULL DEFAULT 0,
        cr_tok INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS codex_file_modes (
        session_id TEXT PRIMARY KEY,
        responses INTEGER NOT NULL DEFAULT 0,
        continued INTEGER NOT NULL DEFAULT 0,
        session TEXT NOT NULL DEFAULT ''
    );
    CREATE TABLE IF NOT EXISTS usage_meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL DEFAULT ''
    );
    CREATE TABLE IF NOT EXISTS ingest_files (
        path TEXT PRIMARY KEY,
        size INTEGER NOT NULL DEFAULT 0,
        offset INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS session_tags (
        session TEXT PRIMARY KEY,
        project TEXT NOT NULL,
        tagged_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS model_rate_overrides (
        pattern TEXT PRIMARY KEY,
        in_rate REAL NOT NULL,
        out_rate REAL NOT NULL,
        cw5m_rate REAL NOT NULL,
        cw1h_rate REAL NOT NULL,
        cr_rate REAL NOT NULL
    );
    CREATE TABLE IF NOT EXISTS app_plan_stats (
        date TEXT NOT NULL,
        app TEXT NOT NULL,
        plan TEXT NOT NULL,
        calls INTEGER NOT NULL DEFAULT 0,
        tokens INTEGER NOT NULL DEFAULT 0,
        api_equiv_cost REAL NOT NULL DEFAULT 0.0,
        PRIMARY KEY (date, app, plan)
    );
"""


def init_usage_tables(db) -> None:
    """Create the ingest tables. Idempotent; caller owns the commit."""
    db.executescript(_SCHEMA)
    ensure_column(db, "codex_file_modes", "session", "TEXT NOT NULL DEFAULT ''")


# ── Pure: pricing ─────────────────────────────────────────────────────


_SNAPSHOT_SUFFIX = re.compile(r"(-\d{8}(?!\d).*|[\[@].*)?")


def rate_for(model: str, rates: dict) -> tuple | None:
    """The rate tuple for ``model``, or None.

    A pattern matches the model id itself or a variant of it: a dated
    snapshot (``claude-haiku-4-5-20251001``) or a bracketed/``@`` suffix
    (``claude-opus-4-6[1m]``). It does not match a different version that
    merely shares the prefix — ``claude-opus-5`` does not price
    ``claude-opus-5-1``, which stays unpriced until it has a rate.
    """
    model = (model or "").strip().lower()
    if not model:
        return None
    best = None
    for pattern, rate in rates.items():
        p = pattern.lower()
        if (model.startswith(p) and _SNAPSHOT_SUFFIX.fullmatch(model[len(p):])
                and (best is None or len(p) > len(best[0]))):
            best = (p, rate)
    return best[1] if best else None


def price_tokens(
    model: str, in_tok: int, out_tok: int, cw5m: int, cw1h: int, cr: int,
    rates: dict, speed: str = "", long_ctx: bool = False,
) -> float | None:
    """API-equivalent USD for usage on one model, or None when it is unpriced.

    ``long_ctx`` selects the over-100K-prompt tier where a model has one. A
    non-standard ``speed`` with no stated multiplier for the model is
    unpriced rather than priced at the standard rate (an under-count).
    """
    rate = (rate_for(model, LONG_CONTEXT_RATES) if long_ctx else None) or rate_for(model, rates)
    if rate is None:
        return None
    mult = 1.0
    speed = (speed or "").lower()
    if speed and speed != "standard":
        mult = rate_for(model, SPEED_MULTIPLIER.get(speed, {}))
        if mult is None:
            return None
    r_in, r_out, r_cw5, r_cw1h, r_cr = rate
    usd = (in_tok * r_in + out_tok * r_out + cw5m * r_cw5 + cw1h * r_cw1h + cr * r_cr) / 1e6
    return usd * mult


def allocate_fee(monthly_fee: float, weights: dict[str, float]) -> dict[str, float]:
    """Split ``monthly_fee`` across keys in proportion to ``weights``.

    Zero or negative total weight allocates nothing (there is no usage to
    split by) rather than dividing by zero or handing the fee to one key.
    """
    total = sum(w for w in weights.values() if w > 0)
    if monthly_fee <= 0 or total <= 0:
        return {}
    return {k: monthly_fee * w / total for k, w in weights.items() if w > 0}


def month_fractions(since: str, until: str) -> dict[str, float]:
    """``{"YYYY-MM": share of that month's days inside since..until}``.

    A plan fee pays for a whole month, so a window holding 11 of October's
    31 days carries 11/31 of October's fee — not all of it, which would put
    a full month's fee on the first day of a month-to-date report and two
    fees on a window spanning two half-months. Inclusive on both ends.
    """
    try:
        d0, d1 = date.fromisoformat(since[:10]), date.fromisoformat(until[:10])
    except ValueError:
        return {}
    out: dict[str, float] = {}
    y, m = d0.year, d0.month
    while (y, m) <= (d1.year, d1.month):
        days = calendar.monthrange(y, m)[1]
        lo = d0.day if (y, m) == (d0.year, d0.month) else 1
        hi = d1.day if (y, m) == (d1.year, d1.month) else days
        out[f"{y:04d}-{m:02d}"] = max(0, hi - lo + 1) / days
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


# ── Pure: transcript parsing ──────────────────────────────────────────


def _local_date(ts: str) -> str:
    """ISO timestamp (UTC 'Z' or offset) → local calendar date, '' if unparseable."""
    if not ts:
        return ""
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return ts[:10] if len(ts) >= 10 else ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone().date().isoformat()


def _int(v) -> int:
    try:
        return max(0, int(v or 0))
    except (TypeError, ValueError):
        return 0


def parse_claude_line(line: bytes | str) -> dict | None:
    """One Claude Code transcript line → a usage record, or None.

    Only assistant lines carrying ``message.usage`` count. The same message id
    appears on several lines (one per content block) with identical usage, so
    the caller keys records on ``msg_id`` — summing lines over-counts ~2.5x.
    ``<synthetic>`` messages are local placeholders with no billed usage.
    """
    if isinstance(line, bytes):
        if b'"usage"' not in line or b'"assistant"' not in line:
            return None
        line = line.decode("utf-8", errors="replace")
    elif '"usage"' not in line:
        return None
    try:
        o = json.loads(line)
    except ValueError:
        return None
    if not isinstance(o, dict) or o.get("type") != "assistant":
        return None
    m = o.get("message")
    if not isinstance(m, dict):
        return None
    u = m.get("usage")
    mid = m.get("id")
    model = str(m.get("model") or "")
    if not isinstance(u, dict) or not mid or model == "<synthetic>":
        return None
    cc = u.get("cache_creation") if isinstance(u.get("cache_creation"), dict) else None
    if cc is not None:
        cw5m = _int(cc.get("ephemeral_5m_input_tokens"))
        cw1h = _int(cc.get("ephemeral_1h_input_tokens"))
    else:
        cw5m, cw1h = _int(u.get("cache_creation_input_tokens")), 0
    ts = str(o.get("timestamp") or "")
    return {
        "source": "claude-code",
        "msg_id": str(mid),
        "session_id": str(o.get("sessionId") or ""),
        "ts": ts,
        "date": _local_date(ts),
        "cwd": str(o.get("cwd") or ""),
        "model": model,
        "speed": str(u.get("speed") or ""),
        "in_tok": _int(u.get("input_tokens")),
        "out_tok": _int(u.get("output_tokens")),
        "cw5m_tok": cw5m,
        "cw1h_tok": cw1h,
        "cr_tok": _int(u.get("cache_read_input_tokens")),
    }


def _codex_total(r: dict) -> int:
    return r["in_tok"] + r["out_tok"] + r["cr_tok"]


def parse_codex_lines(lines: list, session_id: str) -> list[dict]:
    """Codex rollout lines → per-response usage and running token totals.

    A newer rollout writes a ``token_usage_record`` per model response: that
    call's own usage, its ``response_id`` and its ``thread_id``. Each becomes a
    ``kind: "response"`` record keyed ``resp:<response_id>`` under the thread;
    ``file_sid`` names the file it came from. This is what makes a continued
    thread count once: a segment file ``…_<segment>.jsonl`` opens with the
    thread's running total so far, inherited from the point it branched from
    (``history_base``, which may lie before its parent's end), so no
    running-total baseline is right, while each response is in exactly one
    file. Measured 2026-11-09 on thread 01a13e53: per-response 16.1M tokens,
    running totals summed per file 31.6M. A session_meta naming another
    rollout it copies (``_CODEX_CONTINUATION_KEYS``) yields a
    ``kind: "continued"`` marker for the writer.

    Running totals after a slice's first response are not returned: from
    there the file is counted by responses. Those before it are, because a
    rollout begun on an older Codex switches part-way (one live file had 490
    snapshots first), and dropping them would lose that usage
    (``_write_codex`` decides which survive).

    ``token_count.info.total_token_usage`` is a running total, so summing the
    snapshots would count every turn many times; the writer turns successive
    snapshots into increments (``_write_codex_days``) and dates each to its
    own day, so a session spanning weeks or a month boundary is not charged
    to its last day. The total can also DROP: in about a quarter of the
    largest rollouts it restarts near zero part-way through with time still
    moving forward (measured 2026-10-11, 16 of the 60 largest files), i.e. a
    fresh counter — so a snapshot below the one before it is kept, and the
    writer counts it from zero rather than as no growth. Snapshots are
    collapsed to the last per day between drops; nothing is lost by that,
    since growth between two kept snapshots is the sum of the steps between —
    except across a drop, which is why a snapshot after one carries ``reset``.
    OpenAI reports cached input inside ``input_tokens``; it is split out so
    cache reads price at the cache rate. ``cwd``/``model`` may be absent from
    a later slice (session_meta is the first line); the writer keeps the
    stored value then.
    """
    snaps: list[dict] = []
    responses: list[dict] = []
    by_response = False
    cwd = model = ""
    for raw in lines:
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", errors="replace")
        if not raw.strip():
            continue
        try:
            o = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(o, dict):
            continue
        p = o.get("payload") if isinstance(o.get("payload"), dict) else {}
        kind = o.get("type")
        if kind in ("session_meta", "turn_context"):
            cwd = str(p.get("cwd") or cwd)
            model = str(p.get("model") or model)
            if kind == "session_meta":
                responses.append(codex_file_marker(
                    session_id, copies=any(p.get(k) is not None for k in _CODEX_CONTINUATION_KEYS),
                    session=str(p.get("session_id") or "")))
            continue
        if kind == "token_usage_record":
            rec = _codex_response(o, p, session_id, cwd, model)
            if rec:
                responses.append(rec)
                by_response = True
            continue
        if by_response:
            continue  # counted by its responses from here on
        if kind != "event_msg" or p.get("type") != "token_count":
            continue
        info = p.get("info") if isinstance(p.get("info"), dict) else {}
        tot = info.get("total_token_usage")
        if not isinstance(tot, dict):
            continue
        cached = _int(tot.get("cached_input_tokens"))
        ts = str(o.get("timestamp") or "")
        day = _local_date(ts)
        if not day:
            continue
        snap = {
            "source": "codex",
            "session_id": session_id,
            "ts": ts,
            "date": day,
            "in_tok": max(0, _int(tot.get("input_tokens")) - cached),
            "out_tok": _int(tot.get("output_tokens")),
            "cr_tok": cached,
            "cwd": cwd,
            "model": model,
        }
        turn = info.get("last_token_usage")
        if isinstance(turn, dict):  # the total less this turn: what came before it
            t_cached = _int(turn.get("cached_input_tokens"))
            snap["base"] = {
                "in_tok": max(0, snap["in_tok"] - max(0, _int(turn.get("input_tokens")) - t_cached)),
                "out_tok": max(0, snap["out_tok"] - _int(turn.get("output_tokens"))),
                "cr_tok": max(0, cached - t_cached),
            }
        last = snaps[-1] if snaps else None
        snap["reset"] = bool(last) and _codex_total(snap) < _codex_total(last)
        # Collapse into the previous snapshot only when that adds no drop it
        # would hide: never the slice's first (the writer compares it with
        # the previous slice), and carry a reset flag onto its replacement.
        if (last and len(snaps) > 1 and last["date"] == day and not snap["reset"]):
            snap["reset"] = last["reset"]
            snaps[-1] = snap
        else:
            snaps.append(snap)
    return snaps + responses


def codex_file_marker(file_sid: str, *, copies: bool, session: str = "") -> dict:
    """What a file says about itself. ``copies``: it continues another's
    history, so its running totals open with usage counted there. ``session``:
    the session its session_meta names, which its usage is filed under."""
    return {"source": "codex", "kind": "continued", "session_id": file_sid,
            "file_sid": file_sid, "copies": copies, "session": session}


def _codex_response(o: dict, p: dict, file_sid: str, cwd: str, model: str) -> dict | None:
    """One ``token_usage_record`` → a per-response usage record, or None."""
    u = p.get("usage") if isinstance(p.get("usage"), dict) else None
    ts = str(o.get("timestamp") or "")
    day = _local_date(ts)
    if u is None or not day:
        return None
    rid = str(p.get("response_id") or "")
    if not rid:  # no id to count it once by: key it to its place in this file
        rid = f"{file_sid}:{o.get('ordinal', '')}:{ts}"
    cached = _int(u.get("cached_input_tokens"))
    return {
        "source": "codex",
        "kind": "response",
        "msg_id": f"resp:{rid}",
        "session_id": str(p.get("session_id") or p.get("thread_id") or file_sid),
        "file_sid": file_sid,
        "ts": ts,
        "date": day,
        "cwd": cwd,
        "model": model,
        "speed": "",
        "in_tok": max(0, _int(u.get("input_tokens")) - cached),
        "out_tok": _int(u.get("output_tokens")),
        "cw5m_tok": 0,
        "cw1h_tok": 0,
        "cr_tok": cached,
    }


def codex_session_id(path: Path) -> str:
    m = _CODEX_SESSION_RE.search(path.name)
    return m.group(1) if m else path.stem


def read_new_lines(path: Path, offset: int, max_bytes: int = SCAN_CHUNK_BYTES) -> tuple[list[bytes], int, int]:
    """Complete lines appended to ``path`` since ``offset``, at most ``max_bytes``.

    Returns (lines, new_offset, size). A file smaller than ``offset`` was
    rewritten, so it is re-read from 0. A trailing line with no newline is
    still being written and is left for the next pass — unless the read was
    capped and holds no newline at all (one line longer than the cap, e.g. an
    inlined image), which is skipped so the file cannot stall forever.
    """
    size = path.stat().st_size
    if size < offset:
        offset = 0
    if size == offset:
        return [], offset, size
    want = min(size - offset, max_bytes)
    with open(path, "rb") as f:
        f.seek(offset)
        data = f.read(want)
    cut = data.rfind(b"\n")
    if cut < 0:
        return [], offset + (len(data) if want < size - offset else 0), size
    return data[: cut + 1].splitlines(), offset + cut + 1, size


def discover_files(claude_root: Path | None, codex_root: Path | None) -> list[tuple[str, Path]]:
    """Every transcript file under the two roots, tagged with its source.

    Codex compresses older rollouts to ``.jsonl.zst``; with zstandard
    installed those are read too, unless the ``.jsonl`` itself is still there.
    On 2026-11-09, 437 of 1828 archives had been compressed before billing
    ever read them, so skipping archives loses whole sessions.
    """
    out: list[tuple[str, Path]] = []
    if claude_root and claude_root.is_dir():
        out += [("claude-code", p) for p in claude_root.glob("*/*.jsonl")]
        out += [("claude-code", p) for p in claude_root.glob("*/*/subagents/*.jsonl")]
    if codex_root and codex_root.is_dir():
        live = list(codex_root.rglob("rollout-*.jsonl"))
        out += [("codex", p) for p in live]
        if _zstd is not None:
            names = {p.name for p in live}
            out += [("codex", p) for p in codex_root.rglob("rollout-*.jsonl.zst")
                    if p.name[:-4] not in names]
    return out


def read_codex_archive(path: Path, sid: str) -> tuple[list[dict], int]:
    """A whole archived rollout → (records, bytes decompressed).

    Read in one go: an archive is a finished file and cannot be seeked by
    offset. A damaged one raises, so nothing half-read is ever written. That
    includes one cut short: zstandard's ``stream_reader`` ends such a stream
    with no error and no data (measured 2026-11-09), so the frame's own end
    marker (``eof``) is what says the file was all there.
    """
    seen = 0

    def lines():
        nonlocal seen
        d, rest, open_frame = _zstd.ZstdDecompressor().decompressobj(), b"", False
        with open(path, "rb") as fh:
            while chunk := fh.read(1 << 20):
                while chunk:
                    out = d.decompress(chunk)
                    open_frame = not d.eof
                    chunk = d.unused_data if d.eof else b""
                    if d.eof:  # another frame may follow
                        d = _zstd.ZstdDecompressor().decompressobj()
                    seen += len(out)
                    *whole, rest = (rest + out).split(b"\n")
                    yield from whole
        if open_frame:
            raise ValueError("archive ends mid-frame (cut short?)")
        if rest:
            yield rest

    recs = parse_codex_lines(lines(), sid)
    if not seen:
        raise ValueError("archive holds no data")
    return recs, seen


@dataclass
class ScanBatch:
    records: list[dict] = field(default_factory=list)
    file_states: dict[str, tuple[int, int]] = field(default_factory=dict)  # path → (size, offset)
    errors: list[str] = field(default_factory=list)
    done: bool = True
    bytes_read: int = 0
    restarted: set[str] = field(default_factory=set)  # codex sessions re-read from 0


def scan_batch(
    files: list[tuple[str, Path]], states: dict[str, tuple[int, int]],
    max_bytes: int = SCAN_BATCH_BYTES, chunk_bytes: int = SCAN_CHUNK_BYTES,
) -> ScanBatch:
    """Read new lines from changed files until ``max_bytes`` is spent.

    Pure apart from file reads — runs in a worker thread and never touches the
    DB. ``done`` is False when the byte budget ran out with files still
    pending, or when a file's read hit ``chunk_bytes`` with more of it left;
    the caller writes this batch and calls again, so one ingest finishes
    every file rather than leaving a large one part-read until the next.
    """
    batch = ScanBatch()
    for source, path in files:
        key = str(path)
        prev_size, prev_off = states.get(key, (0, 0))
        try:
            size = path.stat().st_size
        except OSError as e:
            batch.errors.append(f"{path.name}: {e}")
            continue
        if key in states and size == prev_size and size == prev_off:
            continue  # unchanged since the last pass
        if batch.bytes_read >= max_bytes:
            batch.done = False
            break
        if source == "codex" and path.name.endswith(".zst"):
            sid = codex_session_id(path)
            try:
                recs, seen = read_codex_archive(path, sid)
            except (OSError, ValueError, _zstd.ZstdError) as e:  # report; retry next pass
                batch.errors.append(f"{path.name}: {type(e).__name__}: {e}")
                batch.bytes_read += size  # it was still read: charge the budget
                continue
            batch.bytes_read += seen
            batch.restarted.add(sid)  # the whole file: its totals start over
            if _CODEX_SEGMENT_RE.search(path.name):
                batch.records.append(codex_file_marker(sid, copies=True))
            batch.records += recs
            batch.file_states[key] = (size, size)
            continue
        try:
            lines, new_off, size = read_new_lines(path, prev_off, chunk_bytes)
        except OSError as e:
            batch.errors.append(f"{path.name}: {e}")
            continue
        start = prev_off if size >= prev_off else 0
        batch.bytes_read += new_off - start
        if size - start > chunk_bytes and new_off > start:
            batch.done = False  # capped: the rest of this file is still unread
        if source == "codex":
            sid = codex_session_id(path)
            if start == 0 and prev_off > 0:  # rewritten: its totals start over
                batch.restarted.add(sid)
            if _CODEX_SEGMENT_RE.search(path.name):
                batch.records.append(codex_file_marker(sid, copies=True))
            batch.records += parse_codex_lines(lines, sid)
        else:
            for line in lines:
                rec = parse_claude_line(line)
                if rec:
                    batch.records.append(rec)
        batch.file_states[key] = (size, new_off)
    return batch


# ── Pure: project resolution + MV ledgers ─────────────────────────────


def repo_name(cwd: str, cache: dict[str, str]) -> str:
    """The basename of the nearest git work tree holding ``cwd``, else of ``cwd``."""
    if not cwd:
        return "(unknown)"
    if cwd in cache:
        return cache[cwd]
    p = Path(cwd)
    name = p.name or cwd
    try:
        for d in [p, *p.parents]:
            if (d / ".git").exists():
                name = d.name or name
                break
    except OSError:
        pass
    cache[cwd] = name
    return name


def session_matches(session_id: str, key: str) -> bool:
    """Whether ``key`` names ``session_id``: a prefix of it (a full id, or the
    8-char sid a Claude status line shows), or for a Codex thread the sid8,
    which is its last 8 characters. An 8-char prefix of a Codex id is a
    shared timestamp, so it names no one thread and matches nothing."""
    sid, key = (session_id or "").lower(), (key or "").strip().lstrip("#").lower()
    if not sid or not key:
        return False
    if len(key) == 8 and _UUID7.fullmatch(sid):
        return sid.endswith(key)
    return sid.startswith(key)


def tag_for(session_id: str, tags: dict[str, str]) -> str | None:
    """The project a session was tagged with. A tag key may be a full id or
    the session's sid8 (``session_matches``); the longest match wins."""
    if not session_id:
        return None
    best = None
    for key, project in tags.items():
        if session_matches(session_id, key) and (best is None or len(key) > len(best[0])):
            best = (key, project)
    return best[1] if best else None


# A bare number, optionally with a credit unit ("0 Flow", "20 點",
# "10 credits"). Any other word after it ("1 次月下載", a download) is not
# credits.
_LEDGER_CREDITS = re.compile(r"(-?\d+(?:\.\d+)?)\s*(?:點|點數|credits?|Flow)?")
_LEDGER_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


# The charge column's header, Chinese or English ledgers alike.
_CHARGE_HEADERS = ("實扣", "實扣點數", "實扣點", "Charged", "Charged credits")
_DATE_HEADERS = ("日期", "Date")


def _ledger_charge_col(cells: list[str]) -> tuple[int, int, int] | None:
    """Where the 實扣 figure sits in a table header: ``(column, part, parts)``.

    A header cell may be 實扣 (``Charged`` in an English ledger) alone or a ／-joined group (``報價／實扣／退款``,
    ``報價／實扣／退款點數``) whose rows hold the matching ``0／20／0``. A cell
    that only mentions 實扣 in prose (a summary row such as
    ``Flow 製作記錄累計承諾點數``) is not a header.
    """
    for i, c in enumerate(cells):
        parts = [x.strip() for x in c.split("／")]
        for k, part in enumerate(parts):
            if part in _CHARGE_HEADERS:
                return i, k, len(parts)
    return None


def _ledger_cell_charge(cell: str, part: int, parts: int) -> tuple[str, float]:
    """``("credits", n)``, ``("none", 0)`` for no charge, or ``("unknown", 0)``."""
    text = cell.replace(",", "")
    if parts > 1:
        pieces = [x.strip() for x in re.split(r"[（(]", text, maxsplit=1)[0].split("／")]
        if len(pieces) != parts:
            return "unknown", 0.0
        head = pieces[part]
    else:
        head = re.split(r"[（(]", text, maxsplit=1)[0].strip()
    if head in ("—", "-", "–", "——"):
        return "none", 0.0
    m = _LEDGER_CREDITS.fullmatch(head)
    if m:
        return "credits", float(m.group(1))
    return "unknown", 0.0


def parse_mv_ledger(text: str, since: str = "", until: str = "") -> dict:
    """Sum the 實扣 (actual charge) figures of an MV cost-ledger's tables.

    Returns ``{"credits", "entries", "unknown_entries", "undated_entries",
    "charge_tables"}`` — ``charge_tables`` 0 means the ledger has no per-row
    charge table at all (only summary prose), which the caller reports.
    A figure counts as credits only when it is a bare number (a trailing
    note in （…） is allowed: ``20（已核：100→80）``). "—" is no charge.
    Anything else — 未知, 未核, （提交後核）, ``1 次月下載`` (a download, not
    credits) — is an entry with no credit figure: counted, never summed.
    With a window, a row is kept only when its date — the 日期 column, or
    else the first date written in a cell before the charge (``batch-01
    （2026-09-16 00:35…）``) — falls inside ``since``..``until``. A row with
    a charge or an unknown figure but no date is counted as undated, never
    silently placed in or out of the window; an undated row with no charge
    is nothing to place and is skipped. Tables with no 實扣 header are
    ignored (the ledger also carries a two-column 項目/記錄 summary).
    """
    credits = 0.0
    entries = unknown = undated = tables = 0
    loc = dcol = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line.startswith("|"):
            loc = dcol = None
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if loc is None:
            loc = _ledger_charge_col(cells)
            dcol = next((cells.index(h) for h in _DATE_HEADERS if h in cells), None) if loc else None
            tables += bool(loc)
            continue
        if all(set(c) <= set("-: ") for c in cells):
            continue  # the |---| separator row
        col, part, parts = loc
        if col >= len(cells):
            continue
        kind, amount = _ledger_cell_charge(cells[col], part, parts)
        if since or until:
            where = [cells[dcol]] if dcol is not None and dcol < len(cells) else cells[:col]
            m_day = next((m for m in (_LEDGER_DATE.search(c) for c in where) if m), None)
            if not m_day:
                if kind != "none":
                    undated += 1
                continue
            day = m_day.group(0)
            if (since and day < since) or (until and day > until):
                continue
        entries += 1
        if kind == "credits":
            credits += amount
        elif kind == "unknown":
            unknown += 1
    return {"credits": credits, "entries": entries, "unknown_entries": unknown,
            "undated_entries": undated, "charge_tables": tables}


LEDGER_SUFFIX = "-mv-cost-ledger.md"


def mv_project_name(path: str) -> str:
    stem = Path(path).name
    for suffix in (LEDGER_SUFFIX, ".md"):
        if stem.endswith(suffix):
            stem = stem[: -len(suffix)]
            break
    return f"mv:{stem}"


# ── Pure: the ranking ─────────────────────────────────────────────────


def _blank_row(project: str) -> dict:
    return {
        "project": project, "sessions": set(), "in_tok": 0, "out_tok": 0,
        "cache_tok": 0, "actual_usd": 0.0, "api_equiv_usd": 0.0,
        "fee_share_usd": 0.0, "other_usd": 0.0, "other_credits_unpriced": 0.0,
        "unknown_entries": 0, "undated_entries": 0, "unpriced_tokens": 0, "plans": set(),
    }


def build_project_report(
    usage_rows: list[dict], daemon_rows: list[dict], plan_rows: list[dict],
    ledger_rows: list[dict], tags: dict[str, str], rates: dict,
    plan_fees: dict[str, float], credit_usd: float | None,
    repo_cache: dict[str, str] | None = None,
    month_share: dict[str, float] | None = None,
) -> list[dict]:
    """Rank projects by cost at list price (``rank_usd``), highest first.

    - ``usage_rows``: aggregated ``llm_usage`` rows (source, session_id, cwd,
      model, speed, month, token sums).
    - ``daemon_rows``: ``{app, cost}`` — real per-call spend inside the daemon.
    - ``plan_rows``: ``{app, plan, month, tokens, api_equiv_cost}`` — daemon
      calls covered by a plan.
    - ``ledger_rows``: ``{project, credits, unknown_entries}`` from MV ledgers.
    - ``plan_fees``: monthly fee per plan; each month's fee splits across the
      projects that used that plan that month, by API-equivalent cost.
    - ``month_share``: the share of each month's fee that falls inside the
      report window (``month_fractions``); a month absent from it counts in
      full, which is what a caller without a window wants.

    ``total_usd`` = actual + fee share + other: the money for the window.
    API-equivalent is reported beside it, not added: it is what the same
    tokens would cost on the API, not money spent.

    The ranking uses ``rank_usd`` = API-equivalent + other, which prices
    subscription and per-token use the same way. Sorting by ``total_usd``
    would put a few cents of per-call spend above thousands of dollars of
    subscription work whenever no plan fee is set, and would make the order
    depend on a setting rather than on the work.
    """
    repo_cache = {} if repo_cache is None else repo_cache
    rows: dict[str, dict] = {}
    weights: dict[tuple[str, str], dict[str, float]] = {}  # (plan, month) → project → usd
    tok_weights: dict[tuple[str, str], dict[str, float]] = {}  # same, by tokens

    def row(project: str) -> dict:
        if project not in rows:
            rows[project] = _blank_row(project)
        return rows[project]

    for u in usage_rows:
        project = tag_for(u.get("session_id", ""), tags) or repo_name(u.get("cwd", ""), repo_cache)
        r = row(project)
        if u.get("session_id"):
            r["sessions"].add(u["session_id"])
        r["in_tok"] += u["in_tok"]
        r["out_tok"] += u["out_tok"]
        r["cache_tok"] += u["cw5m_tok"] + u["cw1h_tok"] + u["cr_tok"]
        usd = price_tokens(u.get("model", ""), u["in_tok"], u["out_tok"], u["cw5m_tok"],
                           u["cw1h_tok"], u["cr_tok"], rates, u.get("speed", ""),
                           bool(u.get("long_ctx")))
        plan = SOURCE_PLANS.get(u.get("source", ""))
        tokens = u["in_tok"] + u["out_tok"] + u["cw5m_tok"] + u["cw1h_tok"] + u["cr_tok"]
        if plan:
            tw = tok_weights.setdefault((plan, u.get("month", "")), {})
            tw[project] = tw.get(project, 0.0) + tokens
        if usd is None:
            r["unpriced_tokens"] += tokens
            if plan:
                r["plans"].add(plan)
            continue
        r["api_equiv_usd"] += usd
        if plan:
            r["plans"].add(plan)
            w = weights.setdefault((plan, u.get("month", "")), {})
            w[project] = w.get(project, 0.0) + usd
        else:
            r["actual_usd"] += usd

    for d in daemon_rows:
        cost = float(d.get("cost") or 0)
        if cost > 0:
            r = row(f"daemon:{d['app']}")
            r["actual_usd"] += cost
            r["api_equiv_usd"] += cost

    for p in plan_rows:
        project = f"daemon:{p['app']}"
        r = row(project)
        equiv = float(p.get("api_equiv_cost") or 0)
        r["api_equiv_usd"] += equiv
        r["plans"].add(p["plan"])
        if equiv > 0:
            w = weights.setdefault((p["plan"], p.get("month", "")), {})
            w[project] = w.get(project, 0.0) + equiv
        tw = tok_weights.setdefault((p["plan"], p.get("month", "")), {})
        tw[project] = tw.get(project, 0.0) + float(p.get("tokens") or 0)

    # Split each plan-month's fee (the window's share of it) by API-equivalent
    # cost; a plan-month whose models are all unpriced (no rate known) splits
    # by tokens instead, so the fee still lands somewhere rather than
    # vanishing. A plan-month with SOME priced usage splits by price alone,
    # so a project there on unpriced models only gets no fee share — its
    # tokens still show as ``unpriced_tokens``, which is the signal to set a
    # rate for that model.
    share = month_share or {}
    for key in set(weights) | set(tok_weights):
        plan, month = key
        fee = float(plan_fees.get(plan) or 0) * share.get(month, 1.0)
        w = weights.get(key) or tok_weights.get(key) or {}
        for project, amount in allocate_fee(fee, w).items():
            rows[project]["fee_share_usd"] += amount

    for led in ledger_rows:
        credits = float(led.get("credits") or 0)
        # A ledger whose rows in the period cost nothing and hide nothing
        # (all local work, 0 credits, no unknown or undated figure) is not a
        # cost: it would only add $0.00 rows to the end of the table, crowding
        # out the other zero-dollar rows that do say something (a project
        # whose tokens are all on models with no rate).
        if not (credits or led.get("unknown_entries") or led.get("undated_entries")):
            continue
        r = row(led["project"])
        if credit_usd is not None:
            r["other_usd"] += credits * credit_usd
        else:
            r["other_credits_unpriced"] += credits
        r["unknown_entries"] += int(led.get("unknown_entries") or 0)
        r["undated_entries"] += int(led.get("undated_entries") or 0)

    # A daemon app's tokens come from its daily totals, which already hold
    # both its per-call and its plan calls — added once, here, for every
    # daemon row that made it into the ranking.
    for d in daemon_rows:
        r = rows.get(f"daemon:{d['app']}")
        if r is not None:
            r["in_tok"] += int(d.get("tokens") or 0)

    out = []
    for r in rows.values():
        r["sessions"] = len(r["sessions"])
        r["plans"] = sorted(r["plans"])
        r["total_usd"] = r["actual_usd"] + r["fee_share_usd"] + r["other_usd"]
        r["rank_usd"] = r["api_equiv_usd"] + r["other_usd"]
        r["other_credits_unpriced"] = round(r["other_credits_unpriced"], 4)
        for k in ("actual_usd", "api_equiv_usd", "fee_share_usd", "other_usd", "total_usd",
                  "rank_usd"):
            r[k] = round(r[k], 4)
        out.append(r)
    out.sort(key=lambda r: (-r["rank_usd"], -r["total_usd"], r["project"]))
    return out


def _usd(v: float) -> str:
    return "<$0.01" if 0 < v < 0.005 else f"${v:,.2f}"


def _tokens(n: int) -> str:
    for unit, div in (("B", 1e9), ("M", 1e6), ("k", 1e3)):
        if n >= div:
            return f"{n / div:.1f}{unit}"
    return str(n)


def render_report_text(rep: dict, top: int = 12) -> str:
    """The ``eos billing projects`` table: projects by API-equivalent + other
    (``rank_usd``), then this session's own line."""
    lines = [f"\n  Project cost  {rep['since']} -> {rep['until']}"
             "   (sorted by API-equiv + other; total = money spent)"]
    fees = rep.get("plan_fees") or {}
    lines.append("  plan fees: " + (", ".join(f"{k} {_usd(v)}/mo" for k, v in fees.items())
                                    or "none set (fee share shows $0)"))
    lines.append(f"  {'project':<28}{'sess':>5}{'tokens':>9}{'API-equiv':>12}"
                 f"{'fee share':>11}{'actual':>10}{'other':>9}{'total':>10}")
    for p in rep["projects"][:top]:
        toks = p["in_tok"] + p["out_tok"] + p["cache_tok"]
        equiv = ("unpriced" if not p["api_equiv_usd"] and p["unpriced_tokens"]
                 else _usd(p["api_equiv_usd"]))
        lines.append(f"  {p['project'][:27]:<28}{p['sessions']:>5}{_tokens(toks):>9}"
                     f"{equiv:>12}{_usd(p['fee_share_usd']):>11}"
                     f"{_usd(p['actual_usd']):>10}{_usd(p['other_usd']):>9}{_usd(p['total_usd']):>10}")
        notes = []
        if p["unpriced_tokens"]:
            notes.append(f"{_tokens(p['unpriced_tokens'])} tokens on models with no rate")
        if p["other_credits_unpriced"]:
            notes.append(f"{p['other_credits_unpriced']:g} credits not converted (no credit rate set)")
        if p["unknown_entries"]:
            notes.append(f"{p['unknown_entries']} ledger entries with no credit figure")
        if p.get("undated_entries"):
            notes.append(f"{p['undated_entries']} undated ledger entries left out of the period")
        if notes:
            lines.append(f"  {'':<28}  ^ " + "; ".join(notes))
    if len(rep["projects"]) > top:
        lines.append(f"  ... {len(rep['projects']) - top} more")
    t = rep["totals"]
    lines.append(f"  {'TOTAL':<42}{_usd(t['api_equiv_usd']):>12}{_usd(t['fee_share_usd']):>11}"
                 f"{_usd(t['actual_usd']):>10}{_usd(t['other_usd']):>9}{_usd(t['total_usd']):>10}")
    s = rep.get("session")
    if s:
        if s["found"]:
            lines.append(f"\n  This session {s['id']} -> {s['project']}: {_tokens(s['tokens'])} tokens, "
                         f"API-equivalent {_usd(s['api_equiv_usd'])}"
                         + (f" (+{_tokens(s['unpriced_tokens'])} unpriced)" if s["unpriced_tokens"] else ""))
        else:
            lines.append(f"\n  This session {s['id']}: no usage ingested yet")
    undated = rep.get("ledger_undated") or {}
    if undated:
        lines.append("  undated ledger entries (in no period): "
                     + ", ".join(f"{k} {v}" for k, v in undated.items()))
    if rep.get("ledger_unread"):
        lines.append("  ledgers with no per-row charge table (not counted): "
                     + ", ".join(rep["ledger_unread"]))
    missing = [k for k, ok in (rep.get("sources") or {}).items() if not ok]
    if missing:
        lines.append("  sources not found on this machine: " + ", ".join(missing))
    return "\n".join(lines) + "\n"


# ── Bound methods ─────────────────────────────────────────────────────


def _init_usage_tables(self) -> None:
    init_usage_tables(self.db)
    self.db.commit()


def _usage_roots(self) -> tuple[Path | None, Path | None]:
    """Where the two transcript trees live. Operator facts (paths on this
    machine), so ``app_config``; absent directories mean "source unavailable"."""
    home = Path.home()
    claude = self.app_config("claude_projects_dir", "") or str(home / ".claude" / "projects")
    codex = self.app_config("codex_sessions_dir", "") or str(home / ".codex" / "sessions")
    return Path(claude).expanduser(), Path(codex).expanduser()


def _delete_snapshot_rows(db, sid: str) -> None:
    """A file's running-total ``llm_usage`` rows, by their own id
    (``session:<file sid>:<date>``): the row's session may be another
    thread's, and that thread's per-response rows must stay."""
    prefix = f"session:{sid}:"
    db.execute("DELETE FROM llm_usage WHERE source = 'codex' AND substr(msg_id, 1, ?) = ?",
               (len(prefix), prefix))


def _write_codex_days(db, records: list[dict], restarted: set[str] = frozenset(),
                      sessions: dict[str, str] | None = None,
                      baseline: set[str] = frozenset()) -> None:
    """Turn running-total snapshots into per-day increments, then rebuild the
    file's ``llm_usage`` rows from them, one per day.

    The last snapshot of each file is kept in ``codex_state`` so the next
    slice continues from it. A snapshot below that last one is a restarted
    counter and counts in full; otherwise only its growth counts. A file
    re-read from the start (``restarted``) drops what it had added. A file in
    ``baseline`` copies another's history, so its first snapshot holds that
    history's total: only that snapshot's own turn (``base`` is the total
    less ``last_token_usage``) counts. The rows are filed under
    ``sessions[file sid]`` when the file names its session.
    """
    keys = ("in_tok", "out_tok", "cr_tok")
    sessions = sessions or {}
    for sid in restarted:
        db.execute("DELETE FROM codex_day_usage WHERE session_id = ?", (sid,))
        db.execute("DELETE FROM codex_state WHERE session_id = ?", (sid,))
    touched: set[str] = set(restarted)
    last: dict[str, dict] = {}
    for r in records:
        sid = r["session_id"]
        if sid not in last:
            row = db.execute("SELECT * FROM codex_state WHERE session_id = ?", (sid,)).fetchone()
            if row:
                last[sid] = {k: row[k] for k in keys}
            elif sid in baseline and r.get("base"):
                last[sid] = dict(r["base"])  # the file's opening, copied total
            else:
                last[sid] = {k: 0 for k in keys}
        prev = last[sid]
        if r.get("reset") or _codex_total(r) < _codex_total(prev):
            inc = {k: r[k] for k in keys}  # a fresh counter
        else:
            inc = {k: max(0, r[k] - prev[k]) for k in keys}
        last[sid] = {k: r[k] for k in keys}
        touched.add(sid)
        db.execute(
            """
            INSERT INTO codex_day_usage (session_id, date, ts, cwd, model, in_tok, out_tok, cr_tok)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(session_id, date) DO UPDATE SET
                ts = max(ts, excluded.ts),
                cwd = COALESCE(NULLIF(excluded.cwd, ''), cwd),
                model = COALESCE(NULLIF(excluded.model, ''), model),
                in_tok = in_tok + excluded.in_tok,
                out_tok = out_tok + excluded.out_tok,
                cr_tok = cr_tok + excluded.cr_tok
            """,
            (sid, r["date"], r["ts"], r["cwd"], r["model"],
             inc["in_tok"], inc["out_tok"], inc["cr_tok"]),
        )
    for sid, st in last.items():
        db.execute(
            "INSERT INTO codex_state (session_id, in_tok, out_tok, cr_tok) VALUES (?,?,?,?)"
            " ON CONFLICT(session_id) DO UPDATE SET in_tok = excluded.in_tok,"
            " out_tok = excluded.out_tok, cr_tok = excluded.cr_tok",
            (sid, st["in_tok"], st["out_tok"], st["cr_tok"]),
        )
    for sid in touched:
        days = [dict(d) for d in db.execute(
            "SELECT * FROM codex_day_usage WHERE session_id = ? ORDER BY date", (sid,))]
        cwd = next((d["cwd"] for d in days if d["cwd"]), "")
        model = next((d["model"] for d in reversed(days) if d["model"]), "")
        _delete_snapshot_rows(db, sid)
        for d in days:
            db.execute(
                """
                INSERT INTO llm_usage (source, msg_id, session_id, ts, date, cwd, model, speed,
                                       in_tok, out_tok, cw5m_tok, cw1h_tok, cr_tok)
                VALUES ('codex', ?, ?, ?, ?, ?, ?, '', ?, ?, 0, 0, ?)
                """,
                (f"session:{sid}:{d['date']}", sessions.get(sid) or sid, d["ts"], d["date"],
                 d["cwd"] or cwd, d["model"] or model, d["in_tok"], d["out_tok"], d["cr_tok"]),
            )


def _drop_codex_snapshots(db, sid: str) -> None:
    """Forget a file's running-total accounting (its rows, its last total)."""
    db.execute("DELETE FROM codex_day_usage WHERE session_id = ?", (sid,))
    db.execute("DELETE FROM codex_state WHERE session_id = ?", (sid,))
    _delete_snapshot_rows(db, sid)


def _write_codex_responses(db, records: list[dict]) -> None:
    """Per-response rows, once each by ``resp:<response_id>``. A slice read
    after the file's first lines has no cwd/model; the thread's stored ones
    fill them, so the rows still land on the right project."""
    known: dict[str, tuple[str, str]] = {}
    for r in records:
        sid = r["session_id"]
        if not (r["cwd"] and r["model"]):
            if sid not in known:
                row = db.execute(
                    "SELECT (SELECT cwd FROM llm_usage WHERE source = 'codex' AND session_id = ?"
                    "        AND cwd != '' ORDER BY ts LIMIT 1) AS cwd,"
                    " (SELECT model FROM llm_usage WHERE source = 'codex' AND session_id = ?"
                    "        AND model != '' ORDER BY ts DESC LIMIT 1) AS model",
                    (sid, sid)).fetchone()
                known[sid] = (row["cwd"] or "", row["model"] or "")
            r = {**r, "cwd": r["cwd"] or known[sid][0], "model": r["model"] or known[sid][1]}
        _upsert_usage(db, r)


def _codex_modes(db, sids: set[str]) -> dict[str, tuple[int, int, str]]:
    """``{file sid: (responses, continued, session)}`` as stored, for these files."""
    out = {}
    for sid in sids:
        row = db.execute("SELECT responses, continued, session FROM codex_file_modes"
                         " WHERE session_id = ?", (sid,)).fetchone()
        out[sid] = (row["responses"], row["continued"], row["session"]) if row else (0, 0, "")
    return out


def _write_codex(db, codex: list[dict], restarted: set[str]) -> None:
    """Route a batch's Codex records by how each file is counted.

    Running totals count a file until its first response record, then its
    responses alone (``parse_codex_lines`` returns no totals after one). A
    continuation — a segment name, or a session_meta with one of
    ``_CODEX_CONTINUATION_KEYS`` — may open with totals from the file it copies,
    so once it shows responses none of its totals count, earlier slices'
    included. Without responses its running totals still count, less the
    copied total its first snapshot opens with (``baseline``).

    A rollout's session is the ``session_id`` its session_meta names: a
    sub-agent names the root thread it serves (586 of 586 with a parent,
    2026-11-09), so its use is filed there, as a Claude sub-agent's is; a
    segment names its thread; a user fork names itself. Per-response records
    carry the same id; running-total rows take it from the file's mode.
    Remembered per file in ``codex_file_modes``: a later slice may hold
    totals only, or responses with no session_meta.
    """
    snaps = [r for r in codex if r.get("kind") is None]
    responses = [r for r in codex if r.get("kind") == "response"]
    markers = [r for r in codex if r.get("kind") == "continued"]
    continued = {r["file_sid"] for r in markers if r.get("copies")}
    named = {r["file_sid"]: r["session"] for r in markers if r.get("session")}
    resp_files = {r["file_sid"] for r in responses}
    prior = _codex_modes(db, {r["session_id"] for r in snaps} | resp_files | set(named)
                         | continued | restarted)
    skip, baseline, sessions = set(), set(), {}
    for sid, (was_resp, was_cont, was_session) in prior.items():
        resp, cont = was_resp or sid in resp_files, was_cont or sid in continued
        session = named.get(sid) or was_session
        sessions[sid] = session
        if resp and cont:
            skip.add(sid)
            if not (was_resp and was_cont):
                _drop_codex_snapshots(db, sid)
        elif was_resp:
            skip.add(sid)  # totals read after its first response
        elif cont:
            baseline.add(sid)
        if (resp, cont, session) != (was_resp, was_cont, was_session):
            db.execute(
                "INSERT INTO codex_file_modes (session_id, responses, continued, session)"
                " VALUES (?,?,?,?) ON CONFLICT(session_id) DO UPDATE SET"
                " responses = excluded.responses, continued = excluded.continued,"
                " session = excluded.session", (sid, int(bool(resp)), int(bool(cont)), session))
    _write_codex_days(db, [r for r in snaps if r["session_id"] not in skip], restarted - skip,
                      sessions=sessions, baseline=baseline)
    _write_codex_responses(db, responses)


def _write_batch(db, batch: ScanBatch) -> None:
    _write_codex(db, [r for r in batch.records if r["source"] == "codex"], set(batch.restarted))
    for r in (r for r in batch.records if r["source"] != "codex"):
        _upsert_usage(db, r)
    for path, (size, off) in batch.file_states.items():
        db.execute(
            "INSERT INTO ingest_files (path, size, offset) VALUES (?,?,?)"
            " ON CONFLICT(path) DO UPDATE SET size = excluded.size, offset = excluded.offset",
            (path, size, off),
        )
    db.commit()


def _upsert_usage(db, r: dict) -> None:
    """One per-call row (a Claude message, a Codex response), once by its id."""
    db.execute(
        """
        INSERT INTO llm_usage (source, msg_id, session_id, ts, date, cwd, model, speed,
                               in_tok, out_tok, cw5m_tok, cw1h_tok, cr_tok)
        VALUES (:source, :msg_id, :session_id, :ts, :date, :cwd, :model, :speed,
                :in_tok, :out_tok, :cw5m_tok, :cw1h_tok, :cr_tok)
        ON CONFLICT(source, msg_id) DO UPDATE SET
            session_id = CASE WHEN source = 'codex' THEN excluded.session_id ELSE session_id END,
            ts = excluded.ts, date = excluded.date,
            cwd = COALESCE(NULLIF(excluded.cwd, ''), cwd),
            model = COALESCE(NULLIF(excluded.model, ''), model),
            in_tok = max(in_tok, excluded.in_tok),
            out_tok = max(out_tok, excluded.out_tok),
            cw5m_tok = max(cw5m_tok, excluded.cw5m_tok),
            cw1h_tok = max(cw1h_tok, excluded.cw1h_tok),
            cr_tok = max(cr_tok, excluded.cr_tok)
        """,
        r,
    )


# Bump to re-read the Codex rollouts once: their running-total accounting
# and their file modes start over. Per-response rows are only upserted (by
# id, keeping the larger token counts), so a bump re-files a row's session
# but cannot lower one. responses-2: rows move to the session their file
# names, and copied opening totals stop counting. A bump also re-reads every
# archive already read: about 17 GB, ~100 s (2026-11-09).
CODEX_REREAD_KEY = "codex_reread"
CODEX_REREAD_VERSION = "responses-2"


def _reread_codex_once(db, codex_paths: list[str]) -> int:
    """Re-read each Codex rollout already read, from the start, once per version.

    Dropping a file's running-total rows, its mode and its read offset lets
    the next pass count it under the current rules. An archive
    (``.jsonl.zst``) not read yet needs no reset: its first read is whole and
    starts the file's totals over (``scan_batch``), which is what corrects
    rows the old rules left for files archived since. Returns how many files
    were reset.
    """
    row = db.execute("SELECT value FROM usage_meta WHERE key = ?", (CODEX_REREAD_KEY,)).fetchone()
    if row and row["value"] == CODEX_REREAD_VERSION:
        return 0
    known = {r["path"] for r in db.execute("SELECT path FROM ingest_files")}
    reset = [p for p in codex_paths if p in known]
    for p in reset:
        sid = codex_session_id(Path(p))
        _drop_codex_snapshots(db, sid)
        db.execute("DELETE FROM codex_file_modes WHERE session_id = ?", (sid,))
        db.execute("DELETE FROM ingest_files WHERE path = ?", (p,))
    db.execute("INSERT INTO usage_meta (key, value) VALUES (?, ?) ON CONFLICT(key)"
               " DO UPDATE SET value = excluded.value", (CODEX_REREAD_KEY, CODEX_REREAD_VERSION))
    db.commit()
    return len(reset)


async def _ingest_usage(self, budget_s: float | None = None) -> dict:
    """Incrementally ingest new transcript lines. Serialised: a second call
    while one runs waits for it rather than double-reading the same bytes.

    ``budget_s`` stops after the batch that crosses it, with ``done`` False
    in the status — the CLI passes one so a first ingest over gigabytes
    returns well inside the CLI's HTTP timeout instead of tripping it (a
    timed-out CLI call falls back to booting a second kernel).
    """
    current = getattr(self, "_ingest_status", None)
    if budget_s is not None and current and current.get("running"):
        # A budgeted caller (the CLI) must not queue behind an unbudgeted
        # run on the lock: that wait has no bound and would trip its timeout.
        return {**current, "busy": True}
    async with self.write_lock("usage-ingest"):
        status = {"started": datetime.now(timezone.utc).isoformat(), "running": True,
                  "done": False, "records": 0, "files": 0, "bytes": 0, "errors": [],
                  "sources": {}}
        self._ingest_status = status
        claude_root, codex_root = self._usage_roots()
        status["sources"] = {
            "claude-code": bool(claude_root and claude_root.is_dir()),
            "codex": bool(codex_root and codex_root.is_dir()),
        }
        try:
            files = await asyncio.to_thread(discover_files, claude_root, codex_root)
            status["codex_reread"] = _reread_codex_once(
                self.db, [str(p) for s, p in files if s == "codex"])
            states = {r["path"]: (r["size"], r["offset"])
                      for r in self.db.execute("SELECT path, size, offset FROM ingest_files")}
            t0 = time.monotonic()
            while True:
                batch = await asyncio.to_thread(scan_batch, files, states)
                _write_batch(self.db, batch)
                states.update(batch.file_states)
                status["records"] += len(batch.records)
                status["files"] += len(batch.file_states)
                status["bytes"] += batch.bytes_read
                status["errors"] = (status["errors"] + batch.errors)[-20:]
                if batch.done:
                    status["done"] = True
                    break
                if budget_s is not None and time.monotonic() - t0 >= budget_s:
                    break
        except Exception as e:  # never let a bad file wedge the app
            status["errors"].append(f"{type(e).__name__}: {e}")
        status["running"] = False
        status["finished"] = datetime.now(timezone.utc).isoformat()
        return status


def _effective_rates(self) -> dict:
    rates = dict(DEFAULT_MODEL_RATES)
    for r in self.db.execute("SELECT * FROM model_rate_overrides"):
        rates[r["pattern"]] = (r["in_rate"], r["out_rate"], r["cw5m_rate"],
                               r["cw1h_rate"], r["cr_rate"])
    return rates


def _optional_float(v) -> float | None:
    """A setting's number, or None when unset — unset is not $0."""
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _plan_fees(self) -> dict[str, float]:
    fees = {}
    for plan, key in (("claude", "billing.claude_plan_monthly_usd"),
                      ("codex", "billing.codex_plan_monthly_usd")):
        v = _optional_float(self.setting_or_config(key, None))
        if v is not None and v > 0:
            fees[plan] = v
    return fees


def _norm_day(value: str, end: bool) -> str:
    """An ISO day from ``YYYY-MM-DD`` or ``YYYY-MM`` (the month's first or
    last day), else "". A month left as ``YYYY-MM`` would filter usage by
    string order while ``month_fractions`` could not read it, charging the
    whole month's fee."""
    value = (value or "").strip()
    try:
        if len(value) == 7:
            y, m = int(value[:4]), int(value[5:7])
            return date(y, m, calendar.monthrange(y, m)[1] if end else 1).isoformat()
        return date.fromisoformat(value[:10]).isoformat() if value else ""
    except ValueError:
        return ""


async def _ledger_rows(self, since: str = "", until: str = "") -> list[dict]:
    """Every MV cost ledger in the vault (per-song markdown tables), parsed,
    counting only rows dated inside ``since``..``until`` when given. Ledgers
    with nothing in the period are returned too — the caller reports their
    undated rows and the ones it could not read, rather than dropping them.

    Found by filename through the in-memory vault index, not a disk walk;
    the suffix test already excludes ``mv-cost-ledger-template.md``.
    """
    paths = sorted(str(r.get("path") or "") for r in self.vault_query())
    rows = []
    for rel in (p for p in paths if p.endswith(LEDGER_SUFFIX)):
        try:
            text = await self.read(rel)
        except Exception:
            continue
        rows.append({"project": mv_project_name(rel), "path": rel,
                     **parse_mv_ledger(text or "", since, until)})
    return rows


# One usage row per (source, session, cwd, model, speed, month, prompt-size
# tier). ``long_ctx`` is decided per message (its own prompt over 100K), so
# it is grouped on, never summed into.
_USAGE_SELECT = f"""
    SELECT source, session_id, cwd, model, speed, substr(date, 1, 7) AS month,
           (in_tok + cw5m_tok + cw1h_tok + cr_tok) > {LONG_CONTEXT_TOKENS} AS long_ctx,
           SUM(in_tok) AS in_tok, SUM(out_tok) AS out_tok, SUM(cw5m_tok) AS cw5m_tok,
           SUM(cw1h_tok) AS cw1h_tok, SUM(cr_tok) AS cr_tok
    FROM llm_usage"""
_USAGE_GROUP = " GROUP BY source, session_id, cwd, model, speed, month, long_ctx"


async def project_report(self, since: str = "", until: str = "", session: str = "") -> dict:
    """Projects sorted by cost for a date window — the wrapup step's source.

    ``since``/``until`` are inclusive ISO dates (default: the first of this
    month → today). ``session`` (a full id, or the sid8: a Claude id's first
    8 characters, a Codex thread's last 8 — ``session_matches``) adds that
    session's own figures.
    """
    since = _norm_day(since, end=False) or date.today().replace(day=1).isoformat()
    until = _norm_day(until, end=True) or date.today().isoformat()
    session = (session or "").strip().lstrip("#")
    rates = self._effective_rates()
    tags = {r["session"]: r["project"] for r in self.db.execute("SELECT * FROM session_tags")}
    usage = [dict(r) for r in self.db.execute(
        _USAGE_SELECT + " WHERE date >= ? AND date <= ?" + _USAGE_GROUP, (since, until))]
    daemon = [dict(r) for r in self.db.execute(
        "SELECT app, SUM(cost) AS cost, SUM(tokens) AS tokens FROM app_stats"
        " WHERE date >= ? AND date <= ? GROUP BY app",
        (since, until))]
    plans = [dict(r) for r in self.db.execute(
        """
        SELECT app, plan, substr(date, 1, 7) AS month, SUM(tokens) AS tokens,
               SUM(api_equiv_cost) AS api_equiv_cost
        FROM app_plan_stats WHERE date >= ? AND date <= ? GROUP BY app, plan, month
        """, (since, until))]
    images = self.db.execute(
        "SELECT COALESCE(SUM(image_cost), 0) FROM daily_stats WHERE date >= ? AND date <= ?",
        (since, until)).fetchone()[0]
    if images:
        daemon.append({"app": "images", "cost": images})
    ledgers = await self._ledger_rows(since, until) if self.setting_or_config(
        "billing.include_mv_ledgers", True) else []
    credit_usd = _optional_float(self.setting_or_config("billing.flow_credit_usd", None))
    if credit_usd is not None and credit_usd < 0:
        credit_usd = None
    projects = build_project_report(usage, daemon, plans,
                                    [led for led in ledgers if led["entries"]], tags, rates,
                                    self._plan_fees(), credit_usd,
                                    month_share=month_fractions(since, until))
    result = {
        "since": since, "until": until, "projects": projects,
        "totals": {k: round(sum(p[k] for p in projects), 4)
                   for k in ("actual_usd", "api_equiv_usd", "fee_share_usd", "other_usd", "total_usd")},
        "plan_fees": self._plan_fees(),
        "credit_usd": credit_usd,
        # A ledger row with a charge but no date can't be placed in any
        # period; a ledger with no per-row charge table can't be summed.
        # Both are named, never folded into 0.
        "ledger_undated": {led["project"]: led["undated_entries"]
                           for led in ledgers if led["undated_entries"]},
        "ledger_unread": [led["project"] for led in ledgers if not led["charge_tables"]],
        "ingest": getattr(self, "_ingest_status", None),
        "sources": (getattr(self, "_ingest_status", None) or {}).get("sources", {}),
    }
    if session:
        # A substr compare, not LIKE: a session id holding % or _ must not
        # match other sessions. SQL narrows to a prefix or a last-8 hit;
        # session_matches decides (a Codex sid8 is its id's last 8).
        # Whole-session figures, not just the window.
        key = session.lower()
        rows = [dict(r) for r in self.db.execute(
            _USAGE_SELECT + " WHERE substr(lower(session_id), 1, length(?)) = ?"
            " OR (length(?) = 8 AND substr(lower(session_id), -8) = ?)" + _USAGE_GROUP,
            (key, key, key, key)) if session_matches(r["session_id"], key)]
        own = build_project_report(rows, [], [], [], tags, rates, {}, None)
        result["session"] = {
            "id": session,
            "found": bool(rows),
            "project": own[0]["project"] if own else None,
            "tokens": sum(r["in_tok"] + r["out_tok"] + r["cache_tok"] for r in own),
            "api_equiv_usd": round(sum(r["api_equiv_usd"] for r in own), 4),
            "unpriced_tokens": sum(r["unpriced_tokens"] for r in own),
        }
    return result


def tag_session(self, session: str, project: str) -> dict:
    session = (session or "").strip().lstrip("#")
    project = (project or "").strip()
    if not session or not project:
        return {"ok": False, "error": "session and project are both required"}
    if len(session) < 8:
        return {"ok": False, "error": "session id must be at least 8 characters (the sid8)"}
    self.db.execute(
        "INSERT INTO session_tags (session, project, tagged_at) VALUES (?,?,?)"
        " ON CONFLICT(session) DO UPDATE SET project = excluded.project,"
        " tagged_at = excluded.tagged_at",
        (session, project, datetime.now(timezone.utc).isoformat()),
    )
    self.db.commit()
    return {"ok": True, "session": session, "project": project}


@web_route("POST", "/api/usage/ingest", operator=True)
async def api_usage_ingest_start(self, request):
    """Start an incremental transcript ingest in the background."""
    st = getattr(self, "_ingest_status", None)
    if st and st.get("running"):
        return {"ok": True, "status": st, "already_running": True}
    self.spawn_background(self._ingest_usage(), label="billing-usage-ingest")
    return {"ok": True, "started": True}


@web_route("GET", "/api/usage/ingest", operator=True)
async def api_usage_ingest_status(self, request):
    count = self.db.execute("SELECT COUNT(*) FROM llm_usage").fetchone()[0]
    return {"status": getattr(self, "_ingest_status", None), "records": count}


@web_route("GET", "/api/projects", operator=True)
async def api_projects(self, request):
    """Projects by cost; ``text=1`` adds the CLI table as ``text`` (what
    ``scripts/project_cost.py`` prints, so it needs no app import)."""
    q = request.query_params
    rep = await self.project_report(q.get("since", ""), q.get("until", ""), q.get("session", ""))
    if q.get("text") == "1":
        rep["text"] = render_report_text(rep)
    return rep


@web_route("GET", "/api/sessions/tags", operator=True)
async def api_session_tags(self, request):
    """Every session tag, newest first — the list the Tag form edits."""
    return {"tags": [dict(r) for r in self.db.execute(
        "SELECT session, project, tagged_at FROM session_tags ORDER BY tagged_at DESC")]}


@web_route("POST", "/api/sessions/tag", operator=True)
async def api_tag_session(self, request):
    body = await request.json()
    return self.tag_session(str(body.get("session", "")), str(body.get("project", "")))


@web_route("POST", "/api/sessions/untag", operator=True)
async def api_untag_session(self, request):
    """Remove a session tag; the session falls back to its repo."""
    body = await request.json()
    session = str(body.get("session", "")).strip().lstrip("#")
    n = self.db.execute("DELETE FROM session_tags WHERE session = ?", (session,)).rowcount
    self.db.commit()
    return {"ok": bool(n), "session": session, "removed": n}


@web_route("GET", "/api/model-rates")
async def api_model_rates(self, request):
    rates = self._effective_rates()
    return {"unit": "USD per million tokens",
            "columns": ["input", "output", "cache_write_5m", "cache_write_1h", "cache_read"],
            "rates": {k: list(v) for k, v in sorted(rates.items())},
            "overridden": [r["pattern"] for r in self.db.execute(
                "SELECT pattern FROM model_rate_overrides")]}


@web_route("POST", "/api/model-rates", operator=True)
async def api_set_model_rates(self, request):
    """Set ``{pattern: [input, output, cw5m, cw1h, cache_read]}``; ``null`` clears."""
    body = await request.json()
    if not isinstance(body, dict):
        return {"ok": False, "error": "expected an object of pattern → rate list"}
    changed = []
    for pattern, rate in body.items():
        pattern = str(pattern).strip().lower()
        if not pattern:
            continue
        if rate is None:
            self.db.execute("DELETE FROM model_rate_overrides WHERE pattern = ?", (pattern,))
            changed.append(pattern)
            continue
        try:
            vals = [float(x) for x in rate]
        except (TypeError, ValueError):
            return {"ok": False, "error": f"{pattern}: rates must be five numbers"}
        if len(vals) != 5 or any(v < 0 for v in vals):
            return {"ok": False, "error": f"{pattern}: rates must be five non-negative numbers"}
        self.db.execute(
            "INSERT OR REPLACE INTO model_rate_overrides VALUES (?,?,?,?,?,?)", (pattern, *vals))
        changed.append(pattern)
    self.db.commit()
    return {"ok": True, "changed": changed}
