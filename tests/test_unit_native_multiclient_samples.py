"""Design-contract samples only: no real vault, HTTP, UI, or production sync."""
from copy import deepcopy
import uuid

import pytest

from native_multiclient_sample import Authority, DuplicateIdentity, LocalClient, ProtocolError, SimulatedCrash, task_rows


TASK = "d86fbaf6-23fb-49f4-a83e-16dd1f301459"
CAPTURE = "04bd4939-63d6-45fa-a748-25a878991862"


@pytest.fixture
def authority(tmp_path):
    server = Authority(tmp_path / "authority.sqlite")
    yield server
    server.close()


def client(tmp_path, authority, device, snapshot=None):
    authority.enroll(device)
    return LocalClient(tmp_path / f"{device}.json", device, snapshot or authority.snapshot())


def seeded(tmp_path, authority):
    pc = client(tmp_path, authority, "windows")
    pc.queue("task", TASK, "create", {"text": "Review the draft", "done": False})
    pc.flush(authority)
    return pc


def outcome(local, op):
    return local.state["outcomes"][op["operation_id"]]


def test_offline_capture_survives_client_restart(tmp_path, authority):
    phone = client(tmp_path, authority, "pixel")
    op = phone.queue("capture", CAPTURE, "create", {"text": "随手记：会议后补充 📝\r\n第二行"})
    assert authority.snapshot()["objects"] == {}
    reopened = client(tmp_path, authority, "pixel")
    assert reopened.state["pending"] == [op]
    reopened.flush(authority)
    assert authority.get(CAPTURE)["fields"]["text"] == "随手记：会议后补充 📝\r\n第二行"
    assert reopened.state["pending"] == []


def test_offline_create_edit_complete_chain_uses_receipt_versions(tmp_path, authority):
    phone = client(tmp_path, authority, "pixel")
    first = phone.queue("task", TASK, "create", {"text": "Draft", "done": False})
    second = phone.queue("task", TASK, "update", {"text": "Final draft"})
    third = phone.queue("task", TASK, "update", {"done": True})
    assert second["base_operation_id"] == first["operation_id"]
    assert third["base_operation_id"] == second["operation_id"]
    reopened = client(tmp_path, authority, "pixel")
    assert reopened.view(TASK)["fields"] == {"text": "Final draft", "done": True}
    reopened.flush(authority)
    obj = authority.get(TASK)
    assert obj["fields"] == {"text": "Final draft", "done": True}
    assert obj["revision"] == 3
    assert len(authority.snapshot()["objects"]) == 1


def test_lost_reply_and_authority_restart_do_not_duplicate(tmp_path, authority):
    phone = client(tmp_path, authority, "pixel")
    op = phone.queue("capture", CAPTURE, "create", {"text": "One copy"})
    with pytest.raises(SimulatedCrash, match="reply_lost"):
        phone.flush(authority, crash="after_commit")
    before = authority.snapshot()
    assert before["cursor"] == 1
    restarted = Authority(tmp_path / "authority.sqlite")
    try:
        reopened = client(tmp_path, restarted, "pixel")
        assert reopened.state["pending"] == [op]
        reopened.flush(restarted)
        assert restarted.snapshot() == before
        assert outcome(reopened, op)["status"] == "applied"
    finally:
        restarted.close()


def test_precommit_crash_rolls_back_object_receipt_and_cursor(tmp_path, authority):
    phone = client(tmp_path, authority, "pixel")
    phone.queue("task", TASK, "create", {"text": "Durable", "done": False})
    with pytest.raises(SimulatedCrash, match="before_commit"):
        phone.flush(authority, crash="before_commit")
    assert authority.snapshot()["objects"] == {}
    assert authority.snapshot()["cursor"] == 0
    phone.flush(authority)
    assert authority.get(TASK)["revision"] == 1
    assert authority.snapshot()["cursor"] == 1


def test_failed_local_receipt_save_leaves_outbox_recoverable(tmp_path, authority, monkeypatch):
    phone = client(tmp_path, authority, "pixel")
    op = phone.queue("capture", CAPTURE, "create", {"text": "Keep until locally acknowledged"})

    def disk_failure():
        raise OSError("local disk failure")

    monkeypatch.setattr(phone, "_persist", disk_failure)
    with pytest.raises(OSError, match="local disk failure"):
        phone.flush(authority)
    reopened = client(tmp_path, authority, "pixel")
    assert reopened.state["pending"] == [op]
    reopened.flush(authority)
    assert authority.snapshot()["cursor"] == 1
    assert reopened.state["pending"] == []


