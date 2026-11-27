"""A list may declare a form that adds a row, and actions on a row (shape protocol 2)."""

from __future__ import annotations

import copy
from types import SimpleNamespace

import pytest

from emptyos.web.mobile_catalog import SHAPE_PROTOCOL, mobile_entry


class App:
    """An app with a GET list and some POST routes."""

    def __init__(self, **posts):
        # name -> meta overrides; True means a plain user route
        self.routes = [{"method": "GET", "path": "/api/list", "operator": False}]
        for path, meta in posts.items():
            extra = {} if meta is True else meta
            self.routes.append({"method": "POST", "path": "/api/" + path, "operator": False, "idempotent": False, **extra})

    def get_web_methods(self):
        return [(route, object()) for route in self.routes]


LIST = {"kind": "list", "label": "Inbox", "path": "/api/list", "title_field": "text"}
CREATE = {
    "label": "Capture",
    "path": "/api/add",
    "offline": "queue",
    "fields": [
        {"name": "text", "label": "What is on your mind?", "type": "long-text", "required": True},
        {"name": "tag", "label": "Tag", "type": "select", "options": ["idea", "todo"]},
    ],
}
ACTION = {"label": "Done", "path": "/api/toggle", "send": ["file", "line", "text"], "confirm": "Mark this done?"}


def entry(mobile, app, prefix="/inbox"):
    manifest = SimpleNamespace(id="inbox", name="Inbox", provides={"web": {"prefix": prefix}, "mobile": mobile})
    return mobile_entry(manifest, app)


def with_create(**change):
    create = copy.deepcopy(CREATE)
    create.update(change)
    return {**LIST, "create": create}


def test_the_server_speaks_the_protocol_these_parts_belong_to():
    assert SHAPE_PROTOCOL >= 2


def test_a_form_is_published_with_its_own_route_and_fields():
    got, reason = entry(with_create(), App(add={"idempotent": True}))
    assert reason is None
    assert got["min_shape_protocol"] == 1, "an older phone can still show the list read-only"
    create = got["create"]
    assert create["path"] == "/inbox/api/add" and create["offline"] == "queue" and create["label"] == "Capture"
    assert create["min_shape_protocol"] == 2
    assert create["fields"] == [
        {"name": "text", "label": "What is on your mind?", "type": "long-text", "required": True},
        {"name": "tag", "label": "Tag", "type": "select", "required": False, "options": ["idea", "todo"]},
    ]


def test_a_list_without_parts_is_published_as_before():
    got, reason = entry(LIST, App())
    assert reason is None and "create" not in got and "actions" not in got


def test_entries_are_kept_offline_only_for_a_route_that_does_a_repeat_once():
    """A queued entry is sent again after a lost answer; a plain route would add it twice."""
    got, reason = entry(with_create(), App(add=True))
    assert got is None and "idempotent=True" in reason
    # the same form without queueing is fine on a plain route: it is sent while connected, once
    got, reason = entry(with_create(offline="no"), App(add=True))
    assert reason is None and got["create"]["offline"] == "no"


@pytest.mark.parametrize("path, why", [
    ("/api/missing", "not registered"),
    ("/api/list", "not registered"),          # a GET route is not a POST route
    ("../other/api/add", "same-app"),
    ("/api/add//x", "same-app"),
    ("https://elsewhere.example/api/add", "same-app"),
    (None, "same-app"),
])
def test_a_form_can_only_send_to_the_apps_own_post_route(path, why):
    got, reason = entry(with_create(path=path), App(add={"idempotent": True}))
    assert got is None and why in reason


def test_an_operator_route_is_never_offered_to_the_phone():
    got, reason = entry(with_create(), App(add={"idempotent": True, "operator": True}))
    assert got is None and "not registered as a user route" in reason
    got, reason = entry({**LIST, "actions": [ACTION]}, App(toggle={"operator": True}))
    assert got is None and "not registered as a user route" in reason


