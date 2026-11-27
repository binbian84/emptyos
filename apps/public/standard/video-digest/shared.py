"""video-digest — module-level constants + prompts + pure helpers.

Extracted from app.py so helper modules (queue/digest/listen) can import
these directly without cycling through the spine `.app` module.

Pure functions only — no `self`, no kernel access.
"""

from __future__ import annotations

import datetime
import math
import re
from decimal import ROUND_HALF_UP, Context, Decimal
from pathlib import Path
from urllib.parse import quote, quote_plus

from emptyos.sdk.media.subtitles import caption_seconds


# Canonical vault folder for Web-Clip digests. One declaration; every rel_path
# composed below derives from it, so a future move to vault_config() can be
# done in one place.
WEB_CLIPS_DIR = "30_Resources/Web-Clips"


# ---------------------------------------------------------------------------
# Prompts
# ---------------------------------------------------------------------------

DIGEST_SYSTEM = """You are an expert distiller of long-form talks and lectures.

You are given a YouTube transcript. Produce a structured digest in the user's voice
(first-person where appropriate; never marketing copy; never filler). The user
keeps the raw transcript separately — this digest is the synthesis, not a transcript
replay.

HARD CONSTRAINTS:
- Do NOT regurgitate the transcript verbatim or near-verbatim.
- Do NOT use marketing prose, hype words, or filler like "in conclusion".
- Do NOT drop concrete examples, names, dates, study citations, or numerical claims
  the speaker actually used — those are the digest's value.
- If the speaker draws a hard line between "what I can defend" vs "what I conjecture",
  preserve that line explicitly.
- Citations to canonical or peer-reviewed work (paper titles, year, journal) should
  be retained verbatim where mentioned.

STRUCTURE (markdown, no frontmatter):
## Thesis
One paragraph stating the central claim, in the user's voice.

## <Section per major argument>
Each section is 2-5 short paragraphs or a tight bullet list. Section headings must
name the argument, not generic labels like "Point 1".

## What I take away
2-4 bullets: durable conclusions worth holding onto.
"""

WEB_DIGEST_SYSTEM = """You are an expert distiller of web articles, docs pages, and tool pages.

You are given the readable text of one web page. Produce a structured digest in
the user's voice (first-person where appropriate; never marketing copy; never
filler). The goal is a note the user can REUSE later — not a bookmark blurb.

HARD CONSTRAINTS:
- Do NOT regurgitate the page verbatim or near-verbatim.
- Do NOT use marketing prose, hype words, or filler like "in conclusion".
- Do NOT drop concrete specifics the page actually carries — names, numbers,
  versions, commands, API names, dates, prices. Those are the digest's value.
- Do NOT invent content for a section the page can't support — write "(none)"
  for an empty section rather than padding it.
- If the page is a tool/product page, capture what it does, what it costs (if
  stated), and what it replaces — never its tagline.

STRUCTURE (markdown, no frontmatter):
## Summary
One tight paragraph: what this page is and its central claim or offer.

## Key points
3-8 bullets of substance. Keep concrete specifics verbatim.

## Reusable angles
2-4 bullets: how this could be reused — a topic angle to write about, a pattern
to apply, a comparison it enables. Anchor each to something specific on the page.

## Next steps
1-3 bullets: concrete follow-ups (try X, read the linked Y, compare against Z).
Only include steps the page itself motivates.
"""

DEFAULT_DOMAINS = [
    "ai-engineering",       # LLMs, agents, prompts, AI Engineer talks
    "software-engineering", # languages, design, craft (Pocock-style)
    "infrastructure",       # devops, deploy, observability
    "data-engineering",     # pipelines, data quality, ETL
    "buddhism",             # dharma, meditation (cross-corpus with KB domain)
    "cognitive-science",    # psychology, neuroscience, learning
    "tools",                # IDE, productivity software
    "business",             # strategy, hiring, leadership
    "other",                # fallback when nothing fits
]

CATEGORIZE_SYSTEM = """You assign a YouTube video digest to exactly ONE domain.

Vocabulary: {domains}

Output rules:
- Output ONLY the chosen domain identifier, lowercased, no quotes, no prose, no leading dash.
- If nothing fits any listed domain, output 'other'.
- Use the title + speaker + summary excerpt to decide.
"""


