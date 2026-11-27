"""Source sets — a user-chosen, persisted set of vault notes a model answers from.

A source set is a list of *specs*, one per line, each naming notes by one of
four kinds, with an optional level:

    path:10_Projects/acme/acme.md
    tag:kb/cable
    folder:30_Resources/Books/Some Book
    project:acme
    path:10_Projects/acme/docs/old.md | off

``off`` excludes; it wins over any other spec that pulls the same note in, so
"this project, minus that file" is two lines. An ``off`` line that cannot be
applied (an unknown note, a failed project) is reported in
``Resolution.blocked``, and a caller must refuse to answer rather than answer
from notes the user excluded. The level vocabulary is
``LEVELS``; a ``summary`` level is planned (session plan ``folio`` T6) and is
refused until it exists, never silently read as ``full``.

Three layers, each usable alone:

- **Specs** (``parse_spec`` / ``parse_specs`` / ``SourceSpec.line``) — pure.
- **Resolution** (``resolve_specs``) — specs → ordered, de-duplicated
  ``Source`` rows, every one of them a note the vault index holds. Path, tag
  and folder specs read the index; a ``project:`` spec is delegated to the
  caller's ``project_sources`` callback, because the projects app owns what a
  project contains (projects' ``project_sources``: its main note, its
  ``docs/`` files, its registered client documents). One definition, so a
  chat pinned to a project and a source set naming it see the same notes.
- **Grounding** (``rank_passages`` / ``format_passages`` /
  ``validate_citations`` / ``estimate_tokens``) — pure. Turns resolved sources
  into numbered ``## section`` passages for a prompt, and checks the model's
  ``[n]`` citations against exactly those passages afterwards.

Every ``Source`` carries ``client``: True for a client document registered for
one project (tag ``kb-source``, see ``apps/public/standard/kb/sources.py``).
It fails closed: a note is ``client`` if its index tags say so, **or** any spec
that pulled it in said so, **or** a client note names it as its
``source_file``, **or** it sits in or below a folder holding a client note
(kb's untagged ``_fulltext/`` copy is exactly that). A ``path:`` spec naming a
note the index does not hold is refused rather than resolved untagged. This module never decides
what may be done with a client document; the caller does (folio answers a set
holding one with a local model only).

Pure apart from ``resolve_specs``, which awaits the callback it is given and
reads the index object it is handed. No kernel import.

Lineage: ``docs/OPEN-SOURCE-BORROWING-PLAN.md`` § lfnovo/open-notebook
(per-source context levels + a token preview, borrowed as ideas). Consumer:
``apps/public/labs/folio``.
"""

from __future__ import annotations

import math
import posixpath
import re
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field

from emptyos.sdk.passages import passage_anchor, query_terms, score_section, split_sections

KINDS = ("path", "tag", "folder", "project")
LEVELS = ("full", "off")
CLIENT_SOURCE_TAG = "kb-source"

# A folder or tag spec can match thousands of notes; a set that large is not a
# set anyone chose note by note. Resolution stops here and says so. A starting
# value, not a measured limit.
MAX_SOURCES = 200

# Token preview only, never used to cut text. No tokenizer is involved: about
# 4 characters per token for Latin-script text, and one token per CJK
# character, which BPE tokenizers rarely merge. An estimate for "this set is
# ~12k tokens", not a count.
CHARS_PER_TOKEN = 4
_CJK_CHAR_RE = re.compile("[" + "".join(f"{chr(a)}-{chr(b)}" for a, b in (
    (0x3040, 0x30FF), (0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xAC00, 0xD7AF), (0xF900, 0xFAFF))) + "]")

_SPEC_RE = re.compile(r"^(?P<kind>[A-Za-z]+):(?P<target>.+?)(?:\s*\|\s*(?P<level>[A-Za-z]+))?$")


@dataclass(frozen=True)
class SourceSpec:
    kind: str
    target: str
    level: str = "full"

    @property
    def line(self) -> str:
        """The persisted form; ``parse_spec(spec.line) == spec``."""
        base = f"{self.kind}:{self.target}"
        return base if self.level == "full" else f"{base} | {self.level}"


