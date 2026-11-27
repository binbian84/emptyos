"""Validated Android surfaces published by loaded EmptyOS apps.

The client renders only this small, read-only contract. A manifest cannot make
the Android host fetch an arbitrary URL or invoke an undeclared app route.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import threading
import tomllib
import unicodedata
import uuid
from pathlib import Path

from emptyos.runtime.atomic_io import atomic_write_text

_FIELD = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")
_PATH = re.compile(r"^/api/[a-zA-Z0-9_/-]+$")
_NATIVE_OWNERS = {"reader": "reader", "notebook": "notebook", "papers": "library"}
_MOBILE_ID_LOCK = threading.Lock()


def mobile_workspace_id(data_dir: Path, vault_path: Path | None) -> str:
    """An opaque cache identity stable across URLs but separate for each Vault."""
    path = Path(data_dir) / "mobile-workspace-id"
    with _MOBILE_ID_LOCK:
        try:
            seed = uuid.UUID(path.read_text(encoding="ascii").strip()).hex
        except FileNotFoundError:
            path.parent.mkdir(parents=True, exist_ok=True)
            seed = uuid.uuid4().hex
            atomic_write_text(path, seed + "\n")
    vault = str(Path(vault_path).resolve()).casefold() if vault_path else ""
    return hashlib.sha256((seed + "\0" + vault).encode("utf-8")).hexdigest()[:32]


def register_mobile_workspace_guard(server, kernel) -> None:
    """Reject stale mobile reads/writes before dispatch; register INSIDE auth."""
    from starlette.middleware.base import BaseHTTPMiddleware
    from starlette.responses import JSONResponse

    class MobileWorkspaceGuard(BaseHTTPMiddleware):
        async def dispatch(self, request, call_next):
            expected = request.headers.get("X-EmptyOS-Workspace")
            if expected is None:
                return await call_next(request)
            current = mobile_workspace_id(kernel.config.data_dir, kernel.config.notes_path)
            if expected != current:
                return JSONResponse({"error": "workspace_changed"}, status_code=409,
                                    headers={"X-EmptyOS-Workspace": current})
            response = await call_next(request)
            response.headers["X-EmptyOS-Workspace"] = current
            return response

    server.add_middleware(MobileWorkspaceGuard)


#: Version of the shape vocabulary this server speaks: 1 = the ``native`` and ``list`` kinds;
#: 2 = a list may carry ``create`` (a form that adds a row) and ``actions`` (buttons on a row).
#: Raise it when a kind or a field a client must understand is added, and give that kind the
#: new number in ``_KIND_PROTOCOL``. A client draws an entry only when its own supported
#: protocol (``ShapeRegistry.SUPPORTED_PROTOCOL`` in the Android client) is at least the
#: entry's ``min_shape_protocol``; anything newer is shown as "needs a newer app", so a
#: server can add a shape before every phone can draw it.
SHAPE_PROTOCOL = 2
#: The protocol each shape kind first appeared in.
_KIND_PROTOCOL = {"native": 1, "list": 1}
#: The protocol the parts of a list first appeared in. A list stays drawable by an older
#: client, which shows it read-only; a client draws a part only when it speaks that protocol.
_PART_PROTOCOL = {"create": 2, "actions": 2}
#: What a form field may be. The names are the SDK's column types (emptyos/sdk/column_types.py).
_FIELD_TYPES = {"text", "long-text", "number", "date", "checkbox", "select"}
_MAX_FIELDS = 12
_MAX_ACTIONS = 4
_MAX_OPTIONS = 40
_UNSET = object()
_HEX64 = re.compile(r"^[0-9a-f]{64}$")


class LiveDeclarations:
    """``[provides.mobile]`` as it is written on disk now, not as it was at boot.

    Manifests are parsed once when the daemon starts, so an edited declaration would
    otherwise wait for a restart. A table is declarative and is validated again each time
    (a list must name a route its app really registers), which makes re-reading it safe. Each manifest is re-parsed only when its
    modification time or size moves. Only the table is re-read: the app's id, name and web
    prefix stay as booted, and an app added after boot is not discovered here.
    """

    def __init__(self) -> None:
        self._seen: dict[str, tuple[tuple[int, int], object, str | None, object]] = {}

    def config(self, manifest) -> tuple[object, str | None]:
        """Return ``(table or None, error)``. On an unreadable file the last good table stands."""
        booted = manifest.provides.get("mobile")
        path = Path(manifest.path) / "manifest.toml"
        cached = self._seen.get(manifest.id)
        try:
            stat = path.stat()
        except OSError:
            # Editors that save by delete-then-rename leave a moment with no file.
            if cached is None:
                return booted, None
            return cached[1], "manifest.toml is missing; the previous declaration stays in use"
        stamp = (stat.st_mtime_ns, stat.st_size)
        if cached and cached[0] == stamp:
            return cached[1], cached[2]
        try:
            with open(path, "rb") as handle:
                data = tomllib.load(handle)
            provides = data.get("provides", {})
            table, error = (provides.get("mobile") if isinstance(provides, dict) else None), None
            labels = data.get("i18n")
        except (OSError, ValueError) as exc:
            # ValueError covers a TOML syntax error and a file that is not UTF-8. Mid-edit
            # files are common: keep serving what worked and say why.
            table = cached[1] if cached else booted
            labels = cached[3] if cached else _booted_labels(manifest)
            error = f"manifest.toml cannot be read ({type(exc).__name__}); the previous declaration stays in use"
        self._seen[manifest.id] = (stamp, table, error, labels)
        return table, error

    def labels(self, manifest) -> object:
        """``[i18n]`` as the last :meth:`config` call for this app read it (call that first)."""
        cached = self._seen.get(manifest.id)
        return cached[3] if cached is not None else _booted_labels(manifest)


def _booted_labels(manifest) -> object:
    raw = getattr(manifest, "raw", None)
    return raw.get("i18n") if isinstance(raw, dict) else None


#: An app's own translations of the labels it sends the phone, ``[i18n.<language>]``.
_LANGUAGE = re.compile(r"^[a-z]{2,3}$")
_MAX_LABELS = 120
_LABEL_CHARS = 80
_TRANSLATION_CHARS = 200


def _plain(text: str) -> bool:
    """Text a label may show: no control, line-separator or direction characters."""
    return not any(unicodedata.category(c) == "Cc" or c in "\u2028\u2029\ufeff\u061c\u200e\u200f"
                   or "\u202a" <= c <= "\u202e" or "\u2066" <= c <= "\u2069" for c in text)


def labels_part(raw) -> tuple[dict | None, str | None]:
    """``[i18n.<language>]`` checked, or the reason it is refused.

    An app writes its own translations of the labels it puts on the phone (a panel's title, a
    tile's label), which no table in the phone has: a personal app's above all. A label may
    have ``%s`` gaps the phone fills with whatever the label carries there ("🔴 Wilting %s"
    with an arrow); the translation must have as many. One bad entry withholds the app's whole
    table, as one bad part withholds a mobile entry, so a half-translated app is never shown.
    """
    if raw is None:
        return None, None
    if not isinstance(raw, dict):
        return None, "[i18n] must be a table of languages"
    out: dict[str, dict[str, str]] = {}
    for lang, table in raw.items():
        if not isinstance(lang, str) or not _LANGUAGE.fullmatch(lang):
            return None, f"[i18n.{lang}]: a language is a two- or three-letter code such as zh"
        if lang == "en":
            # English is the one language labels are written in; a table for it would only
            # let an app rewrite labels on an English phone.
            return None, "[i18n.en]: labels are written in English; there is nothing to translate into it"
        if not isinstance(table, dict):
            return None, f"[i18n.{lang}] must be a table of label = translation"
        if len(table) > _MAX_LABELS:
            return None, f"[i18n.{lang}] has more than {_MAX_LABELS} labels"
        for english, translated in table.items():
            where = f"[i18n.{lang}] {english!r}"
            if not isinstance(translated, str):
                return None, f"{where}: the translation must be text"
            if not english.strip() or english != english.strip() or len(english) > _LABEL_CHARS or not _plain(english):
                return None, f"{where}: a label is plain text of up to {_LABEL_CHARS} characters, with no surrounding spaces"
            if not english.replace("%s", "").strip():
                return None, f"{where}: a label needs words besides its gaps"
            if (not translated.strip() or translated != translated.strip()
                    or len(translated) > _TRANSLATION_CHARS or not _plain(translated)):
                return None, f"{where}: a translation is plain text of up to {_TRANSLATION_CHARS} characters, with no surrounding spaces"
            if english.count("%s") != translated.count("%s") or english.count("%s") > 2:
                return None, f"{where}: the translation must keep the label's %s gaps (at most two)"
        if table:
            out[lang] = dict(table)
    return (out or None), None


def client_release(data_dir: Path) -> dict | None:
    """The Android client build published on this PC, or None when there is none.

    ``scripts/publish_android_client.py`` writes ``data/mobile-client/client.json`` beside the
    package. The entry is offered only when the file it names is present at the recorded size.
    """
    folder = Path(data_dir) / "mobile-client"
    try:
        info = json.loads((folder / "client.json").read_text(encoding="utf-8"))
        name, code, size = info["file"], info["version_code"], info["size"]
        sha256, version = info["sha256"], info["version_name"]
        valid = (
            isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9._-]+\.apk", name)
            and isinstance(code, int) and not isinstance(code, bool) and code > 0
            and isinstance(size, int) and not isinstance(size, bool) and size > 0
            and isinstance(sha256, str) and _HEX64.fullmatch(sha256)
            and isinstance(version, str) and version
        )
        package = folder / name
        if not valid or not package.is_file() or package.stat().st_size != size:
            return None
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return {"version_code": code, "version_name": version, "sha256": sha256, "size": size, "file": name}


def catalog_row(manifest, entry: dict) -> dict:
    """One app as the phone needs it: who it is, and how to draw it. Nothing else is sent,
    so nothing else (load state, description, launcher grouping) can change the version."""
    return {"id": manifest.id, "name": manifest.name, "version": getattr(manifest, "version", ""), "mobile": entry}


def build_catalog(rows: list[dict], errors: list[dict], client: dict | None, labels: dict | None = None) -> dict:
    """The document a client syncs: what to draw, what was refused, and which build is current.

    ``version`` is a hash of everything a client is sent to draw, so "did anything change" is
    one string comparison and an unchanged catalog costs the phone no rewrite. ``errors`` is
    for the developer and is left out of the hash. ``labels`` (each app's own translations,
    ``{app_id: {language: {label: translation}}}``) is sent and hashed only when some app
    declares any, so a PC without them serves the same document as before.
    """
    apps = sorted((row for row in rows if row.get("mobile")), key=lambda row: str(row.get("id")))
    release = {key: client[key] for key in ("version_code", "version_name", "sha256", "size")} if client else None
    body = {"shape_protocol": SHAPE_PROTOCOL, "apps": apps, "client": release}
    if labels:
        body["labels"] = labels
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=True).encode("utf-8")).hexdigest()
    return {**body, "version": digest[:32], "errors": sorted(errors, key=lambda e: (str(e.get("app")), str(e.get("error"))))}


async def assemble_catalog(manifests, *, live: LiveDeclarations, instances, ensure_mounted, failed_loads: dict,
                           data_dir: Path, is_operator: bool, logged: dict, warn,
                           errored: frozenset = frozenset()) -> dict:
    """Build the catalog for the enabled ``manifests``.

    - An app in ``errored`` (it failed to start) is reported and left out, whatever it declares.
    - Each declaration is read as it is on disk now (``live``), off the event loop.
    - A ``list`` needs its app loaded so its route can be checked; ``ensure_mounted(app_id)``
      loads it and returns None or the reason it failed. A ``native`` entry is a screen built
      into the client and needs no app instance, so it is published without loading anything.
    - A load that failed is remembered in ``failed_loads`` and not attempted again by a later
      sync: phones sync every minute, and re-running an app's setup that often is not a retry
      policy. The app is tried again when someone opens it, or after a restart.
    - Every refusal is returned in ``errors``. ``warn(message)`` is called when an app's
      refusals appear or change (``logged`` remembers them), not on every sync. Outside
      operator posture the reasons are reduced to "not available": they can quote a load error.
    """
    declared, client = await asyncio.to_thread(
        lambda: ([(m, *live.config(m), live.labels(m)) for m in manifests], client_release(data_dir)))
    rows: list[dict] = []
    problems: dict[str, list[str]] = {}
    translated: list[tuple[str, dict]] = []
    for manifest, config, read_error, raw_labels in declared:
        found = problems.setdefault(manifest.id, [])
        if read_error:
            found.append(read_error)
        # An app's labels reach the phone whether or not it has a screen there: its home
        # panels are shown on Home either way.
        labels, label_error = labels_part(raw_labels)
        if label_error:
            found.append(label_error)
        elif labels and manifest.id not in errored:
            translated.append((manifest.id, labels))
        if config is None:
            continue
        if manifest.id in errored:
            # Its routes are not mounted: a card for it on the phone would only lead to errors.
            found.append("app failed to start; see the system log")
            continue
        instance = instances.get(manifest.id)
        if instance is None and isinstance(config, dict) and config.get("kind") == "list":
            failure = failed_loads.get(manifest.id)
            if failure is None:
                # Shielded: a phone that gives up waiting must not cancel an app's setup
                # half way and leave a half-started instance behind.
                failure = await asyncio.shield(ensure_mounted(manifest.id))
                if failure:
                    failed_loads[manifest.id] = failure
            if failure:
                found.append(f"app did not load: {failure}")
                continue
            instance = instances.get(manifest.id)
        failed_loads.pop(manifest.id, None)
        entry, error = mobile_entry(manifest, instance, config)
        if error:
            found.append(error)
        elif entry:
            rows.append(catalog_row(manifest, entry))
    # Kept per app: the phone applies an app's words only to that app's own labels, so one app
    # can never change what another app's button says ("Delete" read as "Archive").
    labels = dict(sorted(translated, key=lambda pair: pair[0]))
    current = {app: tuple(reasons) for app, reasons in problems.items() if reasons}
    for app, reasons in current.items():
        if logged.get(app) != reasons:
            for reason in reasons:
                warn(f"mobile shape for '{app}' not published: {reason}")
    logged.clear()
    logged.update(current)
    errors = [{"app": app, "error": reason if is_operator else "not available"}
              for app, reasons in current.items() for reason in reasons]
    return build_catalog(rows, errors, client, labels)


def register_mobile_catalog_routes(server, kernel, ensure_mounted) -> None:
    """The Android client's catalog and published build.

    ``ensure_mounted`` is the server's lazy loader: ``await ensure_mounted(app_id)`` returns
    None once the app is loaded and its routes are mounted, or the reason it failed.
    """
    from fastapi.responses import FileResponse, JSONResponse

    live = LiveDeclarations()
    failed_loads: dict[str, str] = {}
    logged: dict[str, tuple] = {}

    @server.get("/api/mobile/catalog")
    async def mobile_catalog(have: str = ""):
        """Everything the Android client draws, with a version it can compare.

        Unlike `/api/apps` this reads each declaration from disk as it is now, publishes a
        list app nobody has opened since boot, and reports refused declarations.
        """
        enabled = kernel.apps.enabled_ids()
        manifests = [m for m in kernel.apps.manifests.values() if m.id in enabled and not m.parked]
        errored = frozenset(m.id for m in manifests if kernel.apps.state_of(m.id).value == "error")
        catalog = await assemble_catalog(
            manifests, errored=errored, live=live, instances=kernel.apps.instances, ensure_mounted=ensure_mounted,
            failed_loads=failed_loads, data_dir=kernel.config.data_dir,
            is_operator=kernel.config.web_is_operator, logged=logged,
            warn=lambda message: kernel.syslog.warn("mobile", message))
        if have and have == catalog["version"]:
            return {"unchanged": True, "version": catalog["version"],
                    "shape_protocol": catalog["shape_protocol"], "errors": catalog["errors"]}
        return catalog

    @server.get("/api/mobile/client/apk")
    async def mobile_client_apk():
        """The published Android build. Bytes, not a page: never rewritten on the way out."""
        release = await asyncio.to_thread(client_release, kernel.config.data_dir)
        if not release:
            return JSONResponse({"error": "no Android client is published on this PC"}, status_code=404)
        return FileResponse(
            str(Path(kernel.config.data_dir) / "mobile-client" / release["file"]),
            media_type="application/octet-stream",
            headers={"Content-Disposition": f'attachment; filename="{release["file"]}"'},
        )


def mobile_entry(manifest, instance, config=_UNSET) -> tuple[dict | None, str | None]:
    """Return a safe catalog entry, or a reason the declaration is unusable.

    ``config`` overrides the table parsed at boot (see :class:`LiveDeclarations`).
    """
    if config is _UNSET:
        config = manifest.provides.get("mobile")
    if config is None:
        return None, None
    if not isinstance(config, dict):
        return None, "[provides.mobile] must be a table"

    kind = config.get("kind")
    label = config.get("label", manifest.name)
    if not isinstance(label, str) or not label.strip():
        return None, "mobile label must be nonempty"

    if kind == "native":
        entry = config.get("entry")
        if entry not in _NATIVE_OWNERS:
            return None, f"native entry {entry!r} is not registered in the Android host"
        if manifest.id != _NATIVE_OWNERS[entry]:
            return None, f"native entry {entry!r} belongs to app {_NATIVE_OWNERS[entry]!r}"
        online_only = config.get("online_only", False)
        if not isinstance(online_only, bool):
            return None, "mobile online_only must be a boolean"
        return {"kind": "native", "entry": entry, "label": label, "online_only": online_only,
                "min_shape_protocol": _KIND_PROTOCOL["native"]}, None

    if kind != "list":
        return None, "mobile kind must be 'list' or 'native'"

    path = config.get("path")
    if not isinstance(path, str) or not _PATH.fullmatch(path) or "//" in path:
        return None, "mobile list path must be a same-app /api/... path"
    prefix = manifest.provides.get("web", {}).get("prefix", "")
    if not isinstance(prefix, str) or not re.fullmatch(r"/[a-zA-Z0-9_-]+", prefix):
        return None, "mobile list requires a simple [provides.web] prefix"
    if instance is None or not any(
        meta.get("method", "").upper() == "GET" and meta.get("path") == path
        and not meta.get("operator", False)
        for meta, _method in instance.get_web_methods()
    ):
        return None, f"mobile list GET {path} is not registered as a user route"

    title = config.get("title_field")
    subtitle = config.get("subtitle_field", "")
    details = config.get("detail_fields", [])
    if not isinstance(title, str) or not _FIELD.fullmatch(title):
        return None, "mobile title_field must name a simple field"
    if not isinstance(subtitle, str) or (subtitle and not _FIELD.fullmatch(subtitle)):
        return None, "mobile subtitle_field must name a simple field"
    if not isinstance(details, list) or any(
        not isinstance(field, str) or not _FIELD.fullmatch(field) for field in details
    ):
        return None, "mobile detail_fields must be simple field names"

    entry = {
        "kind": "list",
        "label": label,
        "path": prefix + path,
        "title_field": title,
        "subtitle_field": subtitle,
        "detail_fields": details,
        "min_shape_protocol": _KIND_PROTOCOL["list"],
    }
    routes = {
        meta.get("path"): meta for meta, _method in instance.get_web_methods()
        if meta.get("method", "").upper() == "POST"
    }
    if "create" in config:
        create, reason = _create_part(config["create"], prefix, routes)
        if reason:
            return None, reason
        entry["create"] = create
    if "actions" in config:
        actions, reason = _action_parts(config["actions"], prefix, routes)
        if reason:
            return None, reason
        entry["actions"] = actions
    return entry, None


def _text(value, what: str, limit: int = 80) -> tuple[str | None, str | None]:
    if not isinstance(value, str) or not value.strip() or len(value) > limit or any(ord(c) < 32 for c in value):
        return None, f"{what} must be a short line of text"
    return value.strip(), None


def _post_route(path, prefix: str, routes: dict, what: str) -> tuple[dict | None, str | None]:
    """The app's own POST route a part sends to: registered, and not operator-only."""
    if not isinstance(path, str) or not _PATH.fullmatch(path) or "//" in path:
        return None, f"{what} path must be a same-app /api/... path"
    meta = routes.get(path)
    if meta is None or meta.get("operator", False):
        return None, f"{what} POST {path} is not registered as a user route"
    return meta, None


def _create_part(config, prefix: str, routes: dict) -> tuple[dict | None, str | None]:
    """A form that adds a row. ``offline = "queue"`` lets the phone keep an entry made with
    no connection and send it later, which is only safe on a route that does a repeated
    request once (``idempotent=True``)."""
    if not isinstance(config, dict):
        return None, "[provides.mobile.create] must be a table"
    label, reason = _text(config.get("label", "Add"), "mobile create label")
    if reason:
        return None, reason
    path = config.get("path")
    meta, reason = _post_route(path, prefix, routes, "mobile create")
    if reason:
        return None, reason
    offline = config.get("offline", "no")
    if offline not in ("no", "queue"):
        return None, "mobile create offline must be 'no' or 'queue'"
    if offline == "queue" and not meta.get("idempotent", False):
        return None, f"mobile create offline = 'queue' needs POST {path} declared idempotent=True"
    raw_fields = config.get("fields")
    if not isinstance(raw_fields, list) or not raw_fields or len(raw_fields) > _MAX_FIELDS:
        return None, f"mobile create fields must list 1 to {_MAX_FIELDS} fields"
    fields, seen = [], set()
    for raw in raw_fields:
        if not isinstance(raw, dict):
            return None, "each mobile create field must be a table"
        name = raw.get("name")
        if not isinstance(name, str) or not _FIELD.fullmatch(name) or name in seen:
            return None, "each mobile create field needs its own simple name"
        seen.add(name)
        kind = raw.get("type", "text")
        if kind not in _FIELD_TYPES:
            return None, f"mobile create field {name!r} has an unknown type {kind!r}"
        field_label, reason = _text(raw.get("label", name), f"mobile create field {name!r} label")
        if reason:
            return None, reason
        required = raw.get("required", False)
        if not isinstance(required, bool):
            return None, f"mobile create field {name!r} required must be a boolean"
        field = {"name": name, "label": field_label, "type": kind, "required": required}
        if kind == "select":
            options = raw.get("options")
            if (not isinstance(options, list) or not options or len(options) > _MAX_OPTIONS
                    or any(_text(option, "option")[1] for option in options)):
                return None, f"mobile create field {name!r} needs 1 to {_MAX_OPTIONS} text options"
            field["options"] = [option.strip() for option in options]
        elif "options" in raw:
            return None, f"mobile create field {name!r} has options but is not a select"
        fields.append(field)
    return {"label": label, "path": prefix + path, "offline": offline, "fields": fields,
            "min_shape_protocol": _PART_PROTOCOL["create"]}, None


def _action_parts(config, prefix: str, routes: dict) -> tuple[list | None, str | None]:
    """Buttons on a row. Each sends named fields of that row to one of the app's own POST
    routes. An action is never queued: it acts on a row as the phone last saw it."""
    if not isinstance(config, list) or not config or len(config) > _MAX_ACTIONS:
        return None, f"mobile actions must list 1 to {_MAX_ACTIONS} actions"
    actions = []
    for raw in config:
        if not isinstance(raw, dict):
            return None, "each mobile action must be a table"
        label, reason = _text(raw.get("label"), "mobile action label", 40)
        if reason:
            return None, reason
        path = raw.get("path")
        _meta, reason = _post_route(path, prefix, routes, f"mobile action {label!r}")
        if reason:
            return None, reason
        send = raw.get("send")
        if (not isinstance(send, list) or not send or len(send) > _MAX_FIELDS
                or any(not isinstance(name, str) or not _FIELD.fullmatch(name) for name in send)
                or len(set(send)) != len(send)):
            return None, f"mobile action {label!r} send must name the row fields to send"
        action = {"label": label, "path": prefix + path, "send": send,
                  "min_shape_protocol": _PART_PROTOCOL["actions"]}
        if "confirm" in raw:
            confirm, reason = _text(raw["confirm"], f"mobile action {label!r} confirm", 200)
            if reason:
                return None, reason
            action["confirm"] = confirm
        actions.append(action)
    return actions, None
