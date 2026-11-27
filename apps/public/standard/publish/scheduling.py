"""Publish — scheduled local builds with a human deployment gate.

Due drafts are flipped to ``publish: true`` (reversible/internal), then the
site is rebuilt and a proactive notification asks the user to deploy. This
module never calls ``publish.deploy``.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

from emptyos.sdk import atomic_write_text, scheduled, web_route
from emptyos.sdk.utils import set_frontmatter_field

if TYPE_CHECKING:
    from .app import PublishApp  # noqa: F401


def _scheduled_posts_enabled(self) -> bool:
    live = self.setting("publish.feature.publish-scheduled-posts.enabled", None)
    if live is not None:
        return bool(live)
    return bool(self.app_config("feature.publish-scheduled-posts.enabled", False))


def _publish_at_due(value: str, now: datetime | None = None) -> bool:
    raw = str(value or "").strip()
    if not raw:
        return False
    current = now or datetime.now().astimezone()
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=current.tzinfo)
        return parsed <= current
    except ValueError:
        return False


def _scheduled_for_site(self, site: dict, *, due_only: bool = False) -> list[dict]:
    now = datetime.now().astimezone()
    rows = []
    for item in self.scan(site, include_drafts=True):
        publish_at = item.get("publish_at", "")
        if not item.get("draft") or not publish_at:
            continue
        due = _publish_at_due(publish_at, now)
        if due_only and not due:
            continue
        rows.append(
            {
                "path": item.get("path", ""),
                "relative": item.get("relative", ""),
                "title": item.get("title", ""),
                "publish_at": publish_at,
                "due": due,
                "site": site.get("id", ""),
            }
        )
    return rows


async def _release_due_for_site(self, site: dict) -> dict:
    site_id = site.get("id", "")
    site_key = hashlib.sha256(site_id.encode()).hexdigest()
    pending = self.data_dir / "scheduled-builds" / site_key
    try:
        build_request = json.loads(pending.read_text(encoding="utf-8"))
    except FileNotFoundError:
        build_request = None
    resuming = build_request is not None

    released: list[dict] = []
    for item in self._scheduled_for_site(site, due_only=True):
        path = Path(item["path"])
        try:
            async with self.note_lock(path):
                content = await self.read(str(path))
                updated = set_frontmatter_field(content, "publish", "true")
                if build_request is None:
                    # Persist the build intent before a note can leave the due set.
                    request = {"id": uuid4().hex, "failure_reported": False}
                    await asyncio.to_thread(atomic_write_text, pending, json.dumps(request))
                    build_request = request
                if updated != content:
                    await self.write(str(path), updated, atomic=True)
            released.append(item)
        except Exception as exc:
            self.log_warn(f"scheduled publish release failed for {path}: {exc}")
            continue

        # A failed folder move must not drop an already-released post.
        try:
            self._mirror_post_location(path, True, site)
        except Exception as exc:
            self.log_warn(f"scheduled publish mirror failed for {path}: {exc}")

    if not released and not resuming:
        return {"site": site_id, "released": 0}

    try:
        stats = self.build(site)
    except Exception as exc:
        stats = {"error": str(exc) or type(exc).__name__}
        self.log_warn(f"scheduled publish build failed for {site_id}: {stats['error']}")
    await self.emit("publish:built", {**stats, "site": site_id})

    titles = [item["title"] for item in released[:3]]
    error = stats.get("error")
    if error:
        kind = "publish-build-failed"
        if released:
            text = (
                f"{len(released)} scheduled post{'s were' if len(released) != 1 else ' was'} "
                f"released, but the local build failed: {error}"
            )
        else:
            text = f"The scheduled build retry for {site_id} failed: {error}"
    else:
        kind = "publish-ready"
        if released:
            short_titles = "; ".join(title[:80] for title in titles)
            text = (
                f"{len(released)} scheduled post{'s are' if len(released) != 1 else ' is'} "
                f"built and ready to deploy: {short_titles}"
            )
        else:
            text = f"The scheduled build for {site_id} completed and is ready to deploy."

    if not error or not build_request["failure_reported"]:
        await self.proactive_notify_or_raw(
            kind=kind,
            text=text,
            dedup_key=f"{kind}:{site_id}:{build_request['id']}",
            priority="high" if error else "info",
            source="publish",
        )
        if error:
            build_request["failure_reported"] = True
            await asyncio.to_thread(atomic_write_text, pending, json.dumps(build_request))
    if not error:
        pending.unlink(missing_ok=True)
    return {
        "site": site_id,
        "released": len(released),
        "titles": titles,
        "build": stats,
        "deploy_required": not error,
    }


@scheduled("*/15 * * * *", id="publish-scheduled-posts")
async def scheduled_publish_posts(self):
    if not self._scheduled_posts_enabled():
        return {"enabled": False, "released": 0}
    results = []
    for site in self._load_sites():
        if site.get("mode") == "static-mirror":
            continue
        result = await self._release_due_for_site(site)
        if "build" in result:
            results.append(result)
    return {
        "enabled": True,
        "released": sum(row.get("released", 0) for row in results),
        "sites": results,
        "deploy_required": any(row["deploy_required"] for row in results),
    }


@web_route("GET", "/api/scheduled")
async def api_scheduled_posts(self, request):
    rows: list[dict] = []
    if self._scheduled_posts_enabled():
        for site in self._load_sites():
            if site.get("mode") != "static-mirror":
                rows.extend(self._scheduled_for_site(site))
    return {"enabled": self._scheduled_posts_enabled(), "posts": rows}