@dataclass
class Source:
    path: str
    title: str
    level: str = "full"
    client: bool = False
    origin: str = ""  # the spec line that brought it in
    role: str = "note"  # projects: "main" | "doc" | "client"


@dataclass
class Passage:
    n: int
    path: str
    title: str
    section: str
    text: str
    score: float = 0.0
    client: bool = False
    matched: bool = True

    @property
    def anchor(self) -> str:
        return passage_anchor(self.path, self.section)


@dataclass
class Resolution:
    sources: list[Source] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    truncated: int = 0  # distinct notes left out past max_sources
    # `off` lines that could not be applied (their notes unknown); a caller
    # must not answer from a set whose exclusions did not all take effect.
    blocked: list[str] = field(default_factory=list)

    @property
    def has_client(self) -> bool:
        return any(s.client and s.level != "off" for s in self.sources)

    @property
    def active(self) -> list[Source]:
        return [s for s in self.sources if s.level != "off"]


def canonical_path(path: str) -> str:
    """A vault-relative POSIX path in one spelling, or ``""`` when it is not one.

    ``./``, doubled slashes and backslashes are folded away; an absolute path
    (``/x``, ``C:/x``, ``C:x``, ``//host``) or one that climbs out (``..``) is
    refused, never rewritten into something that happens to exist.
    """
    p = (path or "").strip().replace("\\", "/")
    if not p or p.startswith("/") or re.match(r"^[A-Za-z]:", p):
        return ""
    p = posixpath.normpath(p)
    if p in (".", "") or p == ".." or p.startswith("../"):
        return ""
    return p


def parse_spec(line: str) -> SourceSpec:
    """One spec line → ``SourceSpec``. Raises ``ValueError`` naming the problem."""
    raw = (line or "").strip()
    m = _SPEC_RE.match(raw)
    if not m:
        raise ValueError(f"not a source spec (want kind:target): {raw!r}")
    kind, target = m.group("kind").lower(), m.group("target").strip()
    level = (m.group("level") or "full").lower()
    if kind not in KINDS:
        raise ValueError(f"unknown source kind {kind!r} (want one of {', '.join(KINDS)})")
    if level not in LEVELS:
        raise ValueError(f"unknown level {level!r} (want one of {', '.join(LEVELS)})")
    if kind in ("path", "folder"):
        target = canonical_path(target)
        if not target:
            raise ValueError(f"{kind} must be a vault-relative path: {raw!r}")
    if kind == "path" and not target.lower().endswith(".md"):
        raise ValueError(f"path must name a .md note: {raw!r}")
    if kind == "tag":
        target = target.lstrip("#")
    if kind == "project" and (any(c in target for c in ("/", chr(92), ":")) or target.startswith(".")):
        raise ValueError(f"project must be a project name, not a path: {raw!r}")
    if not target:
        raise ValueError(f"empty target: {raw!r}")
    return SourceSpec(kind, target, level)


def parse_specs(lines: Iterable[str]) -> tuple[list[SourceSpec], list[str]]:
    """Many lines → ``(specs, errors)``. Blank lines are skipped; a bad line is
    reported, never dropped silently, and never stops the others parsing."""
    specs: list[SourceSpec] = []
    errors: list[str] = []
    seen: set[SourceSpec] = set()
    for line in lines or []:
        if not str(line).strip():
            continue
        try:
            spec = parse_spec(str(line))
        except ValueError as e:
            errors.append(str(e))
            continue
        if spec not in seen:
            seen.add(spec)
            specs.append(spec)
    return specs, errors


def is_client_tags(tags: Iterable[str]) -> bool:
    """A ``kb-source`` tag or sub-tag — the same reach as ``VaultIndex.find``."""
    return any(t == CLIENT_SOURCE_TAG or str(t).startswith(CLIENT_SOURCE_TAG + "/") for t in tags or [])


ProjectSources = Callable[[str], Awaitable[list[dict]]]