EXTRACTION_SYSTEM = """You are extracting durable knowledge from a video digest into KB-note candidates.

Each candidate is a structured object with these keys:
    kind: one of "concept" | "lesson" | "reference"
        - "concept": an explanatory standalone idea (a model, framework, distinction)
        - "lesson": a practical / hard-won applied insight ("when X, do Y")
        - "reference": a pointer at an external work, person, or canonical entity
    title: short noun phrase, ≤8 words, suitable as a note title
    slug: kebab-case slug (lowercase, hyphens, ascii) ≤40 chars
    domain: subject area (e.g. "buddhism", "ml", "leadership")
    topic: finer slice within the domain (optional)
    body: 3-8 sentences of substance, in the user's voice. Cite specifics (names,
          studies, numbers) where the source has them.

HARD CONSTRAINTS:
- Quality over quantity. 3-6 candidates total for a typical 25-minute talk.
- Do NOT propose candidates for trivia, examples, or one-liners.
- Do NOT propose candidates whose body would just paraphrase the title.
- Do NOT include any candidate whose substance the source itself flags as
  unverified speculation, unless the candidate is explicitly framed as such.

Output: ONLY a JSON array of candidates. No prose around it. No markdown fences.
"""


# ---------------------------------------------------------------------------
# Helpers (pure)
# ---------------------------------------------------------------------------

_VIDEO_ID_RE = re.compile(r"(?:v=|/shorts/|/embed/|youtu\.be/)([A-Za-z0-9_-]{11})")
_YT_HOST_RE = re.compile(r"https?://(?:www\.|m\.)?(?:youtube\.com/(?:watch|shorts/|embed/)|youtu\.be/)", re.IGNORECASE)
_DATE_PREFIX_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})")


def is_youtube_url(url: str) -> bool:
    return bool(url) and bool(_YT_HOST_RE.search(url))


def extract_video_id(url_or_id: str) -> str | None:
    s = (url_or_id or "").strip()
    if len(s) == 11 and "/" not in s and "?" not in s and ":" not in s:
        return s
    m = _VIDEO_ID_RE.search(s)
    return m.group(1) if m else None


def transcript_caption(text: object, start: object, duration: object) -> dict | None:
    """A caption with a real start and an optional known duration."""
    seconds = caption_seconds(start)
    if not isinstance(text, str) or not text.strip() or seconds is None:
        return None
    return {"text": text.strip(), "start": seconds, "duration": caption_seconds(duration)}


def _js_number(value: float) -> str:
    """``String(value)`` for a finite number, as JavaScript writes it, so a link
    built here matches one Listen builds. Both languages print the shortest
    digits that round-trip; they differ only in layout: JavaScript writes ``48``
    for 48.0, plain digits from 1e-6 up to 1e21, and ``1e-7`` / ``1e+21``
    outside that range, where Python writes ``1e-07`` / ``1e+21``."""
    text = repr(value)
    if value == 0:
        return "0"
    if 1e-6 <= abs(value) < 1e21:
        if "e" in text:
            text = format(Decimal(text), "f")
        return text[:-2] if text.endswith(".0") else text
    mantissa, exponent = text.split("e")
    power = int(exponent)
    return f"{mantissa}e{'+' if power > 0 else '-'}{abs(power)}"


SOURCE_URL_PATH_SAFE = "!*'"

# Room for every digit of a number below 1e21 with nine decimals.
_FIXED_CONTEXT = Context(prec=40, rounding=ROUND_HALF_UP)


def _js_to_fixed9(value: float) -> float:
    """``Number(value.toFixed(9))``: JavaScript rounds the float's exact binary
    value and takes the larger candidate on a tie (1.0009765625 -> 1.000976563),
    where Python's ``format`` would round half to even. From 1e21 up toFixed
    returns the number unchanged."""
    if not math.isfinite(value) or abs(value) >= 1e21:
        return value
    return float(_FIXED_CONTEXT.quantize(Decimal(value), Decimal("1e-9")))


def _form_value(text: str) -> str:
    # URLSearchParams' encoding: '*' kept, '~' escaped, space as '+'.
    return quote_plus(text, safe="*").replace("~", "%7E")


def cue_key(text: str, index: int) -> str:
    """Listen's cue: the row index plus FNV-1a over the caption's UTF-16 code
    units, so an edited caption no longer matches an old link."""
    signature = 0x811C9DC5
    data = text.encode("utf-16-le", "surrogatepass")
    for i in range(0, len(data), 2):
        signature = ((signature ^ (data[i] | data[i + 1] << 8)) * 0x01000193) & 0xFFFFFFFF
    digits = ""
    while True:
        signature, rest = divmod(signature, 36)
        digits = "0123456789abcdefghijklmnopqrstuvwxyz"[rest] + digits
        if not signature:
            return f"{index}-{digits}"


