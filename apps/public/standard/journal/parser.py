"""Journal markdown parsing — mood emoji map, entry regex, section extract/replace."""

from __future__ import annotations

import re

MOOD_EMOJI = {"great": "😊", "good": "🙂", "okay": "😐", "low": "😔", "bad": "😢"}
MOOD_SCORE = {"great": 5, "good": 4, "okay": 3, "low": 2, "bad": 1}
EMOJI_TO_MOOD = {v: k for k, v in MOOD_EMOJI.items()}
ENTRY_PATTERN = re.compile(r"^- \*\*(\d{2}:\d{2})\*\*\s+(\S+)\s+(.*)")
# Timeless manual entry: "- <emoji?> <text>" — accepts hand-written lines that
# weren't created via the API. Leading token is treated as the emoji only when
# it's non-ASCII (so a plain "- Note about X" parses as text with no emoji).
TIMELESS_ENTRY_PATTERN = re.compile(r"^- (\S+)(?:\s+(.*))?$")

# Authorship marker (authorship-boundary rule): a trailing HTML comment the
# reactor / any AI caller appends to an entry line so the UI can tell a
# system-written breadcrumb from a human entry. Invisible in rendered markdown
# (incl. Obsidian); parse_entries strips it back out so `text` stays clean and
# exposes `auto: True`. Absence ⇒ human-authored (the 50_Journal/ default).
AUTHOR_MARKER = "<!--eos:ai-->"

# A Markdown link in an entry, "[label](address)", never an image "![…](…)".
# The address may hold one level of parentheses ("…/Foo_(bar)") and no space or
# control character. Lengths are capped so a pasted run of "[" costs
# milliseconds, not seconds. The day list renders a link from the same pattern
# (pages/journal-links.js; tests/fixtures/journal_markdown_links.json holds
# what both must find); a one-line preview shows every link as its label,
# whether or not the day list would make it clickable.
MARKDOWN_LINK = re.compile(
    r"(?<!!)\[([^\]\n]{1,300})\]\(((?:[^()\x00-\x20\x7f]|\([^()\x00-\x20\x7f]*\)){1,2000})\)"
)
PREVIEW_CHARS = 120


def entry_preview(text: str) -> str:
    """One line of an entry for a list. Each link becomes its label before the
    cut, so the preview never shows a link half-written ("[zero](/nutr")."""
    return MARKDOWN_LINK.sub(r"\1", (text or "").strip())[:PREVIEW_CHARS]


def _split_author_marker(text: str) -> tuple[str, bool]:
    """(clean_text, is_auto) — strip a trailing AUTHOR_MARKER if present."""
    t = (text or "").rstrip()
    if t.endswith(AUTHOR_MARKER):
        return t[: -len(AUTHOR_MARKER)].rstrip(), True
    return text, False


def parse_entries(content: str) -> list[dict]:
    """Parse journal entries from ### Journal section."""
    entries = []
    in_section = False
    for line in content.split("\n"):
        if line.strip() == "### Journal":
            in_section = True
            continue
        if in_section and line.startswith("### "):
            break
        if not in_section:
            continue
        stripped = line.strip()
        m = ENTRY_PATTERN.match(stripped)
        if m:
            emoji = m.group(2)
            text, auto = _split_author_marker(m.group(3))
            entries.append(
                {
                    "time": m.group(1),
                    "mood": EMOJI_TO_MOOD.get(emoji, "okay"),
                    "emoji": emoji,
                    "text": text,
                    "auto": auto,
                }
            )
            continue
        # Skip task checkboxes — `- [ ]` / `- [x]` are owned by get_tasks(),
        # not journal entries. Without this guard the timeless fallback
        # below would surface them as ghost entries in the UI.
        if stripped.startswith(("- [ ]", "- [x]", "- [X]")):
            continue
        m = TIMELESS_ENTRY_PATTERN.match(stripped)
        if m:
            head = m.group(1) or ""
            tail = (m.group(2) or "").strip()
            # First token is an emoji only if it's non-ASCII; otherwise treat
            # the whole "- ..." as plain text with no emoji.
            if head and not head.isascii():
                emoji = head
                text = tail
            else:
                emoji = ""
                text = (head + (" " + tail if tail else "")).strip()
            text, auto = _split_author_marker(text)
            if not text and not emoji:
                continue
            entries.append(
                {
                    "time": "",
                    "mood": EMOJI_TO_MOOD.get(emoji, "okay"),
                    "emoji": emoji,
                    "text": text,
                    "auto": auto,
                }
            )
    return entries


def extract_section(content: str, header: str) -> str:
    """Extract text under a specific ### header."""
    lines = content.split("\n")
    result = []
    in_section = False
    for line in lines:
        if line.strip() == header:
            in_section = True
            continue
        if in_section and line.startswith("### ") or (in_section and line.startswith("## ")):
            break
        if in_section:
            result.append(line)
    return "\n".join(result).strip()


def replace_section(content: str, header: str, new_text: str) -> str:
    """Replace text under a specific ### header."""
    lines = content.split("\n")
    result = []
    in_section = False
    replaced = False
    for line in lines:
        if line.strip() == header:
            result.append(line)
            result.append("")
            result.append(new_text)
            result.append("")
            in_section = True
            replaced = True
            continue
        if in_section and (line.startswith("### ") or line.startswith("## ")):
            in_section = False
        if not in_section:
            result.append(line)
    if not replaced:
        result.append(f"\n{header}\n\n{new_text}\n")
    return "\n".join(result)