async def resolve_specs(
    specs: Iterable[SourceSpec],
    *,
    index,
    project_sources: ProjectSources | None = None,
    max_sources: int = MAX_SOURCES,
) -> Resolution:
    """Specs → ordered, de-duplicated sources, each a note the index holds.

    ``index`` is a ``VaultIndex`` (or anything with its ``find``, ``get_tags``
    and ``get_properties``; ``find()`` with no arguments must list every
    indexed note). ``project_sources(project_id)`` returns
    ``[{"path", "title", "role", "client"}]`` for one project; without it a
    ``project:`` spec is an error, not an empty match.

    Every path, whichever spec it came from, is matched to the index's own
    key: exactly, else ignoring case when exactly one key matches that way
    (two keys differing only by case is reported as ambiguous). A path the
    index does not hold is reported and left out, so its tags can never go
    unread. Folder specs match ignoring case on every OS.

    Order is spec order, then each spec's own order. A note pulled in twice
    keeps its first position and is ``client`` if any spec says so; an
    ``off`` spec of any kind marks it off wherever it sits, and an ``off``
    spec that could not be resolved is listed in ``blocked``. ``max_sources``
    caps the notes that are not off; ``truncated`` counts the distinct notes
    the cap left out.
    """
    res = Resolution()
    entries = {e["path"]: e for e in index.find()}
    folded: dict[str, list[str]] = {}
    for key in entries:
        folded.setdefault(key.casefold(), []).append(key)

    # A client document is more than its tagged notes: kb writes the extracted
    # full text as an untagged file beside them (`docs/sources/_fulltext/`) and
    # names it in `source_file:`. So a note is also client when a client note
    # names it, or when it sits in (or below) a folder holding one.
    client_dirs: set[str] = set()
    client_files: set[str] = set()
    for e in index.find(tags=[CLIENT_SOURCE_TAG]):
        k = e["path"]
        if "/" in k:
            client_dirs.add(k.rsplit("/", 1)[0].casefold())
        named = canonical_path(str((e.get("properties") or {}).get("source_file") or ""))
        if named:
            client_files.add(named.casefold())

    def beside_client(key: str) -> bool:
        low = key.casefold()
        parts = low.split("/")
        return low in client_files or any("/".join(parts[:i]) in client_dirs for i in range(1, len(parts)))

    def to_key(path: str) -> tuple[str, str]:
        """``(index_key, error)`` — exactly one of the two is empty."""
        p = canonical_path(path)
        if not p:
            return "", f"not a vault-relative path: {path}"
        if p in entries:
            return p, ""
        twins = folded.get(p.casefold(), [])
        if len(twins) == 1:
            return twins[0], ""
        if twins:
            return "", f"ambiguous: {path} matches {', '.join(sorted(twins))} ignoring case"
        return "", f"not a note in the vault index: {path}"

    order: list[str] = []
    found: dict[str, Source] = {}
    off: set[str] = set()
    for spec in specs:
        before = len(res.errors)
        rows: list = []
        if spec.kind == "path":
            rows = [{"path": spec.target}]
        elif spec.kind == "tag":
            rows = index.find(tags=[spec.target])
            if not rows:
                res.errors.append(f"no notes tagged {spec.target}")
        elif spec.kind == "folder":
            prefix = spec.target.casefold() + "/"
            rows = sorted((e for k, e in entries.items() if k.casefold().startswith(prefix)),
                          key=lambda e: e["path"])
            if not rows:
                res.errors.append(f"no notes under {spec.target}/")
        elif spec.kind == "project":
            if project_sources is None:
                res.errors.append(f"project sources unavailable for {spec.target}")
            else:
                try:
                    rows = list(await project_sources(spec.target) or [])
                except Exception as e:  # the owning app failed; report, never guess
                    res.errors.append(f"project {spec.target}: {e}")
                if not rows and len(res.errors) == before:
                    res.errors.append(f"no such project, or it has no notes: {spec.target}")
        for row in rows:
            if not isinstance(row, dict):
                res.errors.append(f"{spec.line}: not a source row: {row!r}"[:200])
                continue
            raw = str(row.get("path") or "")
            if not raw.replace("\\", "/").lower().endswith(".md"):
                continue
            key, err = to_key(raw)
            if err:
                res.errors.append(err)
                continue
            if spec.level == "off":
                off.add(key)
                continue
            client = bool(row.get("client")) or is_client_tags(index.get_tags(key)) or beside_client(key)
            if key in found:
                found[key].client = found[key].client or client
                continue
            props = index.get_properties(key) or {}
            stem = key.rsplit("/", 1)[-1]
            title = row.get("title") or props.get("title") or stem[:-3]
            found[key] = Source(path=key, title=str(title), client=client, origin=spec.line,
                                role=str(row.get("role") or "note"))
            order.append(key)
        if spec.level == "off" and len(res.errors) > before:
            res.blocked.append(spec.line)
    kept = 0
    for key in order:
        src = found[key]
        if key in off:
            src.level = "off"
        elif kept >= max_sources:
            res.truncated += 1
            continue
        else:
            kept += 1
        res.sources.append(src)
    return res