@pytest.mark.parametrize("fields, why", [
    ([], "1 to"),
    ("text", "1 to"),
    ([{"name": "a"}] * 13, "1 to"),
    (["text"], "must be a table"),
    ([{"name": "text"}, {"name": "text"}], "own simple name"),
    ([{"name": "bad name"}], "own simple name"),
    ([{"name": "__proto__.x"}], "own simple name"),
    ([{"name": "text", "type": "password"}], "unknown type"),
    ([{"name": "text", "type": "html"}], "unknown type"),
    ([{"name": "text", "required": "yes"}], "boolean"),
    ([{"name": "text", "label": ""}], "short line of text"),
    ([{"name": "text", "label": "x" * 81}], "short line of text"),
    ([{"name": "text", "label": "two\nlines"}], "short line of text"),
    ([{"name": "tag", "type": "select"}], "text options"),
    ([{"name": "tag", "type": "select", "options": []}], "text options"),
    ([{"name": "tag", "type": "select", "options": ["ok", 5]}], "text options"),
    ([{"name": "tag", "type": "text", "options": ["a"]}], "not a select"),
])
def test_a_field_the_phone_could_not_draw_or_trust_is_refused(fields, why):
    got, reason = entry(with_create(fields=fields), App(add={"idempotent": True}))
    assert got is None and why in reason, reason


@pytest.mark.parametrize("change, why", [
    ({"offline": "always"}, "'no' or 'queue'"),
    ({"offline": True}, "'no' or 'queue'"),
    ({"label": ""}, "short line of text"),
])
def test_other_form_settings_are_checked(change, why):
    got, reason = entry(with_create(**change), App(add={"idempotent": True}))
    assert got is None and why in reason


def test_a_form_that_is_not_a_table_is_refused():
    got, reason = entry({**LIST, "create": "yes"}, App(add=True))
    assert got is None and "must be a table" in reason


def test_a_form_field_defaults_to_optional_text_labelled_by_its_name():
    got, reason = entry(with_create(fields=[{"name": "text"}]), App(add={"idempotent": True}))
    assert reason is None
    assert got["create"]["fields"] == [{"name": "text", "label": "text", "type": "text", "required": False}]


def test_an_action_is_published_with_the_row_fields_it_sends():
    got, reason = entry({**LIST, "actions": [ACTION]}, App(toggle=True))
    assert reason is None
    assert got["actions"] == [{
        "label": "Done", "path": "/inbox/api/toggle", "send": ["file", "line", "text"],
        "confirm": "Mark this done?", "min_shape_protocol": 2,
    }]
    plain = {k: v for k, v in ACTION.items() if k != "confirm"}
    got, _ = entry({**LIST, "actions": [plain]}, App(toggle=True))
    assert "confirm" not in got["actions"][0]


@pytest.mark.parametrize("actions, why", [
    ([], "1 to"),
    ({"label": "Done"}, "1 to"),
    ([ACTION] * 5, "1 to"),
    (["Done"], "must be a table"),
    ([{**ACTION, "label": ""}], "short line of text"),
    ([{**ACTION, "label": "x" * 41}], "short line of text"),
    ([{**ACTION, "path": "/api/missing"}], "not registered"),
    ([{**ACTION, "send": []}], "row fields"),
    ([{**ACTION, "send": ["file", "file"]}], "row fields"),
    ([{**ACTION, "send": ["bad name"]}], "row fields"),
    ([{**ACTION, "send": "file"}], "row fields"),
    ([{**ACTION, "confirm": ""}], "short line of text"),
    ([{**ACTION, "confirm": "x" * 201}], "short line of text"),
])
def test_an_action_the_phone_could_not_trust_is_refused(actions, why):
    got, reason = entry({**LIST, "actions": actions}, App(toggle=True))
    assert got is None and why in reason, reason


def test_one_bad_part_withholds_the_whole_entry_rather_than_half_of_it():
    """A list shown without the form its app declared would look finished and not be."""
    got, reason = entry({**LIST, "create": copy.deepcopy(CREATE), "actions": [{**ACTION, "path": "/api/missing"}]},
                        App(add={"idempotent": True}, toggle=True))
    assert got is None and "mobile action" in reason
