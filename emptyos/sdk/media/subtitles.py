"""Subtitle and timing utilities."""

from __future__ import annotations

import math
import re
from html import escape
from pathlib import Path

# A BCP 47 language tag as a WebVTT header or a <track srclang> may carry it.
# generate_vtt writes only a value this accepts; a reader of such a file holds
# a claimed language to the same rule.
LANGUAGE_TAG = re.compile(r"[A-Za-z]{2,8}(-[A-Za-z0-9]{1,8})*")


def caption_seconds(raw: object) -> float | None:
    """Decode a numeric subtitle timestamp without manufacturing a zero on missing data."""
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    try:
        return max(0.0, float(raw)) if raw >= 0 and math.isfinite(raw) else None
    except OverflowError:
        return None


def compute_timings(seg_paths: list[Path], script: list[dict], gap_ms: int = 400) -> list[dict]:
    """Compute start/end ms for each segment from audio file durations."""
    from pydub import AudioSegment

    timings = []
    offset = 0
    for i, p in enumerate(seg_paths):
        try:
            dur = len(AudioSegment.from_file(str(p)))
        except Exception:
            dur = 3000
        timings.append(
            {
                "start_ms": offset,
                "end_ms": offset + dur,
                "speaker": script[i]["speaker"] if i < len(script) else "A",
                "text": script[i]["text"] if i < len(script) else "",
            }
        )
        offset += dur + gap_ms
    return timings


def audio_duration_ms(path: str | Path) -> int:
    """Total duration of an audio file in ms, or 0 if unreadable."""
    from pydub import AudioSegment

    try:
        return len(AudioSegment.from_file(str(path)))
    except Exception:
        return 0


def proportional_timings(total_ms: int, script: list[dict]) -> list[dict]:
    """Distribute a known total duration across script lines proportionally by
    text length.

    Used when per-turn audio files don't exist (a single combined file — e.g.
    VibeVoice single-pass dialogue) but the full duration IS known. Gives good-
    enough subtitle sync and a non-empty timeline so the slideshow can render.
    """
    if not script or total_ms <= 0:
        return []
    weights = [max(1, len((l.get("text") or ""))) for l in script]
    tot_w = sum(weights)
    timings = []
    offset = 0
    for i, line in enumerate(script):
        dur = (total_ms * weights[i]) // tot_w if tot_w else total_ms // len(script)
        end = total_ms if i == len(script) - 1 else offset + dur
        timings.append(
            {
                "start_ms": offset,
                "end_ms": end,
                "speaker": line.get("speaker", "A"),
                "text": line.get("text", ""),
            }
        )
        offset = end
    return timings


def _format_time(ms: int, separator: str) -> str:
    hours, ms = divmod(int(ms), 3600000)
    minutes, ms = divmod(ms, 60000)
    seconds, ms = divmod(ms, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}{separator}{ms:03d}"


def _cue_text(timing: dict, speaker_labels: bool) -> str:
    if not speaker_labels:
        return timing["text"]
    speaker = "Host A" if timing["speaker"] == "A" else "Host B"
    return f"{speaker}: {timing['text']}"


def generate_srt(timings: list[dict], output_path: str, *, speaker_labels: bool = True):
    """Generate SRT subtitle file from segment timings.

    ``speaker_labels`` prefixes each cue with ``Host A`` / ``Host B`` (the
    two-host podcast shape). A single-narrator video passes False, which writes
    the text alone and no longer requires a ``speaker`` key per timing.
    """

    lines = []
    for i, t in enumerate(timings):
        lines.extend(
            [
                str(i + 1),
                f"{_format_time(t['start_ms'], ',')} --> {_format_time(t['end_ms'], ',')}",
                _cue_text(t, speaker_labels),
                "",
            ]
        )
    Path(output_path).write_text("\n".join(lines), encoding="utf-8")


def generate_vtt(timings: list[dict], output_path: str | Path, *, speaker_labels: bool = True,
                 language: str | None = None, note: str | None = None) -> None:
    """Write UTF-8 WebVTT using the same millisecond intervals and speaker labels as SRT.

    ``language`` (a BCP 47 tag such as ``en``) is written as a ``Language:``
    header line and ``note`` as a ``NOTE`` block, so a file that leaves its app
    still says what language and which source it is. A NOTE is part of WebVTT;
    the header line is the legacy metadata form (as in YouTube exports), which
    the spec's parser reads past and drops. Checked: ffmpeg and Chromium show
    the same cues with or without both.
    """
    lines = ["WEBVTT"]
    if language and LANGUAGE_TAG.fullmatch(language):
        lines.append(f"Language: {language}")
    lines.append("")
    if note:
        # A NOTE ends at a blank line and may not contain "-->": keep it one plain
        # line, and turn any run of dashes before ">" into one, so "--->" cannot
        # leave a "-->" behind.
        text = re.sub(r"-{2,}>", "->", " ".join(note.split()))
        if text:
            lines.extend(("NOTE", text, ""))
    for timing in timings:
        start = _format_time(timing["start_ms"], ".")
        end = _format_time(timing["end_ms"], ".")
        # Preserve script text as text, including markup-like characters. A blank
        # line ends a cue, so keep the captured turn on one line.
        cue = escape(" ".join(_cue_text(timing, speaker_labels).splitlines()), quote=False)
        lines.extend((f"{start} --> {end}", cue, ""))
    Path(output_path).write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
