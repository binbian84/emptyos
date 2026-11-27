"""Executable design sample, NOT a daemon, sync SDK, or production migration.

Only explicit paths supplied by tests are opened. SQLite models the authority's
commit boundary; it does not model atomic projection into real vault files.
See docs/NATIVE-MULTICLIENT-PLAN.md sections 7 and 15.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import uuid
from copy import deepcopy
from pathlib import Path

from emptyos.runtime.atomic_io import atomic_write_text

# Deliberate fixture bounds, not production capacities; plan section 15.
SAMPLE_TEXT_LIMIT = 10_000
SAMPLE_PAGE_LIMIT = 100


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


class ProtocolError(Exception):
    pass


class SimulatedCrash(Exception):
    pass


class Authority:
    """One temporary workspace; no authentication or production file writer."""

    def __init__(self, path: Path, workspace="sample-workspace", epoch="sample-epoch"):
        self.db = sqlite3.connect(path)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS meta (name TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE IF NOT EXISTS devices (device TEXT PRIMARY KEY, last_seq INTEGER);
            CREATE TABLE IF NOT EXISTS objects (id TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE IF NOT EXISTS versions (id TEXT, revision INTEGER, value TEXT,
                PRIMARY KEY(id, revision));
            CREATE TABLE IF NOT EXISTS receipts (device TEXT, seq INTEGER, op TEXT,
                digest TEXT, answer TEXT, local_result TEXT,
                PRIMARY KEY(device, seq), UNIQUE(device, op));
            CREATE TABLE IF NOT EXISTS changes (cursor INTEGER PRIMARY KEY AUTOINCREMENT, value TEXT);
            CREATE TABLE IF NOT EXISTS conflicts (id TEXT PRIMARY KEY, value TEXT);
        """)
        with self.db:
            for name, value in (("workspace", workspace), ("epoch", epoch)):
                self.db.execute("INSERT OR IGNORE INTO meta VALUES (?, ?)", (name, value))
        stored = dict(self.db.execute("SELECT name, value FROM meta"))
        if stored != {"workspace": workspace, "epoch": epoch}:
            self.db.close()
            raise ProtocolError("workspace_or_epoch_mismatch")
        self.workspace, self.epoch = workspace, epoch

    def close(self):
        self.db.close()

    def enroll(self, device):
        # Tests explicitly enroll synthetic devices; this is not an auth mechanism.
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO devices VALUES (?, 0)", (device,))

    def get(self, oid):
        row = self.db.execute("SELECT value FROM objects WHERE id=?", (oid,)).fetchone()
        return json.loads(row[0]) if row else None

    def _event(self, kind, value):
        self.db.execute("INSERT INTO changes(value) VALUES (?)", (encoded({"kind": kind, "value": value}),))

    def _save(self, obj):
        value = encoded(obj)
        self.db.execute("INSERT OR REPLACE INTO objects VALUES (?, ?)", (obj["object_id"], value))
        self.db.execute("INSERT INTO versions VALUES (?, ?, ?)", (obj["object_id"], obj["revision"], value))
        self._event("object", obj)

    def _base(self, op):
        rev = op.get("base_revision")
        if "base_operation_id" in op:
            row = self.db.execute("SELECT answer, local_result FROM receipts WHERE device=? AND op=?",
                                  (op["device_id"], op["base_operation_id"])).fetchone()
            answer = json.loads(row[0]) if row else {}
            if answer.get("status") not in {"applied", "unchanged"}:
                raise ProtocolError("dependency_not_applied")
            if answer["object"]["object_id"] != op["object_id"]:
                raise ProtocolError("dependency_wrong_object")
            # A merged receipt may contain peer fields the queued edit never saw.
            return json.loads(row[1])
        row = self.db.execute("SELECT value FROM versions WHERE id=? AND revision=?",
                              (op["object_id"], rev)).fetchone()
        if not row:
            raise ProtocolError("base_unavailable")
        return json.loads(row[0])

    def _local_result(self, op, answer):
        if answer["status"] not in {"applied", "unchanged"}:
            return None
        if op["action"] == "create":
            return deepcopy(answer["object"])
        local = self._base(op)
        if op["action"] in {"update", "resolve"}:
            local["fields"].update(op["patch"])
        elif op["action"] in {"delete", "restore"}:
            deleted = op["action"] == "delete"
            local["generation"] += int(deleted != local["deleted"])
            local["deleted"] = deleted
        # The version binds the predecessor's commit; fields remain the local branch.
        local["revision"] = answer["object"]["revision"]
        return local

    @staticmethod
    def _valid(domain, fields):
        allowed = {"text"} if domain == "capture" else {"text", "done"}
        return (set(fields) == allowed and isinstance(fields["text"], str)
                and len(fields["text"]) <= SAMPLE_TEXT_LIMIT
                and (domain == "capture" or type(fields["done"]) is bool))

    def _conflict(self, op, current, base, reason):
        cid = str(uuid.uuid5(uuid.NAMESPACE_URL, op["device_id"] + ":" + op["operation_id"]))
        record = {"conflict_id": cid, "object_id": op["object_id"], "reason": reason,
                  "request": op, "base": base, "current": current, "resolved": False, "revision": 1}
        self.db.execute("INSERT INTO conflicts VALUES (?, ?)", (cid, encoded(record)))
        self._event("conflict", record)
        return {"status": "conflict", "object": current, "conflict": record}

    def _decide(self, op):
        current = self.get(op["object_id"])
        action, patch = op["action"], op["patch"]
        if current and current["domain"] != op["domain"]:
            raise ProtocolError("domain_mismatch")
        if action == "create":
            if op.get("base_revision") != 0:
                raise ProtocolError("create_requires_zero_base")
            if not self._valid(op["domain"], patch):
                raise ProtocolError("invalid_fields")
            if current:
                return self._conflict(op, current, None, "identity_collision")
            obj = {"object_id": op["object_id"], "domain": op["domain"], "fields": patch,
                   "revision": 1, "generation": 0, "deleted": False}
            self._save(obj)
            return {"status": "applied", "object": obj}
        if not current:
            raise ProtocolError("object_missing")
        base = self._base(op)
        if action == "resolve":
            if "base_operation_id" in op:
                raise ProtocolError("resolution_requires_confirmed_revision")
            row = self.db.execute("SELECT value FROM conflicts WHERE id=?", (op.get("conflict_id"),)).fetchone()
            conflict = json.loads(row[0]) if row else None
            if not conflict or conflict["resolved"] or conflict["object_id"] != op["object_id"]:
                raise ProtocolError("conflict_not_open")
            if current["revision"] != base["revision"]:
                return self._conflict(op, current, base, "resolution_is_stale")
            if current["deleted"] and patch:
                raise ProtocolError("explicit_restore_required")
        elif action == "delete" and current["deleted"]:
            return {"status": "unchanged", "object": current}
        elif current["generation"] != base["generation"]:
            return self._conflict(op, current, base, "lifecycle_changed")

        proposed = deepcopy(current)
        if action in {"update", "resolve"}:
            if current["deleted"] and action != "resolve":
                return self._conflict(op, current, base, "deleted_vs_edit")
            if not set(patch) <= set(current["fields"]):
                raise ProtocolError("unknown_field")
            if action == "update" and any(current["fields"][key] != base["fields"][key]
                                          and current["fields"][key] != value for key, value in patch.items()):
                return self._conflict(op, current, base, "same_field_changed")
            proposed["fields"].update(patch)
            if not self._valid(op["domain"], proposed["fields"]):
                raise ProtocolError("invalid_fields")
        elif action == "delete":
            if patch:
                raise ProtocolError("delete_has_patch")
            if current["revision"] != base["revision"] or current["fields"] != base["fields"]:
                return self._conflict(op, current, base, "delete_vs_edit")
            proposed["deleted"] = True
            proposed["generation"] += 1
        elif action == "restore":
            if patch or not current["deleted"] or current["revision"] != base["revision"]:
                raise ProtocolError("restore_requires_current_tombstone")
            proposed["deleted"] = False
            proposed["generation"] += 1

        status = "unchanged"
        if proposed != current:
            proposed["revision"] += 1
            self._save(proposed)
            status = "applied"
        if action == "resolve":
            conflict["resolved"] = True
            conflict["revision"] += 1
            self.db.execute("UPDATE conflicts SET value=? WHERE id=?", (encoded(conflict), conflict["conflict_id"]))
            self._event("conflict", conflict)
        return {"status": status, "object": proposed}

    def apply(self, operation, crash=None):
        op = deepcopy(operation)
        if op.get("workspace_id") != self.workspace or op.get("authority_epoch") != self.epoch:
            raise ProtocolError("workspace_or_epoch_mismatch")
        if any(type(op.get(key)) is not int or op[key] != 1 for key in ("protocol_version", "schema_version")):
            raise ProtocolError("unsupported_version")
        if op.get("domain") not in {"capture", "task"}:
            raise ProtocolError("unsupported_domain")
        if op.get("action") not in {"create", "update", "delete", "restore", "resolve"}:
            raise ProtocolError("unsupported_action")
        if ("base_revision" in op) == ("base_operation_id" in op):
            raise ProtocolError("ambiguous_base")
        if not isinstance(op.get("patch"), dict) or type(op.get("device_seq")) is not int or op["device_seq"] < 1:
            raise ProtocolError("invalid_envelope")
        digest = hashlib.sha256(encoded(op).encode("utf-8")).hexdigest()
        self.db.execute("BEGIN IMMEDIATE")
        try:
            row = self.db.execute("SELECT last_seq FROM devices WHERE device=?", (op["device_id"],)).fetchone()
            if not row:
                raise ProtocolError("unknown_device")
            seq, last = op["device_seq"], row[0]
            if seq <= last:
                known = self.db.execute("SELECT op, digest, answer FROM receipts WHERE device=? AND seq=?",
                                        (op["device_id"], seq)).fetchone()
                if not known:
                    raise ProtocolError("receipt_expired")
                if known[:2] != (op["operation_id"], digest):
                    raise ProtocolError("operation_reused")
                answer = json.loads(known[2])
            else:
                if seq != last + 1:
                    raise ProtocolError("sequence_gap")
                if self.db.execute("SELECT 1 FROM receipts WHERE device=? AND op=?",
                                   (op["device_id"], op["operation_id"])).fetchone():
                    raise ProtocolError("operation_reused")
                try:
                    answer = self._decide(op)
                except ProtocolError as refused:
                    answer = {"status": "rejected", "reason": str(refused)}
                answer.update(workspace_id=self.workspace, authority_epoch=self.epoch)
                local = self._local_result(op, answer)
                self.db.execute("INSERT INTO receipts VALUES (?, ?, ?, ?, ?, ?)",
                                (op["device_id"], seq, op["operation_id"], digest, encoded(answer),
                                 encoded(local) if local else None))
                self.db.execute("UPDATE devices SET last_seq=? WHERE device=?", (seq, op["device_id"]))
            if crash == "before_commit":
                raise SimulatedCrash("before_commit")
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        if crash == "after_commit":
            raise SimulatedCrash("reply_lost")
        return answer

    def snapshot(self):
        self.db.execute("BEGIN")
        try:
            value = {"workspace_id": self.workspace, "authority_epoch": self.epoch,
                     "cursor": self.db.execute("SELECT COALESCE(MAX(cursor), 0) FROM changes").fetchone()[0],
                     "objects": {oid: json.loads(doc) for oid, doc in self.db.execute("SELECT id, value FROM objects")},
                     "conflicts": {cid: json.loads(doc) for cid, doc in self.db.execute("SELECT id, value FROM conflicts")}}
            self.db.commit()
            return value
        except Exception:
            self.db.rollback()
            raise

    def changes(self, cursor, epoch, limit=SAMPLE_PAGE_LIMIT):
        if epoch != self.epoch:
            raise ProtocolError("workspace_or_epoch_mismatch")
        maximum = self.db.execute("SELECT COALESCE(MAX(cursor), 0) FROM changes").fetchone()[0]
        if type(cursor) is not int or not 0 <= cursor <= maximum or not 1 <= limit <= SAMPLE_PAGE_LIMIT:
            raise ProtocolError("invalid_cursor_or_limit")
        rows = self.db.execute("SELECT cursor, value FROM changes WHERE cursor>? ORDER BY cursor LIMIT ?",
                               (cursor, limit)).fetchall()
        return {"cursor": rows[-1][0] if rows else cursor, "events": [json.loads(value) for _, value in rows]}


