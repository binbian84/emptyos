"""Project glossary notes and the one active Windows IME projection."""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import os
import re
import sys
import unicodedata
from datetime import date
from pathlib import Path

from emptyos.sdk import atomic_write_text, web_route

_NOTE = "ime-terms.md"
_TITLE = "# IME terms\n\n"
_HEADER = "# emptyos-ime-project\t"
_FIELDS = ("pinyin", "chinese", "english", "aliases", "source")
_MAX_ROWS = 2000
_MAX_DOCUMENT = 256 << 10
_MAX_PROJECTION = 2 << 20


def projection_for_peer(peer: str) -> Path | None:
    try:
        local = ipaddress.ip_address(peer).is_loopback
    except ValueError:
        return None
    root = os.environ.get("LOCALAPPDATA")
    return Path(root) / "EmptyOS" / "ime" / "active_project.tsv" if local and root and sys.platform == "win32" else None


def _row(raw: object) -> dict[str, str]:
    if not isinstance(raw, dict):
        raise ValueError("Invalid term")
    entry = {}
    for key in _FIELDS:
        value = raw.get(key, "")
        if (not isinstance(value, str) or len(value) > 160
                or any(unicodedata.category(ch) in {"Cc", "Cs", "Zl", "Zp"} for ch in value)):
            raise ValueError(f"Invalid {key}")
        entry[key] = value.strip()
    if not re.fullmatch(r"[a-z]+(?:[ '][a-z]+)*", entry["pinyin"]) or not re.search(r"[\u3400-\u9fff]", entry["chinese"]):
        raise ValueError("Each term needs pinyin and Chinese text")
    if entry["aliases"] and not re.fullmatch(r"[a-z]+(?:\s*,\s*[a-z]+)*", entry["aliases"]):
        raise ValueError("Aliases must be comma-separated pinyin")
    if len(entry["chinese"].encode()) > 320 or len(entry["english"].encode()) > 160:
        raise ValueError("Chinese or English term is too long for the IME")
    if any("~~~" in value for value in entry.values()):
        raise ValueError("Term fields cannot contain a code fence")
    return entry


def _format(rows) -> str:
    return "".join("\t".join(row[key] for key in _FIELDS) + "\n" for row in rows)


