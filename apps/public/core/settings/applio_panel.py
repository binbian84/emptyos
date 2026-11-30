"""Settings — start and stop Applio (voice conversion) on demand.

A helper module rather than code in app.py, to keep the spine atomic (P4
Atomic, CLAUDE.md rule 4). Owns the three routes behind the Applio row on the System tab. The
launch itself lives in the ``applio`` plugin; this module only reaches it
through ``self.service("applio")`` and answers in-band when the plugin is not
loaded.

Applio no longer starts at login, so this is how it gets started and stopped
from a phone or any other device that reaches EmptyOS.

Cross-module callers reach methods here via ``self.X`` after re-binding.
No cross-module reach. Do not import from ``.app`` (it imports us, which would
cycle).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from emptyos.sdk import web_route

if TYPE_CHECKING:
    from .app import SettingsApp  # noqa: F401 — for type hints only


# ─── Bind to SettingsApp class as ──────────────────────────────────
#   api_applio_status = _applio_panel.api_applio_status
#   api_applio_start  = _applio_panel.api_applio_start
#   api_applio_stop   = _applio_panel.api_applio_stop
# Adding a new method here? Add a matching binding line in app.py.
# ──────────────────────────────────────────────────────────────────

_NO_PLUGIN = {"ok": False, "state": "unavailable", "error": "The Applio plugin is not loaded."}


@web_route("GET", "/api/applio", operator=True)
async def api_applio_status(self, request):
    applio = self.service("applio")
    if applio is None:
        return dict(_NO_PLUGIN)
    return {"ok": True, **await applio.status()}


@web_route("POST", "/api/applio/start", operator=True)
async def api_applio_start(self, request):
    applio = self.service("applio")
    if applio is None:
        return dict(_NO_PLUGIN)
    return await applio.start()


@web_route("POST", "/api/applio/stop", operator=True)
async def api_applio_stop(self, request):
    applio = self.service("applio")
    if applio is None:
        return dict(_NO_PLUGIN)
    return await applio.stop()