def test_delayed_old_receipt_cannot_roll_back_a_newer_pulled_object(tmp_path, authority):
    phone = client(tmp_path, authority, "pixel")
    phone.queue("task", TASK, "create", {"text": "Original", "done": False})
    with pytest.raises(SimulatedCrash):
        phone.flush(authority, crash="after_commit")
    w7 = client(tmp_path, authority, "w7")
    w7.queue("task", TASK, "update", {"text": "A newer version"})
    w7.flush(authority)
    phone.pull(authority)
    phone.flush(authority)
    assert phone.state["objects"][TASK]["fields"]["text"] == "A newer version"
    assert phone.state["objects"][TASK]["revision"] == 2


def test_delayed_conflict_receipt_cannot_reopen_a_resolved_conflict(tmp_path, authority):
    pc = seeded(tmp_path, authority)
    phone = client(tmp_path, authority, "pixel")
    pc.queue("task", TASK, "update", {"text": "PC version"})
    phone.queue("task", TASK, "update", {"text": "Phone version"})
    pc.flush(authority)
    with pytest.raises(SimulatedCrash):
        phone.flush(authority, crash="after_commit")
    pc.pull(authority)
    cid = next(iter(pc.state["conflicts"]))
    pc.queue("task", TASK, "resolve", {"text": "Resolved together"}, conflict_id=cid)
    pc.flush(authority)
    phone.pull(authority)
    phone.flush(authority)
    assert phone.state["objects"][TASK]["fields"]["text"] == "Resolved together"
    assert phone.state["conflicts"][cid]["resolved"] is True
    assert phone.state["conflicts"][cid]["revision"] == 2


@pytest.mark.parametrize("reverse", [False, True])
def test_disjoint_task_fields_merge_only_on_authority(tmp_path, authority, reverse):
    seeded(tmp_path, authority)
    pixel, w7 = client(tmp_path, authority, "pixel"), client(tmp_path, authority, "w7")
    pixel.queue("task", TASK, "update", {"text": "Reviewed on phone"})
    w7.queue("task", TASK, "update", {"done": True})
    for local in ([w7, pixel] if reverse else [pixel, w7]):
        local.flush(authority)
    assert authority.get(TASK)["fields"] == {"text": "Reviewed on phone", "done": True}
    assert authority.snapshot()["conflicts"] == {}
    for local in (pixel, w7):
        local.pull(authority, limit=1)
        assert local.state["objects"][TASK] == authority.get(TASK)


def test_same_text_field_conflict_keeps_both_and_durable_local_candidate(tmp_path, authority):
    seeded(tmp_path, authority)
    pixel, w7 = client(tmp_path, authority, "pixel"), client(tmp_path, authority, "w7")
    pixel.queue("task", TASK, "update", {"text": "Pixel wording"})
    other = w7.queue("task", TASK, "update", {"text": "W7 wording"})
    pixel.flush(authority)
    w7.flush(authority)
    assert authority.get(TASK)["fields"]["text"] == "Pixel wording"
    result = outcome(w7, other)
    assert result["status"] == "conflict"
    assert result["conflict"]["base"]["fields"]["text"] == "Review the draft"
    assert result["conflict"]["request"]["patch"]["text"] == "W7 wording"
    reopened = client(tmp_path, authority, "w7")
    assert reopened.state["drafts"][other["operation_id"]]["patch"]["text"] == "W7 wording"
    assert len(authority.snapshot()["conflicts"]) == 1


def test_same_value_does_not_create_an_extra_revision(tmp_path, authority):
    seeded(tmp_path, authority)
    pixel, w7 = client(tmp_path, authority, "pixel"), client(tmp_path, authority, "w7")
    pixel.queue("task", TASK, "update", {"done": True})
    duplicate = w7.queue("task", TASK, "update", {"done": True})
    pixel.flush(authority)
    w7.flush(authority)
    assert outcome(w7, duplicate)["status"] == "unchanged"
    assert authority.get(TASK)["revision"] == 2
    assert authority.snapshot()["cursor"] == 2