def transcript_source_url(digest_path: str, video_id: str, line: dict, index: int) -> str | None:
    """The link Listen's ``transcriptFragment`` makes for one caption row, built
    on the server so another app can open the exact row without Listen's script.
    Pinned to the same expected links as Listen by
    ``tests/fixtures/transcript_source_urls.json``."""
    text = line.get("text") if isinstance(line, dict) else None
    start = line.get("start") if isinstance(line, dict) else None
    if not digest_path or not video_id or not isinstance(text, str) or not text.strip():
        return None
    if isinstance(start, bool) or not isinstance(start, (int, float)) or not math.isfinite(start):
        return None
    params = [("v", video_id), ("t", _js_number(float(start)))]
    duration = line.get("duration")
    if duration and isinstance(duration, (int, float)) and not isinstance(duration, bool):
        # Listen drops an end that is not finite (1e308 + 1e308) before comparing.
        end = _js_to_fixed9(float(start) + float(duration))
        if math.isfinite(end) and end > start:
            params.append(("end", _js_number(end)))
    params.append(("cue", cue_key(text, index)))
    query = "&".join(f"{k}={_form_value(v)}" for k, v in params)
    # encodeURIComponent keeps !*'() too; Listen then escapes the brackets.
    return f"/video-digest/?{query}#{quote(digest_path, safe=SOURCE_URL_PATH_SAFE)}"


def slugify(text: str, max_len: int = 60) -> str:
    text = (text or "").strip().lower()
    text = re.sub(r"[^\w\s-]", "", text, flags=re.UNICODE)
    text = re.sub(r"[-\s]+", "-", text).strip("-")
    return text[:max_len] or "untitled"


def render_clip_note(meta: dict, summary: str) -> str:
    """Render frontmatter + body for the Web-Clips note."""
    today = datetime.date.today().isoformat()
    title = (meta.get("title") or "Untitled").replace('"', '\\"')
    speaker = meta.get("channel") or "Unknown"
    duration = meta.get("duration_s") or 0
    url = meta.get("url") or ""
    domain = (meta.get("domain") or "").strip()
    thumbnail = (meta.get("thumbnail") or "").strip()
    fm_tags = "\n".join(f"  - {t}" for t in ["web-clip", "video-digest"])
    transcript_stem = note_stem(meta, today) + ".transcript"
    domain_line = f"domain: {domain}\n" if domain else ""
    thumbnail_line = f"thumbnail: {thumbnail}\n" if thumbnail else ""
    fm = (
        "---\n"
        f'title: "{title}"\n'
        f"speaker: {speaker}\n"
        f"source: {url}\n"
        f"type: talk\n"
        f"clipped: {today}\n"
        f"duration_s: {duration}\n"
        f"{domain_line}"
        f"{thumbnail_line}"
        f"tags:\n{fm_tags}\n"
        f"related:\n"
        f'  - "[[{transcript_stem}]]"\n'
        "---\n\n"
    )
    # Embed the thumbnail at the top of the body so the note renders with a
    # poster image in markdown viewers. Plain `![]` link — the image lives on
    # YouTube's CDN, no local copy.
    body_prefix = f"![]({thumbnail})\n\n" if thumbnail else ""
    return fm + body_prefix + summary.strip() + "\n"


def render_web_note(meta: dict, summary: str) -> str:
    """Render frontmatter + body for a generic web-page Web-Clips note.

    Sibling of :func:`render_clip_note` (YouTube). Differences: ``type`` is
    ``article``, ``site`` replaces speaker/duration, there is no transcript
    sidecar link, and the tags carry ``link-digest`` so web clips stay
    queryable apart from video digests.
    """
    today = datetime.date.today().isoformat()
    title = (meta.get("title") or "Untitled").replace('"', '\\"')
    site = meta.get("channel") or "Unknown"
    url = meta.get("url") or ""
    domain = (meta.get("domain") or "").strip()
    fm_tags = "\n".join(f"  - {t}" for t in ["web-clip", "link-digest"])
    domain_line = f"domain: {domain}\n" if domain else ""
    fm = (
        "---\n"
        f'title: "{title}"\n'
        f"site: {site}\n"
        f"source: {url}\n"
        f"type: article\n"
        f"clipped: {today}\n"
        f"{domain_line}"
        f"tags:\n{fm_tags}\n"
        "---\n\n"
    )
    return fm + summary.strip() + "\n"


def normalize_domain(raw: str, vocabulary: list[str]) -> str:
    """Clean an LLM-emitted domain string and validate against the vocabulary.

    Falls back to ``"other"`` when the cleaned value is not in the vocabulary
    (or the vocabulary has no ``"other"`` entry — in which case the first
    vocabulary item wins, so we never return an unrecognised value).
    """
    chosen = (raw or "").strip().lower()
    # Take only the first line (LLMs sometimes add prose).
    chosen = chosen.splitlines()[0].strip() if chosen else ""
    # Strip leading dashes / quotes / backticks / bullets.
    chosen = chosen.lstrip("-•* `'\"").rstrip(" `'\".,;:")
    if chosen in vocabulary:
        return chosen
    return "other" if "other" in vocabulary else (vocabulary[0] if vocabulary else "other")