def estimate_tokens(text_or_chars) -> int:
    """Rough token count for a preview: text, or a character count (Latin rate)."""
    if isinstance(text_or_chars, int):
        return math.ceil(text_or_chars / CHARS_PER_TOKEN) if text_or_chars > 0 else 0
    text = text_or_chars or ""
    cjk = len(_CJK_CHAR_RE.findall(text))
    rest = len(text) - cjk
    return cjk + (math.ceil(rest / CHARS_PER_TOKEN) if rest > 0 else 0)


# How far back a window may move to start on a line, and how much of the
# window it may give up to end on one: starting values, chosen so a table row
# or list item is rarely cut and the hit always stays inside.
_SNAP_BACK = 200


def _first_hit(body: str, terms: list[str]) -> tuple[int, int]:
    """``(start, end)`` of the first hit on the longest term that occurs, or
    ``(-1, -1)``. Searched case-insensitively in ``body`` itself, never in a
    lowered copy, whose positions drift when lowering changes a length."""
    for t in terms or []:
        m = re.search(re.escape(t), body, re.IGNORECASE)
        if m:
            return m.start(), m.end()
    return -1, -1


def _window(body: str, terms: list[str], size: int) -> str:
    """At most ``size`` characters of ``body`` that contain its first hit on
    the longest matching term, line breaks kept (a table or a list stays one).
    Starts and ends on a line boundary when one is near and the hit stays
    inside; ``…`` marks each cut end."""
    at, hit_end = _first_hit(body, terms)
    if at < 0:
        at = hit_end = 0
    start = max(0, at - size // 3)
    if start:
        nl = body.rfind("\n", max(0, start - _SNAP_BACK), start + 1)
        if nl >= 0 and hit_end - (nl + 1) <= size:
            start = nl + 1
    end = min(len(body), start + size)
    if end < len(body):
        nl = body.rfind("\n", start, end)
        if nl >= max(hit_end, start + size // 2):
            end = nl
    text = body[start:end].strip()
    return ("…" if start > 0 else "") + text + ("…" if end < len(body) else "")


def rank_passages(
    sources: Iterable[Source],
    bodies: dict[str, str],
    query: str,
    *,
    top_k: int = 8,
    passage_chars: int = 1500,
    max_chars: int = 12_000,
) -> list[Passage]:
    """The ``top_k`` ``## section`` passages across a set that best match ``query``.

    ``bodies`` maps each source path to its note body (frontmatter stripped);
    a source missing from it is skipped. A section scores by query-term
    coverage (``emptyos.sdk.passages.score_section``). Ties keep set order.
    A section longer than ``passage_chars`` is cut to a window of that length
    around its first hit on the longest matching term, line breaks kept and
    ``…`` marking each cut end; a shorter one is kept as written. Passages stop before the one
    that would take the total past ``max_chars``, except that the first is
    always kept, so a question never goes out with no passage at all.

    When nothing scores — a question with no matching words, like "summarise
    these" — the opening section of each source is returned in set order,
    marked ``matched=False``, so the model still has the sources and the
    caller can say the match was weak instead of claiming one.
    """
    terms = query_terms(query)
    srcs = [s for s in sources if s.level != "off" and bodies.get(s.path)]
    cands: list[tuple[float, int, int, Source, str, str]] = []
    for si, src in enumerate(srcs):
        for ki, sec in enumerate(split_sections(bodies[src.path])):
            if not sec["body"]:
                continue
            score = score_section(sec["body"], terms) if terms else 0.0
            cands.append((score, si, ki, src, sec["section"], sec["body"]))
    picked = sorted((c for c in cands if c[0] > 0), key=lambda c: (-c[0], c[1], c[2]))
    matched = bool(picked)
    if not matched:
        first: dict[int, tuple] = {}
        for c in cands:
            first.setdefault(c[1], c)
        picked = [first[i] for i in sorted(first)]
    out: list[Passage] = []
    used = 0
    for score, _si, _ki, src, section, body in picked:
        if len(out) >= top_k:
            break
        text = _window(body, terms, passage_chars) if len(body) > passage_chars else body.strip()
        if used + len(text) > max_chars and out:
            break
        used += len(text)
        out.append(Passage(n=len(out) + 1, path=src.path, title=src.title, section=section,
                           text=text, score=round(score, 3), client=src.client, matched=matched))
    return out


def format_passages(passages: Iterable[Passage]) -> str:
    """Numbered passages for the user message of a grounded prompt."""
    blocks = []
    for p in passages:
        where = f"{p.title} — {p.section}" if p.section else p.title
        blocks.append(f"[{p.n}] {where}\n{p.text}")
    return "\n\n".join(blocks)


# ── Citation checking ───────────────────────────────────────────────
#
# Fails closed: any bracketed number in prose is read as a citation, so a
# marker the model invented is removed whatever it is attached to (a CJK
# character, a word, another marker). Two shapes are not citations and are
# left alone: a markdown link whose text is a number (`[12](url)`) and a
# wikilink (`[[9]]`). Closed code fences and inline code spans are never read.
#
# A marker is 1-4 digits, optionally ranges (`5-7`, en or em dash), separated
# by commas or semicolons, with stray separators tolerated: `[3]`, `[1, 4]`,
# `[ 2 ]`, `[2,]`, `[,9]`, `[1;;4]`, `[5–7]`. Anything else in brackets
# (`[2026-10-12]`, `[12345]`) is not a citation and is left as written.
_DASHES = "-" + chr(0x2013) + chr(0x2014)  # hyphen, en dash, em dash
_NUM = r"\d{1,4}(?:\s*[" + _DASHES + r"]\s*\d{1,4})?"
_MARK_BODY = r"\s*[,;]*\s*" + _NUM + r"(?:\s*[,;]+\s*" + _NUM + r")*\s*[,;-]*\s*"
_CITE_RE = re.compile(r"(?<!\[)\[(" + _MARK_BODY + r")\](?!\(|\])")
_CITE_FIX_RE = re.compile(r"(?P<lead>[ \t]*)(?<!\[)\[(?P<body>" + _MARK_BODY + r")\](?!\(|\])(?P<trail>[ \t]*)")
_RANGE_RE = re.compile(r"(\d+)\s*[" + _DASHES + r"]\s*(\d+)")
# A range wider than this is reported as its two ends rather than expanded:
# no passage list comes near it (top_k is single digits), so it is not a
# citation of every passage between, and expanding it would cost memory.
_RANGE_MAX = 50
# Closed fences only (an opening fence with no closing one is prose, so a
# stray ``` cannot hide what follows it), then inline code on one line.
_CODE_RE = re.compile(r"(?ms)^[ \t]{0,3}(`{3,}|~{3,})[^\n]*\n.*?^[ \t]{0,3}\1[`~]*[ \t]*$|(`+)[^`\n]+?\2")
_CJK_RANGES = chr(0x3040) + "-" + chr(0x30FF) + chr(0x4E00) + "-" + chr(0x9FFF)  # kana, CJK ideographs
# Sentence ends: . ! ? before whitespace and a capital, a digit, a quote, an
# opening bracket or a CJK character (so "e.g. this" and "2.5 kA" stay one);
# a CJK full stop, question or exclamation mark; a line break.
_SENTENCE_SPLIT_RE = re.compile(
    r"(?<=[.!?])\s+(?=[A-Z0-9\"'(\[" + chr(0x201C) + _CJK_RANGES + r"])"
    r"|(?<=[" + chr(0x3002) + chr(0xFF01) + chr(0xFF1F) + r"])|\n+")
_LIST_MARK_RE = re.compile(r"^\s*(?:[-*+]|\d{1,3}[.)])\s+")
_CITES_ONLY_RE = re.compile(r"^(?:\s*\[" + _MARK_BODY + r"\])+\s*$")


def _numbers(body: str) -> list[int]:
    """``"1, 4"`` → ``[1, 4]``; a range ``"5-7"`` → ``[5, 6, 7]`` (a reversed
    range, or one wider than ``_RANGE_MAX``, reports just its two ends)."""
    out: list[int] = []
    for part in re.split(r"[,;]+", body):
        part = part.strip(" \t-")
        if not part:
            continue
        m = _RANGE_RE.fullmatch(part)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            out.extend(range(a, b + 1) if 0 < b - a <= _RANGE_MAX else [a, b])
        else:
            out.append(int(part))
    return out


def _split_code(text: str) -> list[tuple[bool, str]]:
    """``[(is_code, chunk), ...]`` covering ``text`` in order."""
    parts: list[tuple[bool, str]] = []
    at = 0
    for m in _CODE_RE.finditer(text):
        if m.start() > at:
            parts.append((False, text[at:m.start()]))
        parts.append((True, m.group(0)))
        at = m.end()
    if at < len(text):
        parts.append((False, text[at:]))
    return parts


def _sentences(text: str) -> list[str]:
    out: list[str] = []
    for line in (text or "").split("\n"):
        line = _LIST_MARK_RE.sub("", line)
        for seg in _SENTENCE_SPLIT_RE.split(line):
            if not seg or not seg.strip(" \t*-#>|"):
                continue
            # "Claim. [2]" — a marker after the full stop belongs to the claim.
            if out and _CITES_ONLY_RE.match(seg):
                out[-1] += " " + seg.strip()
                continue
            out.append(seg)
    return out


def validate_citations(answer: str, passages: Iterable[Passage]) -> dict:
    """Check every ``[n]`` in ``answer`` against the passages it was given.

    Returns ``{"text", "cited", "unknown", "sentences", "uncited"}``:

    - ``text`` — the answer with every unknown number removed from its marker
      (a marker left empty is deleted with the space before it), so no marker
      in prose points at a passage that was never shown to the model. Kept
      markers are rewritten in one form, ``[1, 4]``. Closed code fences,
      inline code, ``[12](url)`` links and ``[[wikilinks]]`` are left as written.
    - ``cited`` — the passage numbers actually cited, in first-use order.
    - ``unknown`` — numbers cited that no passage carries, in first-use order.
    - ``sentences`` / ``uncited`` — how many sentences outside code carry no
      valid citation. A sentence-level count, not a judgement: "I could not
      find that in the sources." is correctly uncited.
    """
    valid = {p.n for p in passages}
    cited: list[int] = []
    unknown: list[int] = []

    def fix(m: re.Match) -> str:
        keep: list[int] = []
        for n in _numbers(m.group("body")):
            if n in valid:
                if n not in keep:
                    keep.append(n)
                if n not in cited:
                    cited.append(n)
            elif n not in unknown:
                unknown.append(n)
        lead, trail = m.group("lead"), m.group("trail")
        if keep:
            return lead + "[" + ", ".join(str(n) for n in keep) + "]" + trail
        # Removed: at the start of a line keep the indentation and drop the
        # gap after; elsewhere drop the gap before and keep the one after.
        return lead if m.start() == 0 else trail

    def fix_prose(chunk: str) -> str:
        return "\n".join(_CITE_FIX_RE.sub(fix, line) for line in chunk.split("\n"))

    parts = _split_code(answer or "")
    text = "".join(chunk if is_code else fix_prose(chunk) for is_code, chunk in parts)
    prose = "".join(" " if is_code else chunk for is_code, chunk in _split_code(text))
    sentences = _sentences(prose)
    uncited = sum(1 for s in sentences if not _CITE_RE.search(s))
    return {"text": text, "cited": cited, "unknown": unknown,
            "sentences": len(sentences), "uncited": uncited}