@pytest.mark.parametrize("delete_first", [False, True])
def test_delete_and_edit_concurrency_preserves_intents(tmp_path, authority, delete_first):
    seeded(tmp_path, authority)
    editor, deleter = client(tmp_path, authority, "pixel"), client(tmp_path, authority, "w7")
    edit = editor.queue("task", TASK, "update", {"text": "Do not lose this edit"})
    deletion = deleter.queue("task", TASK, "delete")
    first, second = (deleter, editor) if delete_first else (editor, deleter)
    first.flush(authority)
    second.flush(authority)
    result = outcome(editor, edit) if delete_first else outcome(deleter, deletion)
    assert result["status"] == "conflict"
    assert authority.get(TASK)["deleted"] is delete_first
    if delete_first:
        assert result["conflict"]["request"]["patch"]["text"] == "Do not lose this edit"
    else:
        assert result["conflict"]["request"]["action"] == "delete"
        assert authority.get(TASK)["fields"]["text"] == "Do not lose this edit"


def test_restore_is_explicit_and_old_generation_cannot_edit_it(tmp_path, authority):
    pc = seeded(tmp_path, authority)
    old = client(tmp_path, authority, "w7")
    edit = old.queue("task", TASK, "update", {"text": "Old lifecycle"})
    pc.queue("task", TASK, "delete")
    pc.flush(authority)
    assert authority.get(TASK)["deleted"] is True
    pc.queue("task", TASK, "restore")
    pc.flush(authority)
    assert authority.get(TASK)["generation"] == 2
    old.flush(authority)
    assert outcome(old, edit)["conflict"]["reason"] == "lifecycle_changed"
    assert authority.get(TASK)["fields"]["text"] == "Review the draft"


def test_create_cannot_implicitly_restore_a_tombstone(tmp_path, authority):
    pc = seeded(tmp_path, authority)
    pc.queue("task", TASK, "delete")
    pc.flush(authority)
    stale = client(tmp_path, authority, "w7")
    creation = stale.queue("task", TASK, "create", {"text": "Recreated", "done": False})
    creation["base_revision"] = 0
    answer = authority.apply(creation)
    assert answer["status"] == "conflict"
    assert authority.get(TASK)["deleted"] is True


def test_out_of_order_delivery_cannot_skip_a_device_operation(tmp_path, authority):
    phone = client(tmp_path, authority, "pixel")
    phone.queue("task", TASK, "create", {"text": "First", "done": False})
    second = phone.queue("task", TASK, "update", {"done": True})
    with pytest.raises(ProtocolError, match="sequence_gap"):
        authority.apply(second)
    assert authority.snapshot()["cursor"] == 0
    phone.flush(authority)
    assert authority.get(TASK)["fields"]["done"] is True


def test_reused_operation_with_different_body_is_refused(tmp_path, authority):
    phone = client(tmp_path, authority, "pixel")
    original = phone.queue("capture", CAPTURE, "create", {"text": "Original"})
    phone.flush(authority)
    changed = deepcopy(original)
    changed["patch"]["text"] = "Reused key"
    with pytest.raises(ProtocolError, match="operation_reused"):
        authority.apply(changed)
    assert authority.get(CAPTURE)["fields"]["text"] == "Original"
    assert authority.snapshot()["cursor"] == 1


@pytest.mark.parametrize("field,value", [("workspace_id", "another"), ("authority_epoch", "restored-epoch"),
                                         ("protocol_version", 2), ("schema_version", 2), ("domain", "unknown")])
def test_mismatched_scope_or_version_does_not_consume_or_drop_request(tmp_path, authority, field, value):
    phone = client(tmp_path, authority, "pixel")
    original = phone.queue("capture", CAPTURE, "create", {"text": "Keep locally"})
    altered = {**deepcopy(original), field: value}
    with pytest.raises(ProtocolError):
        authority.apply(altered)
    assert authority.snapshot()["objects"] == {}
    assert client(tmp_path, authority, "pixel").state["pending"] == [original]
    phone.flush(authority)
    assert authority.get(CAPTURE)["revision"] == 1


def test_dependent_edit_cannot_bypass_a_conflicted_predecessor(tmp_path, authority):
    pc = seeded(tmp_path, authority)
    phone = client(tmp_path, authority, "pixel")
    first = phone.queue("task", TASK, "update", {"text": "Phone proposal"})
    dependent = phone.queue("task", TASK, "update", {"done": True})
    pc.queue("task", TASK, "update", {"text": "PC changed first"})
    pc.flush(authority)
    phone.flush(authority)
    assert outcome(phone, first)["status"] == "conflict"
    assert outcome(phone, dependent)["reason"] == "dependency_not_applied"
    assert authority.get(TASK)["fields"]["done"] is False
    assert set(phone.state["drafts"]) == {first["operation_id"], dependent["operation_id"]}


