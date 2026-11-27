"""Review a generated HTML page by opening it, not by reading it.

A page whose source reads correctly can still open blank or throw on load, and
nothing that inspects the text can tell. Measured 2026-11-22 by opening each of
the 68 viz artifacts then stored on the author's machine: 6 were broken (3
showed one flat colour, the rest threw on load or when played), 62 opened
clean, and all 68 had passed every source-level check and been saved as good.

``review_html`` opens the page in the ``playwright`` plugin, records what it
throws, and looks at it at up to three moments. It returns the same
:class:`~emptyos.sdk.media.review.MediaVerdict` the audio and video reviews
return, so a caller treats all three alike.

Hard findings (``ok`` is False): the page did not load, it threw an uncaught
exception, it took its window to another address, or every frame looked at is
one flat colour. Soft findings: an
error on the console (the page's own ``console.error`` calls and the browser's,
such as a resource that failed to load), or a check that could not run.

Nobody has read the page, so it runs confined
(``PlaywrightPlugin.confine_page``): it can reach itself and the public web
(the CDN scripts most artifacts need), through a proxy that refuses this
machine and the private network, and it can load no other local file. It
runs in the same sandbox as the app's preview frame, so a page that reads
``localStorage`` at load fails here as it does there. What it was refused is
listed as soft findings. Only a local file can be reviewed.

It fails open. With no plugin, no working browser, a review that breaks or one
that runs out of time, the verdict passes, says why in ``soft``, and sets
``metrics["reviewed"]`` to False: read that key before treating a pass as a
pass. Without Pillow the page is still opened and its errors still judged, so
``reviewed`` stays True, and one soft finding says the blank check was skipped.

The judging is the pure :func:`judge_html`, tested without a browser.
"""

from __future__ import annotations

import asyncio
import shutil
import tempfile
import uuid
from pathlib import Path

from emptyos.sdk.media.html_record import _START_PLAYBACK_EXPR, _seek_expr, infer_duration_s
from emptyos.sdk.media.review import MediaVerdict, _verdict

# Where in the animation the later frames are taken, as shares of its length:
# the middle, and the end state the page is left showing.
SAMPLE_POINTS = (0.5, 1.0)
# A frame with this many colours or fewer is flat. One colour is the only value
# that cannot be a drawing: text on a background is already two.
FLAT_COLOUR_MAX = 1
# How many colours count_colours counts up to. Only "one, or more than one" is
# ever asked; the rest is kept so a log line can tell a sparse page from a rich one.
COLOUR_CAP = 64
# Display bounds, not thresholds: how many findings of one kind a verdict
# carries (the rest are counted), and how much of a load error is kept.
FINDING_LIMIT = 5
LOAD_ERROR_CHARS = 300
# Time for CDN scripts to load and a first frame to draw. The 2026-11-22 run
# used this value on all 68 artifacts and called no working page blank.
SETTLE_MS = 2500
# Time a played page is given to draw before it is looked at again. Needed for
# script-driven timelines, which the animation seek below cannot step.
AFTER_PLAY_MS = 1000
# The whole review's time limit. The slowest of the 68 took 6.9 s.
DEADLINE_S = 45.0
CLOSE_TIMEOUT_S = 10.0


def _listed(prefix: str, items: list) -> list[str]:
    """Up to FINDING_LIMIT findings, then one line saying how many more there were."""
    out = [f"{prefix}: {text}" for text in items[:FINDING_LIMIT]]
    if len(items) > FINDING_LIMIT:
        out.append(f"{prefix}: {len(items) - FINDING_LIMIT} more not shown")
    return out


def judge_html(
    *,
    load_error: str = "",
    page_errors: list | None = None,
    console_errors: list | None = None,
    blocked: list | None = None,
    elsewhere: str = "",
    frame_colours: list | None = None,
    watched: bool = True,
) -> MediaVerdict:
    """Turn what was observed about one page into a verdict. Pure.

    ``frame_colours`` holds one entry per frame looked at: its number of
    distinct colours, or None for a frame that could not be measured. The page
    is blank only when every frame was measured and every one is flat, because
    an animation may fairly open on an empty stage. ``watched`` is False when
    the browser was not recording the page's errors, which makes an empty
    ``page_errors`` mean nothing. ``blocked`` lists requests the page was
    refused; a refusal is soft, and whatever the page then throws for want of
    the request is judged like any other error. ``elsewhere`` is the address
    the page took its window to: the frames looked at are then another page's,
    so it is a hard finding.
    """
    page_errors = list(page_errors or [])
    console_errors = list(console_errors or [])
    blocked = list(blocked or [])
    frames = list(frame_colours or [])
    metrics = {
        "reviewed": True,
        "page_errors": len(page_errors),
        "console_errors": len(console_errors),
        "blocked_requests": len(blocked),
        "frames": len(frames),
        "frame_colours": frames,
    }
    if load_error:
        return _verdict([f"the page did not load: {load_error}"], [], metrics)

    hard = _listed("uncaught error", page_errors)
    if elsewhere:
        hard.append(f"the page left for another address: {elsewhere[:LOAD_ERROR_CHARS]}")
    soft = _listed("console error", console_errors) + _listed("blocked request", blocked)
    if not watched:
        soft.append("page errors were not recorded, so an empty list proves nothing")
    measured = [n for n in frames if n is not None]
    if not frames or len(measured) < len(frames):
        soft.append("blank check skipped: not every frame could be measured")
    elif all(n <= FLAT_COLOUR_MAX for n in measured):
        hard.append(f"the page is blank: all {len(frames)} frames looked at are one flat colour")
    return _verdict(hard, soft, metrics)