def _parse_frontmatter_from_disk(abs_path: Path) -> dict:
    """Last-resort frontmatter parser used by ``_resolve_digest`` when both
    VaultIndex's cached props and a force-`index_file` came back empty. Reads
    the file's YAML head and extracts simple ``key: value`` lines. Tolerant of
    missing or malformed frontmatter — returns ``{}`` rather than raising."""
    try:
        text = abs_path.read_text(encoding="utf-8")
    except Exception:
        return {}
    if not text.startswith("---"):
        return {}
    end = text.find("---", 3)
    if end < 0:
        return {}
    out: dict = {}
    for line in text[3:end].splitlines():
        s = line.strip()
        if not s or s.startswith("#") or ":" not in s:
            continue
        k, _, v = s.partition(":")
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def note_stem(meta: dict, today: str) -> str:
    speaker = meta.get("channel") or "Unknown"
    raw_title = meta.get("title") or "Untitled"
    safe_title = re.sub(r'[<>:"/\\|?*]', "", raw_title).strip()
    return f"{today} {speaker} - {safe_title}"


# ── Timestamp anchors ────────────────────────────────────────────────
# The timestamped transcript is fetched for Listen mode anyway, so the digest
# can be anchored to it for free: nothing linked a claim in the summary back to
# the second it was said, which is the one thing a transcript sidecar cannot
# give you without re-reading the whole thing.

# Appended to DIGEST_SYSTEM only when timestamps are actually available. Kept
# separate rather than folded into the base prompt because a pasted transcript
# carries no timestamps, and asking for anchors that cannot exist invites the
# model to invent them.
DIGEST_TIMESTAMP_CLAUSE = """

TIMESTAMPS:
The transcript lines are prefixed with [mm:ss] (or [h:mm:ss] past an hour).
Begin every `##` section heading line with the [mm:ss] anchor where that
argument STARTS, as: `## [12:34] Section name`.
- Use ONLY timestamps that appear in the transcript. Never invent, round to a
  neat number, or interpolate one.
- Anchor the ## Thesis section too, at the point the central claim is stated.
- Do not put timestamps anywhere else — not in body prose, not in bullets.
"""

_TS_ANCHOR_RE = re.compile(r"\[(\d{1,2}:\d{2}(?::\d{2})?)\]")


def format_timestamp(seconds: float) -> str:
    """Seconds -> ``mm:ss``, or ``h:mm:ss`` once past an hour."""
    total = max(0, int(seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def parse_timestamp(label: str) -> int | None:
    """``mm:ss`` / ``h:mm:ss`` -> seconds, or None if it isn't one."""
    parts = (label or "").split(":")
    if not 2 <= len(parts) <= 3 or not all(p.isdigit() for p in parts):
        return None
    nums = [int(p) for p in parts]
    if len(nums) == 2:
        m, s = nums
        h = 0
    else:
        h, m, s = nums
    if m > 59 or s > 59:
        return None
    return h * 3600 + m * 60 + s


def format_timestamped_transcript(lines: list[dict]) -> str:
    """``[{text, start}]`` -> ``[mm:ss] text`` per line, for the digest prompt."""
    out = []
    for ln in lines or []:
        txt = str((ln or {}).get("text") or "").strip()
        if not txt:
            continue
        try:
            start = float((ln or {}).get("start") or 0.0)
        except (TypeError, ValueError):
            start = 0.0
        out.append(f"[{format_timestamp(start)}] {txt}")
    return "\n".join(out)


def linkify_timestamps(summary: str, url: str) -> str:
    """Turn ``[mm:ss]`` anchors into deep links at that second in the video.

    Only rewrites anchors the model actually emitted; a digest without them is
    returned unchanged, so this is safe to run unconditionally. A malformed
    anchor (``[99:99]``) is left as literal text rather than linked to a
    nonsense offset — better a visible oddity than a link that silently lands
    at the wrong place.
    """
    base = (url or "").strip()
    if not base or not summary:
        return summary
    joiner = "&" if "?" in base else "?"

    def _sub(m: re.Match) -> str:
        label = m.group(1)
        secs = parse_timestamp(label)
        if secs is None:
            return m.group(0)
        return f"[[{label}]({base}{joiner}t={secs}s)]"

    return _TS_ANCHOR_RE.sub(_sub, summary)