def _revision(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _parse(text: str) -> list[dict[str, str]]:
    return [dict(zip(_FIELDS, line.split("\t"))) for line in text.splitlines()
            if len(line.split("\t")) == len(_FIELDS) and not line.startswith("#")][:_MAX_ROWS]


def _active(path: Path | None) -> dict:
    if path is None or not path.is_file():
        return {}
    try:
        with path.open(encoding="utf-8") as stream:
            text = stream.read(_MAX_PROJECTION)
        header, _, body = text.partition("\n")
        if not header.startswith(_HEADER):
            return {}
        project_id, version, name = header[len(_HEADER):].split("\t", 2)
        return {"id": project_id, "version": version, "name": name,
                "words": [row["english"] for row in _parse(body) if row["english"]]}
    except (OSError, ValueError):
        return {}


def _projection(request) -> Path | None:
    return projection_for_peer(request.client.host if request.client else "")


def _directory(app, project_id: str) -> Path | None:
    if not project_id or not project_id[0].isalnum() or not all(
        char.isalnum() or char in "._-" for char in project_id
    ):
        return None
    directory = app._find_project_dir(project_id)
    roots = {app._projects_dir().resolve(), app._archive_dir().resolve()}
    if directory is None or directory.resolve().parent not in roots:
        return None
    return directory.resolve()


def _document(directory: Path, name: str) -> Path | None:
    target = (directory / "docs" / name).resolve()
    return target if target.is_relative_to(directory) else None


async def _store_terms(app, note, terms, projection, project_id, name):
    body = _format(terms)
    version = _revision(body)
    content = _TITLE + "~~~tsv\n" + body + "~~~\n"
    name = re.sub(r"[\t\r\n]", " ", name)
    published = f"{_HEADER}{project_id}\t{version}\t{name}\n{body}"
    if len(published.encode()) > _MAX_PROJECTION:
        return {"error": "The term list exceeds the IME file limit."}
    revision = _revision(content)
    await app.write(str(note), content, atomic=True)
    if projection is not None:
        try:
            await asyncio.to_thread(atomic_write_text, projection, published)
        except OSError:
            return {"error": "Terms saved. Could not publish to the IME.", "revision": revision}
    return {"ok": True, "version": version, "revision": revision, "active": projection is not None}


@web_route("GET", "/api/projects/{id}/ime-terms")
async def api_ime_terms(self, request):
    project_id = request.path_params["id"]
    directory = _directory(self, project_id)
    if directory is None:
        return {"error": "Project folder not found"}
    note = _document(directory, _NOTE)
    if note is None:
        return {"error": "Project terms path is outside the project"}
    text = await self.read(str(note)) if note.is_file() else ""
    return {"terms": _parse(text), "revision": _revision(text), "active": _active(_projection(request)).get("id") == project_id}


@web_route("POST", "/api/projects/{id}/ime-terms", operator=True)
async def api_save_ime_terms(self, request):
    project_id = request.path_params["id"]
    directory = _directory(self, project_id)
    project_file = self._find_project_file(project_id) if directory else None
    if directory is None or project_file is None:
        return {"error": "Project folder not found"}
    payload = await self.read_json(request)
    if not isinstance(payload, dict):
        return {"error": "Invalid term list"}
    rows = payload.get("terms")
    publish = payload.get("publish") is True
    projection = _projection(request) if publish else None
    if publish and projection is None:
        return {"error": "Publishing needs the local Windows desktop"}
    if not isinstance(rows, list) or len(rows) > _MAX_ROWS:
        return {"error": "Invalid term list"}
    try:
        terms = [_row(raw) for raw in rows]
    except ValueError as exc:
        return {"error": str(exc)}
    note = _document(directory, _NOTE)
    if note is None:
        return {"error": "Project terms path is outside the project"}
    async with self.write_lock("ime-project-projection"), self.note_lock(self.vault_rel(note)):
        current = await self.read(str(note)) if note.is_file() else ""
        if payload.get("revision") != _revision(current):
            return {"error": "词表已在别处更新。请重新加载后重试。", "conflict": True}
        project = self._read_project(project_file) or {}
        return await _store_terms(self, note, terms, projection, project_id, project.get("name") or project_id)


@web_route("GET", "/api/ime/active", operator=True)
async def api_ime_active(self, request):
    return _active(_projection(request))


@web_route("POST", "/api/ime/deactivate", operator=True)
async def api_ime_deactivate(self, request):
    projection = _projection(request)
    if projection is None:
        return {"error": "The IME can only be disconnected from the local desktop"}
    try:
        async with self.write_lock("ime-project-projection"):
            await asyncio.to_thread(atomic_write_text, projection, "")
    except OSError:
        return {"error": "Could not clear the active project"}
    return {"ok": True}


@web_route("POST", "/api/ime/project-action", operator=True, idempotent=True)
async def api_ime_project_action(self, request):
    body = await self.read_json(request)
    if not isinstance(body, dict):
        return {"error": "Invalid project action"}
    action = body.get("action")
    text = ""
    if action != "terms":
        raw = body.get("text")
        if not isinstance(raw, str) or not raw.strip() or len(raw) > 1000:
            return {"error": "Enter one short text"}
        text = " ".join(raw.split())
    projection = _projection(request)
    async with self.write_lock("ime-project-projection"):
        active = _active(projection)
        if not active or body.get("project") != active.get("id") or body.get("version") != active.get("version"):
            return {"error": "The selected project has changed"}
        project = active["id"]
        directory = _directory(self, project)
        if directory is None or self._find_project_file(project) is None:
            return {"error": "Project folder not found"}
        if action == "find":
            return {"matches": await _find(self, project, directory, text)}
        if action == "task":
            return await self.add_task_to_project(project_id=project, text=text)
        if action == "decision":
            target = _document(directory, "decisions.md")
            if target is None:
                return {"error": "Decisions path is outside the project"}
            async with self.note_lock(self.vault_rel(target)):
                existing = await self.read(str(target)) if target.is_file() else "# Decisions\n"
                await self.write(str(target), existing.rstrip() + f"\n\n- {date.today().isoformat()} — {text}\n", atomic=True)
            return {"ok": True}
        if action == "terms":
            return await _append_term(self, directory, projection, active, body.get("term"))
        return {"error": "Unknown project action"}


async def _append_term(app, directory, projection, active, raw):
    try:
        term = _row(raw)
    except ValueError as exc:
        return {"error": str(exc)}
    note = _document(directory, _NOTE)
    if note is None:
        return {"error": "Project terms path is outside the project"}
    async with app.note_lock(app.vault_rel(note)):
        terms = _parse(await app.read(str(note))) if note.is_file() else []
        if term not in terms:
            if len(terms) >= _MAX_ROWS:
                return {"error": "Project term list is full"}
            terms.append(term)
        return await _store_terms(app, note, terms, projection, active["id"], active["name"])


async def _find(app, project, directory, text):
    main = app._find_project_file(project)
    docs = directory / "docs"
    paths = [main]
    if docs.resolve().is_relative_to(directory):
        paths.extend([path for path in sorted(docs.glob("*.md")) if path.name != _NOTE][:63])
    matches = []
    tokens = list(dict.fromkeys(re.findall(r"\w[\w.-]*\w|[\u3400-\u9fff]", text.casefold())))
    if not tokens:
        return []
    for path in paths:
        if path is None:
            continue
        path = path.resolve()
        if not path.is_relative_to(directory) or not path.is_file() or path.stat().st_size > _MAX_DOCUMENT:
            continue
        content = await app.read(str(path))
        best = None
        for line in content.splitlines():
            lowered = line.casefold()
            present = [token for token in tokens if token in lowered]
            score = sum(len(token) for token in present)
            if present and (best is None or score > best[0]):
                index = lowered.index(max(present, key=len))
                start = max(0, index - 35)
                best = (score, {"name": path.stem, "doc": path.relative_to(directory).as_posix(),
                                "snippet": line[start:start + 240]})
        if best:
            matches.append(best)
    return [match for _, match in sorted(matches, key=lambda ranked: ranked[0], reverse=True)[:8]]