class LocalClient:
    """JSON-backed offline sample; no HTTP, daemon discovery, or platform code."""

    def __init__(self, path: Path, device, snapshot):
        self.path = path
        if path.exists():
            self.state = json.loads(path.read_text(encoding="utf-8"))
            if self.state["device_id"] != device:
                raise ProtocolError("wrong_local_device")
        else:
            self.state = {**deepcopy(snapshot), "device_id": device, "next_seq": 1,
                          "pending": [], "outcomes": {}, "drafts": {}}
            self._persist()

    def _persist(self):
        atomic_write_text(self.path, encoded(self.state))

    def _accept(self, collection, key, value):
        held = self.state[collection].get(value[key])
        if held is None or value["revision"] >= held["revision"]:
            self.state[collection][value[key]] = value

    def view(self, oid):
        """Confirmed data with this device's queued edits overlaid; no peer merge."""
        obj = deepcopy(self.state["objects"].get(oid))
        for op in self.state["pending"]:
            if op["object_id"] != oid:
                continue
            if op["action"] == "create":
                obj = {"object_id": oid, "fields": deepcopy(op["patch"]), "deleted": False}
            elif obj is not None:
                if op["action"] in {"update", "resolve"}:
                    obj["fields"].update(op["patch"])
                elif op["action"] in {"delete", "restore"}:
                    obj["deleted"] = op["action"] == "delete"
        return obj

    def queue(self, domain, oid, action, patch=None, conflict_id=None):
        pending = [op for op in self.state["pending"] if op["object_id"] == oid]
        known = self.state["objects"].get(oid)
        base = ({"base_operation_id": pending[-1]["operation_id"]} if pending else
                {"base_revision": known["revision"] if known else 0})
        op = {"protocol_version": 1, "schema_version": 1, "workspace_id": self.state["workspace_id"],
              "authority_epoch": self.state["authority_epoch"], "device_id": self.state["device_id"],
              "device_seq": self.state["next_seq"], "operation_id": str(uuid.uuid4()),
              "domain": domain, "object_id": oid, "action": action, "patch": deepcopy(patch or {}), **base}
        if conflict_id:
            op["conflict_id"] = conflict_id
        self.state["pending"].append(op)
        self.state["next_seq"] += 1
        self._persist()
        return deepcopy(op)

    def flush(self, authority, crash=None):
        while self.state["pending"]:
            op = self.state["pending"][0]
            answer = authority.apply(op, crash=crash)
            self.state["outcomes"][op["operation_id"]] = answer
            if answer["status"] in {"conflict", "rejected"}:
                self.state["drafts"][op["operation_id"]] = deepcopy(op)
            if answer.get("object"):
                self._accept("objects", "object_id", answer["object"])
            if answer.get("conflict"):
                self._accept("conflicts", "conflict_id", answer["conflict"])
            self.state["pending"].pop(0)
            self._persist()

    def pull(self, authority, limit=SAMPLE_PAGE_LIMIT):
        if self.state["workspace_id"] != authority.workspace:
            raise ProtocolError("workspace_or_epoch_mismatch")
        while True:
            page = authority.changes(self.state["cursor"], self.state["authority_epoch"], limit)
            for event in page["events"]:
                value = event["value"]
                target, key = ("objects", "object_id") if event["kind"] == "object" else ("conflicts", "conflict_id")
                self._accept(target, key, value)
            self.state["cursor"] = page["cursor"]
            self._persist()
            if len(page["events"]) < limit:
                break


class DuplicateIdentity(Exception):
    pass


def task_rows(documents, style="block"):
    """Candidate codecs for synthetic plain task lines, NOT a Markdown migration."""
    suffix = (r" \^(t-[0-9a-f]{32})$" if style == "block" else r" <!-- eos-task:(t-[0-9a-f]{32}) -->$")
    bound, unbound = {}, []
    for path, markdown in documents.items():
        fence = None
        for number, line in enumerate(markdown.splitlines(), 1):
            stripped = line.lstrip()
            if stripped.startswith(("```", "~~~")):
                marker = stripped[:3]
                fence = None if fence == marker else marker if fence is None else fence
                continue
            if fence:
                continue
            task = re.match(r"^\s*- \[([ xX])\] (.*)$", line)
            if not task:
                continue
            body = task[2]
            found = re.search(suffix, body)
            row = {"path": path, "line": number, "text": body[:found.start()] if found else body,
                   "done": task[1].lower() == "x"}
            if not found:
                unbound.append(row)
            elif found[1] in bound:
                raise DuplicateIdentity(found[1])
            else:
                bound[found[1]] = row
    return {"bound": bound, "unbound": unbound}