@pytest.mark.parametrize("action,patch", [("update", {"text": "Phone wording"}), ("delete", {})])
def test_dependent_operation_cannot_treat_unseen_merged_peer_text_as_its_base(tmp_path, authority, action, patch):
    pc = seeded(tmp_path, authority)
    phone = client(tmp_path, authority, "pixel")
    first = phone.queue("task", TASK, "update", {"done": True})
    dependent = phone.queue("task", TASK, action, patch)
    pc.queue("task", TASK, "update", {"text": "Unseen PC wording"})
    pc.flush(authority)
    phone.flush(authority)
    assert outcome(phone, first)["status"] == "applied"
    assert outcome(phone, dependent)["status"] == "conflict"
    assert authority.get(TASK)["fields"] == {"text": "Unseen PC wording", "done": True}
    assert authority.get(TASK)["deleted"] is False
    logical_base = outcome(phone, dependent)["conflict"]["base"]
    assert logical_base["fields"] == {"text": "Review the draft", "done": True}


def test_pruned_receipt_watermark_prevents_old_operation_reexecution(tmp_path, authority):
    phone = client(tmp_path, authority, "pixel")
    op = phone.queue("capture", CAPTURE, "create", {"text": "Already committed"})
    phone.flush(authority)
    before = authority.snapshot()
    # Model maintenance removes detailed answers while retaining the processed watermark.
    with authority.db:
        authority.db.execute("DELETE FROM receipts WHERE device=?", ("pixel",))
    with pytest.raises(ProtocolError, match="receipt_expired"):
        authority.apply(op)
    assert authority.snapshot() == before


def test_pull_preserves_local_pending_candidate_and_uses_snapshot_cutoff(tmp_path, authority):
    pc = seeded(tmp_path, authority)
    phone = client(tmp_path, authority, "pixel")
    pending = phone.queue("task", TASK, "update", {"text": "Not uploaded"})
    pc.queue("task", TASK, "update", {"text": "New authoritative text"})
    pc.flush(authority)
    phone.pull(authority, limit=1)
    assert phone.state["objects"][TASK]["fields"]["text"] == "New authoritative text"
    assert phone.state["pending"] == [pending]
    assert client(tmp_path, authority, "pixel").state["pending"] == [pending]
    assert phone.state["cursor"] == authority.snapshot()["cursor"]


def conflicted(tmp_path, authority):
    pc = seeded(tmp_path, authority)
    phone = client(tmp_path, authority, "pixel")
    pc.queue("task", TASK, "update", {"text": "PC text"})
    op = phone.queue("task", TASK, "update", {"text": "Phone text"})
    pc.flush(authority)
    phone.flush(authority)
    return pc, phone, outcome(phone, op)["conflict"]["conflict_id"]


def test_explicit_resolution_is_persisted_and_visible_to_other_device(tmp_path, authority):
    pc, phone, cid = conflicted(tmp_path, authority)
    resolved = phone.queue("task", TASK, "resolve", {"text": "Both agreed"}, conflict_id=cid)
    phone.flush(authority)
    assert outcome(phone, resolved)["status"] == "applied"
    pc.pull(authority, limit=1)
    assert pc.state["objects"][TASK]["fields"]["text"] == "Both agreed"
    assert pc.state["conflicts"][cid]["resolved"] is True


def test_resolve_can_accept_current_tombstone_without_restoring(tmp_path, authority):
    pc = seeded(tmp_path, authority)
    phone = client(tmp_path, authority, "pixel")
    edit = phone.queue("task", TASK, "update", {"text": "Offline candidate"})
    pc.queue("task", TASK, "delete")
    pc.flush(authority)
    phone.flush(authority)
    cid = outcome(phone, edit)["conflict"]["conflict_id"]
    resolution = phone.queue("task", TASK, "resolve", {}, conflict_id=cid)
    phone.flush(authority)
    assert outcome(phone, resolution)["status"] == "unchanged"
    assert authority.get(TASK)["deleted"] is True
    assert authority.get(TASK)["revision"] == 2
    pc.pull(authority)
    assert pc.state["conflicts"][cid]["resolved"] is True


