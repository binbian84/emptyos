"""What Telegram needs to show a sent video at its real shape — stdlib only.

``sendVideo`` takes ``width``, ``height``, ``duration`` and a ``thumbnail``. Left
out, the phone may show the video as a SQUARE tile until it is opened: on
2026-10-14 the user reported that 16:9 MV previews (1280x720, square pixels,
faststart) sent without them arrived square. The file was fine; the call was not.

The file is untrusted input, so two things are fixed before ffprobe/ffmpeg see it:

- **They read a private copy made from the guarded handle**, never the path. The
  outgoing guard approved one open file; a path re-opened later can be a symlink
  swapped in since, and the thumbnail is uploaded, so what is probed must be the
  bytes that were approved.
- **The demuxer is pinned by extension.** Left to choose by content, ffmpeg reads
  a text file named ``a.mp4`` as an ffconcat script and follows the paths in it —
  measured by the hostile review: a script naming ``secrets/clip.mp4`` returned
  that clip's size, from a directory the guard refuses.

Either tool can be missing or fail; the caller then sends without the fields and
says so, rather than shipping a square tile silently.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

PROBE_TIMEOUT_S = 20
THUMB_TIMEOUT_S = 30
THUMB_MAX_PX = 320           # Bot API sendVideo: thumbnail width and height must not exceed 320
THUMB_MAX_BYTES = 200_000    # Bot API: "less than 200 kB" — decimal, as outgoing.MB is
DEMUXER = {".mp4": "mov", ".mov": "mov", ".mkv": "matroska", ".webm": "matroska"}
COPY_CHUNK = 1 << 20


def private_copy(fh, suffix: str, workdir: Path) -> Path:
    """Copy the guarded handle's bytes to workdir/clip<suffix>, leaving the handle where it was."""
    pos = fh.tell()
    dst = workdir / f"clip{suffix.lower()}"
    try:
        fh.seek(0)
        with open(dst, "wb") as out:
            shutil.copyfileobj(fh, out, COPY_CHUNK)
    finally:
        fh.seek(pos)    # the upload streams from here: a copy failing partway must not truncate it
    return dst


def _demuxer(path: Path) -> str:
    fmt = DEMUXER.get(path.suffix.lower())
    if fmt is None:
        raise ValueError(f"no pinned demuxer for {path.suffix}")
    return fmt


def probe(path: Path) -> tuple[dict, float | None]:
    """({"width", "height"[, "duration"]} as displayed, rotation applied; exact seconds or None), or raise.
    Duration is left out when the container does not record one (a piped WebM):
    absent is not zero, and a made-up 1 s shows as 0:01 on a 30 s clip."""
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-f", _demuxer(path), "-select_streams", "v:0",
         "-show_entries", "stream=width,height:stream_tags=rotate:stream_side_data=rotation:format=duration",
         "-of", "json", str(path)],
        capture_output=True, text=True, timeout=PROBE_TIMEOUT_S, check=True,
        stdin=subprocess.DEVNULL,
    ).stdout
    info = json.loads(out)
    stream = (info.get("streams") or [{}])[0]
    w, h = int(stream["width"]), int(stream["height"])
    rot = stream.get("tags", {}).get("rotate")
    for sd in stream.get("side_data_list", []) or []:
        rot = sd.get("rotation", rot)
    if rot is not None and abs(int(float(rot))) % 180 == 90:
        w, h = h, w                      # a phone clip stored landscape, shown portrait
    if w <= 0 or h <= 0:
        raise ValueError(f"no picture size in {path.name}")
    meta = {"width": w, "height": h}
    raw = info.get("format", {}).get("duration")
    try:
        seconds = float(raw)
    except (TypeError, ValueError):
        seconds = None
    if not seconds or seconds <= 0:
        return meta, None
    meta["duration"] = max(1, round(seconds))
    return meta, seconds


def thumbnail(path: Path, workdir: Path, seconds: float | None) -> Path:
    """A JPEG frame from inside the clip, inside a 320x320 box and under 200 kB."""
    out = workdir / "thumb.jpg"          # fixed name: a `%d` in a clip's name is an image2 pattern
    seeks = [min(1.0, seconds / 2), 0.0] if seconds else [0.0]
    for at in dict.fromkeys(seeks):      # a clip too short for the seek retries at its first frame
        for q in (4, 8, 14):
            out.unlink(missing_ok=True)
            subprocess.run(
                ["ffmpeg", "-v", "error", "-y", "-ss", f"{at:.2f}", "-f", _demuxer(path), "-i", str(path),
                 "-frames:v", "1",
                 "-vf", f"scale=w={THUMB_MAX_PX}:h={THUMB_MAX_PX}:force_original_aspect_ratio=decrease",
                 "-q:v", str(q), str(out)],
                capture_output=True, timeout=THUMB_TIMEOUT_S, stdin=subprocess.DEVNULL,
            )
            if not out.exists() or out.stat().st_size == 0:
                break                    # no frame at this seek; try the next one
            if out.stat().st_size < THUMB_MAX_BYTES:
                return out
    raise ValueError("no frame for a thumbnail under 200 kB")


def describe(path: Path, workdir: Path) -> tuple[dict, Path | None, str]:
    """(sendVideo fields, thumbnail path or None, warning — "" when complete).
    ``path`` must be a private copy (``private_copy``), never the caller's path."""
    try:
        meta, seconds = probe(path)
    except Exception as e:  # ffprobe missing, unreadable file, no video stream, refused container
        return {}, None, f"sent without width/height (probe failed: {type(e).__name__}); the phone may show it square"
    try:
        thumb = thumbnail(path, workdir, seconds)
    except Exception as e:
        return meta, None, f"sent without a thumbnail ({type(e).__name__})"
    return meta, thumb, ""


def describe_handle(fh, suffix: str, workdir: Path) -> tuple[dict, Path | None, str]:
    """``describe`` on a private copy of the guarded handle."""
    if not (shutil.which("ffprobe") and shutil.which("ffmpeg")):
        # no point copying up to 45 MB just to learn the tools are absent
        return {}, None, "sent without width/height (ffprobe/ffmpeg not found); the phone may show it square"
    try:
        copy = private_copy(fh, suffix, workdir)
    except Exception as e:
        return {}, None, f"sent without width/height (copy failed: {type(e).__name__}); the phone may show it square"
    return describe(copy, workdir)