def not_reviewed(reason: str) -> MediaVerdict:
    """A passing verdict that says the review did not run, and why."""
    return _verdict([], [f"not reviewed: {reason}"], {"reviewed": False})


def count_colours(png_path: str | Path) -> int | None:
    """Distinct colours in a screenshot, up to COLOUR_CAP, or None when it cannot be measured.

    Every pixel is counted. A reduced copy would miss exactly the pages most
    like a blank one: a hairline grid or a chart's bare axes on a flat ground."""
    try:
        from PIL import Image  # noqa: PLC0415 - Pillow is an optional extra
    except ImportError:
        return None
    try:
        with Image.open(png_path) as im:
            colours = im.convert("RGB").getcolors(maxcolors=COLOUR_CAP)
    except (OSError, ValueError):
        return None
    return COLOUR_CAP if colours is None else len(colours)


async def review_html(
    plugin,
    source: str | Path,
    *,
    context_id: str | None = None,
    settle_ms: int = SETTLE_MS,
    after_play_ms: int = AFTER_PLAY_MS,
    viewport: str | dict | None = "1280x720",
    max_duration_s: float = 30.0,
    deadline_s: float = DEADLINE_S,
) -> MediaVerdict:
    """Open ``source`` (the path of a local HTML file) in the browser plugin and judge what it shows.

    Frames are looked at in this order: once the page has settled; then, if the
    page has a play control or an animation of known length, after starting it
    (at each of SAMPLE_POINTS when the length is known, else once). A static
    page is looked at once.

    ``context_id`` only labels the browser context. Each call opens its own and
    closes it, so two reviews never share a page or each other's errors.
    Never raises (cancellation aside): a page that will not open is a hard
    finding, and anything that stops the review itself is a not-reviewed pass.
    """
    if plugin is None:
        return not_reviewed("the playwright plugin is not installed")
    try:
        if not await plugin.available():
            return not_reviewed("playwright or its browser is not installed")
    except Exception as e:  # noqa: BLE001 - a probe that throws means "cannot review"
        return not_reviewed(f"the browser probe failed: {e}")

    src = str(source)
    if "://" in src:
        return not_reviewed("only a local file is reviewed, and this is an address")
    url = Path(src).resolve().as_uri()
    cid = f"{context_id or 'htmlreview'}-{uuid.uuid4().hex[:8]}"
    shots = Path(tempfile.mkdtemp(prefix="eos-htmlreview-"))
    try:
        # cm.expired() is the only proof the deadline fired: a TimeoutError can
        # also be the page's or the browser's own (.claude/rules/dev-gotchas.md).
        async with asyncio.timeout(deadline_s if deadline_s and deadline_s > 0 else None) as cm:
            return await _observe(plugin, url, cid, shots, settle_ms=settle_ms,
                                  after_play_ms=after_play_ms, viewport=viewport,
                                  max_duration_s=max_duration_s)
    except Exception as e:  # noqa: BLE001 - the review broke, not the page
        if isinstance(e, TimeoutError) and cm.expired():
            return not_reviewed(f"the review ran out of time after {deadline_s:g} s")
        return not_reviewed(f"the review failed: {e}")
    finally:
        try:
            await asyncio.wait_for(plugin.close_context(cid), CLOSE_TIMEOUT_S)
        except Exception:  # noqa: BLE001
            pass
        finally:
            shutil.rmtree(shots, ignore_errors=True)   # at most three small PNGs


async def _observe(plugin, url, cid, shots, *, settle_ms, after_play_ms, viewport, max_duration_s) -> MediaVerdict:
    frames: list = []

    async def look() -> None:
        path = shots / f"f{len(frames)}.png"
        await plugin.screenshot(path=str(path), context_id=cid)
        frames.append(await asyncio.to_thread(count_colours, path))

    # Confined from the context's first moment: nobody has read this page, so
    # it gets itself and the public web, not this machine or the network
    # behind it. Then a blank page. If either fails, the browser is what is
    # broken (not installed, will not launch, cannot be confined, a bad
    # viewport), and the page was never opened.
    await plugin.confine_page(url, context_id=cid)
    await plugin.navigate("about:blank", wait="load", context_id=cid, viewport=viewport)
    try:
        await plugin.navigate(url, wait="load", context_id=cid)
    except Exception as e:  # noqa: BLE001 - the page failing to open is the finding
        return judge_html(load_error=str(e)[:LOAD_ERROR_CHARS])
    await asyncio.sleep(max(0, settle_ms) / 1000.0)
    await look()

    played = None
    try:
        played = (await plugin.eval(_START_PLAYBACK_EXPR, context_id=cid)).get("value")
    except Exception:  # noqa: BLE001 - a page with no play control is normal
        pass
    duration_s = min(await infer_duration_s(plugin, cid) or 0.0, max_duration_s)
    if played or duration_s > 0:
        await asyncio.sleep(max(0, after_play_ms) / 1000.0)
        if duration_s > 0:
            for share in SAMPLE_POINTS:
                await plugin.eval(_seek_expr(duration_s * share * 1000.0), context_id=cid)
                await look()
        else:
            await look()

    seen = await plugin.page_errors(context_id=cid)   # last, so playing is covered too
    return judge_html(
        page_errors=seen.get("errors"),
        console_errors=seen.get("console"),
        blocked=seen.get("blocked"),
        elsewhere=seen.get("elsewhere") or "",
        frame_colours=frames,
        watched=bool(seen.get("watched")),
    )