def test_resolve_with_text_on_tombstone_requires_explicit_restore(tmp_path, authority):
    pc = seeded(tmp_path, authority)
    phone = client(tmp_path, authority, "pixel")
    edit = phone.queue("task", TASK, "update", {"text": "Offline candidate"})
    pc.queue("task", TASK, "delete")
    pc.flush(authority)
    phone.flush(authority)
    cid = outcome(phone, edit)["conflict"]["conflict_id"]
    before = authority.snapshot()
    resolution = phone.queue("task", TASK, "resolve", {"text": "Keep this wording"}, conflict_id=cid)
    phone.flush(authority)
    result = outcome(phone, resolution)
    assert result["status"] == "rejected"
    assert result["reason"] == "explicit_restore_required"
    assert authority.snapshot() == before
    assert phone.state["drafts"][resolution["operation_id"]]["patch"] == {"text": "Keep this wording"}


def test_stale_resolution_keeps_existing_conflict_and_new_candidate(tmp_path, authority):
    pc, phone, cid = conflicted(tmp_path, authority)
    resolution = phone.queue("task", TASK, "resolve", {"text": "Proposed resolution"}, conflict_id=cid)
    pc.queue("task", TASK, "update", {"done": True})
    pc.flush(authority)
    phone.flush(authority)
    assert outcome(phone, resolution)["conflict"]["reason"] == "resolution_is_stale"
    assert authority.snapshot()["conflicts"][cid]["resolved"] is False
    assert authority.get(TASK)["fields"] == {"text": "PC text", "done": True}


@pytest.mark.parametrize("patch", [{"done": "true"}, {"unknown": 1}])
def test_invalid_domain_patch_is_rejected_without_partial_update(tmp_path, authority, patch):
    seeded(tmp_path, authority)
    phone = client(tmp_path, authority, "pixel")
    op = phone.queue("task", TASK, "update", patch)
    phone.flush(authority)
    assert outcome(phone, op)["status"] == "rejected"
    assert authority.get(TASK)["revision"] == 1
    assert phone.state["drafts"][op["operation_id"]]["patch"] == patch


def test_future_cursor_or_wrong_epoch_cannot_advance_progress(authority):
    with pytest.raises(ProtocolError, match="invalid_cursor"):
        authority.changes(100, authority.epoch)
    with pytest.raises(ProtocolError, match="workspace_or_epoch"):
        authority.changes(0, "another-epoch")


def marked(text, tid, style):
    suffix = f" ^{tid}" if style == "block" else f" <!-- eos-task:{tid} -->"
    return "- [ ] " + text + suffix + "\n"


@pytest.mark.parametrize("style", ["block", "comment"])
def test_task_identity_survives_insert_move_and_distinguishes_identical_text(style):
    first, second = "t-" + uuid.uuid4().hex, "t-" + uuid.uuid4().hex
    line = marked("Same wording", first, style)
    docs = {"inbox.md": "# Inbox\n" + line + marked("Same wording", second, style)}
    initial = task_rows(docs, style)["bound"]
    assert set(initial) == {first, second}
    inserted = {"inbox.md": "New introduction\n\n" + docs["inbox.md"]}
    assert task_rows(inserted, style)["bound"][first]["line"] == initial[first]["line"] + 2
    moved = {"inbox.md": marked("Same wording", second, style), "project.md": line}
    rows = task_rows(moved, style)["bound"]
    assert rows[first]["path"] == "project.md"
    assert rows[first]["text"] == "Same wording"
    assert rows[second]["path"] == "inbox.md"


@pytest.mark.parametrize("style", ["block", "comment"])
def test_copied_task_id_is_ambiguous_until_copy_has_new_identity(style):
    tid = "t-" + uuid.uuid4().hex
    original = marked("Copy me", tid, style)
    with pytest.raises(DuplicateIdentity, match=tid):
        task_rows({"a.md": original, "b.md": original}, style)
    copied = marked("Copy me", "t-" + uuid.uuid4().hex, style)
    assert len(task_rows({"a.md": original, "b.md": copied}, style)["bound"]) == 2


@pytest.mark.parametrize("style", ["block", "comment"])
def test_missing_marker_is_unbound_not_guessed_from_text(style):
    tid = "t-" + uuid.uuid4().hex
    rows = task_rows({"a.md": marked("Same text", tid, style), "b.md": "- [ ] Same text\n"}, style)
    assert len(rows["bound"]) == 1
    assert rows["unbound"] == [{"path": "b.md", "line": 1, "text": "Same text", "done": False}]


def test_fenced_task_example_does_not_claim_an_identity():
    tid = "t-" + uuid.uuid4().hex
    example = marked("Documentation example", tid, "block")
    rows = task_rows({"example.md": "```md\n" + example + "```\n"})
    assert rows == {"bound": {}, "unbound": []}
