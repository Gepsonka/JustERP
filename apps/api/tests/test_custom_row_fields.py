"""A company's own fields on the rows of a document, and their defaults (issue #554).

The scratch ``t99.Gauge`` has a table ``lines`` (and a read-only
``locked_lines``) of ``t99.GaugeLine`` rows, with the columns ``label`` and
``weight``.
"""

from __future__ import annotations

import json
from typing import Any, cast
from uuid import UUID

import asyncpg
import pytest
from erp_core.db import EngineTransaction
from erp_core.metadata.compiler import (
    get_compiled_entities,
    get_compiled_entity,
    invalidate_all_cached,
)
from fastapi import FastAPI
from test_readonly_fields import PARENT, _app_for, _close_engine_pool, _fields, _request, gauge

__all__ = ["_close_engine_pool", "gauge"]

pytestmark = pytest.mark.db

ROW = "t99.GaugeLine"
ROW_FIELDS = f"/api/v1/meta/{ROW}/custom-fields"
HEADER_FIELDS = f"/api/v1/meta/{PARENT}/custom-fields"
URL = f"/api/v1/resource/{PARENT}"


def _admin_app(gauge: dict[str, Any]) -> FastAPI:
    return _app_for(gauge["tenant"]["admin"], "Tenant Admin")


async def _add(app: FastAPI, path: str = ROW_FIELDS, /, **body: Any) -> dict[str, Any]:
    body.setdefault("type", "data")
    body.setdefault("label", str(body["name"]).title())
    added = await _request(app, "POST", path, json=body)
    assert added.status_code == 201, added.text
    answer: dict[str, Any] = added.json()
    return answer


async def _create(app: FastAPI, **body: Any) -> dict[str, Any]:
    created = await _request(app, "POST", URL, json={"title": "one", **body})
    assert created.status_code == 201, created.text
    answer: dict[str, Any] = created.json()
    return answer


async def _patch(app: FastAPI, document: dict[str, Any], **body: Any) -> dict[str, Any]:
    changed = await _request(
        app, "PATCH", f"{URL}/{document['id']}", json={"version": document["version"], **body}
    )
    assert changed.status_code == 200, changed.text
    answer: dict[str, Any] = changed.json()
    return answer


async def _meta(app: FastAPI) -> dict[str, Any]:
    meta = await _request(app, "GET", f"/api/v1/meta/{PARENT}")
    assert meta.status_code == 200, meta.text
    answer: dict[str, Any] = meta.json()
    return answer


def _columns(meta: dict[str, Any], table: str = "lines") -> dict[str, dict[str, Any]]:
    field = next(item for item in meta["fields"] if item["name"] == table)
    return {column["name"]: column for column in field["options"]["fields"]}


def _listed(meta: dict[str, Any]) -> list[tuple[str, bool]]:
    """``(field, hidden)`` of the columns the form names for ``lines``."""

    def walk(nodes: list[dict[str, Any]]) -> list[tuple[str, bool]]:
        for node in nodes:
            if node.get("field", {}).get("field") == "lines":
                return [
                    (child["column"]["field"], bool(child["column"].get("hidden")))
                    for child in node.get("children", [])
                ]
            if found := walk(node.get("children", [])):
                return found
        return []

    return walk(meta["views"]["form"]["layout"])


async def _form_with_columns(admin: asyncpg.Connection) -> None:
    """A module form that says which columns its table has."""
    layout = [
        {
            "section": {"id": "sec_main"},
            "children": [
                {"field": {"id": "f_title", "field": "title"}},
                {
                    "field": {"id": "f_lines", "field": "lines"},
                    "children": [{"column": {"id": "c_lines_label", "field": "label"}}],
                },
            ],
        }
    ]
    await admin.execute(
        "INSERT INTO meta.view (key, entity_key, view_type, module, layout)"
        " VALUES ($1, $2, 'form', 't99', $3::jsonb)",
        f"{PARENT}.form",
        PARENT,
        json.dumps(layout),
    )
    invalidate_all_cached()


async def _customize(admin: asyncpg.Connection, tenant_id: UUID, payload: Any, **row: str) -> None:
    """Store a row as a configuration apply does."""
    await admin.execute(
        "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
        " VALUES ($1, $2, $3, $4::jsonb)",
        tenant_id,
        row["target"],
        row["kind"],
        json.dumps(payload),
    )


async def test_a_row_field_is_a_column_of_each_table_of_its_type(gauge: dict[str, Any]) -> None:
    app = _admin_app(gauge)
    before = await _request(app, "GET", f"/api/v1/meta/{PARENT}")
    assert list(_columns(before.json())) == ["label", "weight"]

    await _add(app, name="zone", type="select", options=["A", "B"], default="B", required=True)
    await _add(app, name="remark", help_text="Why it is here.")

    after = await _request(app, "GET", f"/api/v1/meta/{PARENT}")
    assert after.headers["etag"] != before.headers["etag"]
    for table in ("lines", "locked_lines"):
        columns = _columns(after.json(), table)
        # After the module's, in the order they were made.
        assert list(columns) == ["label", "weight", "zone", "remark"]
    zone, remark = _columns(after.json())["zone"], _columns(after.json())["remark"]
    assert (zone["type"], zone["label"], zone["required"], zone["default"]) == (
        "select",
        "Zone",
        True,
        "B",
    )
    assert zone["options"]["choices"] == ["A", "B"]
    assert remark["options"]["help"] == "Why it is here."
    # The row type itself serves them too, for imports, exports and reports.
    row = await _request(app, "GET", f"/api/v1/meta/{ROW}")
    assert [field["name"] for field in row.json()["fields"]] == [
        "label",
        "weight",
        "zone",
        "remark",
    ]


async def test_a_form_that_lists_its_columns_gets_the_new_field_at_the_end(
    gauge: dict[str, Any],
) -> None:
    admin, tenant_id = gauge["admin"], gauge["tenant"]["tenant_id"]
    app = _admin_app(gauge)
    await _form_with_columns(admin)
    try:
        await _add(app, name="zone")
        await _add(app, name="remark")
        assert _listed(await _meta(app)) == [("label", False), ("zone", False), ("remark", False)]

        # A saved choice of columns places and hides them as it does the module's.
        patch = [
            {
                "op": "move",
                "ref": "c_lines__remark",
                "target": "c_lines_label",
                "position": "before",
            },
            {"op": "hide", "ref": "c_lines__zone"},
        ]
        await _customize(
            admin, tenant_id, {"operations": patch}, target=f"{PARENT}.form", kind="view_patch"
        )
        assert _listed(await _meta(app)) == [("remark", False), ("label", False), ("zone", True)]

        # And a field made after it was saved shows at the end.
        await _add(app, name="later")
        assert _listed(await _meta(app))[-1] == ("later", False)
    finally:
        await admin.execute("DELETE FROM meta.view WHERE key = $1", f"{PARENT}.form")


async def test_a_patch_that_writes_a_column_list_keeps_new_fields(gauge: dict[str, Any]) -> None:
    admin, tenant_id = gauge["admin"], gauge["tenant"]["tenant_id"]
    app = _admin_app(gauge)
    await _form_with_columns(admin)
    try:
        await _add(app, name="zone")
        written = {
            "op": "replace",
            "ref": "f_lines",
            "element": {
                "field": {"id": "f_lines", "field": "lines"},
                "children": [{"column": {"id": "c_lines_weight", "field": "weight"}}],
            },
        }
        await _customize(
            admin,
            tenant_id,
            {"operations": [written]},
            target=f"{PARENT}.form",
            kind="view_patch",
        )
        assert _listed(await _meta(app)) == [("weight", False), ("zone", False)]
    finally:
        await admin.execute("DELETE FROM meta.view WHERE key = $1", f"{PARENT}.form")


async def test_a_row_type_that_marks_its_table_columns_marks_the_new_ones(
    gauge: dict[str, Any],
) -> None:
    admin = gauge["admin"]
    app = _admin_app(gauge)
    await admin.execute(
        "UPDATE meta.field SET options = '{\"in_grid\": true}'"
        " WHERE entity_key = $1 AND fieldname = 'label'",
        ROW,
    )
    invalidate_all_cached()
    await _add(app, name="zone")
    assert _columns(await _meta(app))["zone"]["options"]["in_grid"] is True


async def test_many_entities_at_once_have_the_row_fields_too(gauge: dict[str, Any]) -> None:
    admin, tenant_id = gauge["admin"], gauge["tenant"]["tenant_id"]
    await _add(_admin_app(gauge), name="zone")
    tx = EngineTransaction(cast("Any", admin), tenant_id=tenant_id)
    invalidate_all_cached()
    many = await get_compiled_entities(tx, tenant_id=tenant_id, entity_keys=[PARENT])
    lines = next(field for field in many[PARENT].fields if field.name == "lines")
    columns = cast("list[dict[str, Any]]", (lines.options or {})["fields"])
    assert columns[-1]["name"] == "zone"
    alone, _ = await get_compiled_entity(tx, tenant_id=tenant_id, entity_key=PARENT)
    assert alone is many[PARENT]  # one place in the cache for both ways


async def test_a_default_stored_before_it_was_checked_is_left_out(gauge: dict[str, Any]) -> None:
    admin, tenant_id = gauge["admin"], gauge["tenant"]["tenant_id"]
    app = _admin_app(gauge)
    payload = {"name": "count", "type": "int", "default": "many"}
    await _customize(admin, tenant_id, payload, target=ROW, kind="custom_field")
    assert "default" not in _columns(await _meta(app))["count"]
    document = await _create(app, lines=[{}])
    assert document["lines"][0].get("count") is None


async def test_new_rows_take_the_default_and_old_ones_stay(gauge: dict[str, Any]) -> None:
    app = _admin_app(gauge)
    old = await _create(app, lines=[{"label": "old"}])
    await _add(app, name="zone", default="north")
    await _add(app, name="count", type="int", default=3)
    await _add(app, name="price", type="decimal", default=1.5)
    await _add(app, name="done", type="check", default=False)
    await _add(app, name="day", type="date", default="2027-01-31")

    # The same values as when they are sent.
    sent = {"zone": "north", "count": 3, "price": "1.5", "done": False, "day": "2027-01-31"}
    document = await _create(app, lines=[{"label": "bare"}, {"label": "sent", **sent}])
    bare, given = document["lines"]
    assert {name: bare.get(name) for name in sent} == {name: given.get(name) for name in sent}
    assert (bare["zone"], bare["count"], bare["done"], bare["day"]) == (
        "north",
        3,
        False,
        "2027-01-31",
    )

    emptied = await _create(app, lines=[{"label": "null", "zone": None, "count": None}])
    assert emptied["lines"][0].get("zone") is None
    assert emptied["lines"][0].get("count") is None
    assert emptied["lines"][0]["day"] == "2027-01-31"

    # A row from before the field existed keeps having no value; one added now has the default.
    [kept] = old["lines"]
    changed = await _patch(app, old, lines=[{"id": kept["id"], "label": "renamed"}, {}])
    assert changed["lines"][0].get("zone") is None
    assert changed["lines"][1]["zone"] == "north"
    read = await _request(app, "GET", f"{URL}/{old['id']}")
    assert [line.get("zone") for line in read.json()["lines"]] == [None, "north"]


async def test_a_new_document_takes_the_default_of_its_own_fields(gauge: dict[str, Any]) -> None:
    app = _admin_app(gauge)
    old = await _create(app)
    await _add(app, HEADER_FIELDS, name="grade", type="int", default=7)
    await _add(app, HEADER_FIELDS, name="must", default="yes", required=True)

    assert (await _meta(app))["fields"][-2]["default"] == 7
    document = await _create(app)
    assert (document["grade"], document["must"]) == (7, "yes")
    assert (await _create(app, grade=None)).get("grade") is None
    changed = await _patch(app, old, title="two")
    assert changed.get("grade") is None

    refused = await _request(app, "POST", URL, json={"title": "three", "must": None})
    assert refused.status_code in (400, 422), refused.text
    assert _fields(refused) == ["must"]


async def test_a_read_only_field_holds_its_default(gauge: dict[str, Any]) -> None:
    """No request may send it, so only the server can give it its default."""
    admin, tenant_id = gauge["admin"], gauge["tenant"]["tenant_id"]
    app = _admin_app(gauge)
    for target, name in ((PARENT, "origin"), (ROW, "source")):
        payload = {"name": name, "type": "data", "read_only": True, "default": "hand"}
        await _customize(admin, tenant_id, payload, target=target, kind="custom_field")

    document = await _create(app, lines=[{"label": "a"}])
    assert document["origin"] == "hand"
    assert document["lines"][0]["source"] == "hand"
    changed = await _patch(app, document, lines=[*[{"id": document["lines"][0]["id"]}], {}])
    assert [line["source"] for line in changed["lines"]] == ["hand", "hand"]
    refused = await _request(app, "POST", URL, json={"title": "x", "origin": "other"})
    assert refused.status_code == 400, refused.text
    assert _fields(refused) == ["origin"]


async def test_a_read_only_field_of_settings_holds_its_default(gauge: dict[str, Any]) -> None:
    admin, tenant_id = gauge["admin"], gauge["tenant"]["tenant_id"]
    payload = {"name": "source", "type": "data", "read_only": True, "default": "hand"}
    await _customize(admin, tenant_id, payload, target="core.TaxSettings", kind="custom_field")
    try:
        response = await _request(_admin_app(gauge), "GET", "/api/v1/settings/core.TaxSettings")
        assert response.status_code == 200, response.text
        assert response.json()["source"] == "hand", response.text
    finally:
        await admin.execute("DELETE FROM core.tax_settings WHERE tenant_id = $1", tenant_id)


@pytest.mark.parametrize(
    ("kind", "good", "bad"),
    [
        ("data", "text", 5),
        ("text", "text", True),
        ("int", 4, "4"),
        ("int", -4, 4.5),
        ("int", 0, 2**63),
        ("decimal", 1.5, "one"),
        ("decimal", "2.50", True),
        ("check", True, "true"),
        ("date", "2027-02-28", "2027-02-30"),
        ("date", "2027-02-28", "tomorrow"),
        ("select", "A", "C"),
    ],
)
async def test_a_default_that_does_not_fit_is_refused(
    gauge: dict[str, Any], kind: str, good: Any, bad: Any
) -> None:
    app = _admin_app(gauge)
    options = {"options": ["A", "B"]} if kind == "select" else {}
    body = {"name": "zone", "type": kind, "label": "Zone", **options}

    refused = await _request(app, "POST", ROW_FIELDS, json={**body, "default": bad})
    assert refused.status_code == 400, refused.text
    assert _fields(refused) == ["default"]

    await _add(app, **body, default=good)
    edited = await _request(app, "PATCH", f"{ROW_FIELDS}/zone", json={"default": bad})
    assert edited.status_code == 400, edited.text
    assert _fields(edited) == ["default"]
    listed = await _request(app, "GET", ROW_FIELDS)
    assert listed.json()[0]["default"] == good


async def test_the_default_changes_and_goes_with_the_field(gauge: dict[str, Any]) -> None:
    app = _admin_app(gauge)
    await _add(app, name="zone", type="select", options=["A", "B"], default="B")

    # The choice that is the default cannot go without it.
    refused = await _request(app, "PATCH", f"{ROW_FIELDS}/zone", json={"options": ["A"]})
    assert refused.status_code == 400, refused.text
    assert _fields(refused) == ["default"]
    moved = await _request(
        app, "PATCH", f"{ROW_FIELDS}/zone", json={"options": ["A"], "default": "A"}
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["default"] == "A"
    # Another change keeps it.
    renamed = await _request(app, "PATCH", f"{ROW_FIELDS}/zone", json={"label": "Area"})
    assert renamed.json()["default"] == "A"

    for nothing in (None, ""):
        await _request(app, "PATCH", f"{ROW_FIELDS}/zone", json={"default": "A"})
        removed = await _request(app, "PATCH", f"{ROW_FIELDS}/zone", json={"default": nothing})
        assert removed.json()["default"] is None
        assert "default" not in _columns(await _meta(app))["zone"]
    document = await _create(app, lines=[{}])
    assert document["lines"][0].get("zone") is None


async def test_an_override_of_a_default_must_fit_too(gauge: dict[str, Any]) -> None:
    app = _admin_app(gauge)
    path = f"/api/v1/meta/{PARENT}/property-overrides"
    refused = await _request(
        app, "POST", path, json={"field": "title", "property": "default", "value": 5}
    )
    assert refused.status_code == 400, refused.text
    assert _fields(refused) == ["value"]
    accepted = await _request(
        app, "POST", path, json={"field": "title", "property": "default", "value": "new"}
    )
    assert accepted.status_code == 201, accepted.text


async def test_a_required_row_field_is_asked_of_new_rows(gauge: dict[str, Any]) -> None:
    app = _admin_app(gauge)
    old = await _create(app, lines=[{"label": "old"}])
    await _add(app, name="zone", required=True)

    refused = await _request(app, "POST", URL, json={"title": "t", "lines": [{}]})
    assert refused.status_code == 400, refused.text
    assert _fields(refused) == ["lines[0].zone"]
    # The row from before is not asked for it.
    changed = await _patch(app, old, lines=[{"id": old["lines"][0]["id"], "label": "new"}])
    assert changed["lines"][0]["label"] == "new"


async def test_row_fields_can_be_deleted_and_their_values_cleared(gauge: dict[str, Any]) -> None:
    app = _admin_app(gauge)
    await _add(app, name="zone")
    await _create(app, lines=[{"zone": "north"}, {"zone": "south"}, {}])

    deleted = await _request(app, "DELETE", f"{ROW_FIELDS}/zone")
    assert deleted.status_code == 204, deleted.text
    assert "zone" not in _columns(await _meta(app))
    counted = await _request(app, "GET", f"{ROW_FIELDS}/zone/values")
    assert counted.json()["records"] == 2, counted.text
    cleared = await _request(app, "POST", f"{ROW_FIELDS}/zone/clear-values", json={"records": 2})
    assert cleared.status_code == 200, cleared.text
    assert (await _request(app, "GET", f"{ROW_FIELDS}/zone/values")).json()["records"] == 0


async def test_only_an_admin_adds_row_fields_and_rows_take_nothing_else(
    gauge: dict[str, Any],
) -> None:
    low = _app_for(gauge["tenant"]["low"], "Sales User")
    body = {"name": "zone", "type": "data", "label": "Zone"}
    assert (await _request(low, "POST", ROW_FIELDS, json=body)).status_code == 403
    visitor = _app_for(gauge["tenant"]["visitor"], "Visitor")
    assert (await _request(visitor, "GET", ROW_FIELDS)).status_code == 403

    app = _admin_app(gauge)
    override = await _request(
        app,
        "POST",
        f"/api/v1/meta/{ROW}/property-overrides",
        json={"field": "label", "property": "required", "value": True},
    )
    assert override.status_code == 400, override.text


@pytest.mark.parametrize(
    "name", ["idx", "parent_id", "parent_field", "parent", "parentfield", "parenttype"]
)
async def test_a_row_field_cannot_take_a_name_a_row_has(gauge: dict[str, Any], name: str) -> None:
    app = _admin_app(gauge)
    body = {"name": name, "type": "data", "label": "Taken"}
    refused = await _request(app, "POST", ROW_FIELDS, json=body)
    assert refused.status_code == 400, refused.text
    assert _fields(refused) == ["name"]
    assert "reserved" in refused.text
    # A document has no such column.
    await _add(app, HEADER_FIELDS, name=name)


async def test_a_row_field_that_a_layout_names_stays(gauge: dict[str, Any]) -> None:
    """Without it the layout would not compile, and the document with it (major of #594)."""
    admin, tenant_id = gauge["admin"], gauge["tenant"]["tenant_id"]
    app = _admin_app(gauge)
    await _form_with_columns(admin)
    try:
        await _add(app, name="gone")
        patch = {"operations": [{"op": "hide", "ref": "c_lines__gone"}]}
        await _customize(admin, tenant_id, patch, target=f"{PARENT}.form", kind="view_patch")

        refused = await _request(app, "DELETE", f"{ROW_FIELDS}/gone")
        assert refused.status_code == 400, refused.text
        assert "c_lines__gone" in refused.text
        assert "gone" in _columns(await _meta(app))
        assert (await _create(app, lines=[{"gone": "here"}]))["lines"][0]["gone"] == "here"
    finally:
        await admin.execute("DELETE FROM meta.view WHERE key = $1", f"{PARENT}.form")


async def test_a_document_that_is_broken_already_does_not_keep_a_row_field(
    gauge: dict[str, Any],
) -> None:
    admin, tenant_id = gauge["admin"], gauge["tenant"]["tenant_id"]
    app = _admin_app(gauge)
    await _add(app, name="gone")
    patch = {"operations": [{"op": "hide", "ref": "f_no_such"}]}
    await _customize(admin, tenant_id, patch, target=f"{PARENT}.form", kind="view_patch")
    deleted = await _request(app, "DELETE", f"{ROW_FIELDS}/gone")
    assert deleted.status_code == 204, deleted.text


async def _act(app: FastAPI, document: dict[str, Any], action: str) -> dict[str, Any]:
    done = await _request(
        app,
        "POST",
        f"{URL}/{document['id']}/actions/{action}",
        json={"version": document["version"]},
    )
    assert done.status_code in (200, 201), done.text
    answer: dict[str, Any] = done.json()
    return answer


async def test_amending_copies_the_document_and_brings_no_default(
    gauge: dict[str, Any],
) -> None:
    admin, tenant_id = gauge["admin"], gauge["tenant"]["tenant_id"]
    await admin.execute("UPDATE meta.entity SET is_submittable = TRUE WHERE key = $1", PARENT)
    invalidate_all_cached()
    app = _admin_app(gauge)
    old = await _create(app, lines=[{"label": "old"}])

    hand = {"name": "origin", "type": "data", "read_only": True, "default": "first"}
    await _customize(admin, tenant_id, hand, target=PARENT, kind="custom_field")
    kept = await _create(app)
    await admin.execute(
        "UPDATE meta.customization SET payload = jsonb_set(payload, '{default}', '\"second\"')"
        " WHERE target = $1 AND payload ->> 'name' = 'origin'",
        PARENT,
    )
    await _add(app, HEADER_FIELDS, name="late", default="LATE")
    await _add(app, name="zone", default="north")

    amended = await _act(app, await _act(app, await _act(app, old, "submit"), "cancel"), "amend")
    assert amended.get("late") is None
    assert amended.get("origin") is None
    assert amended["lines"][0].get("zone") is None

    # What no request may set is copied, not filled again.
    amended = await _act(app, await _act(app, await _act(app, kept, "submit"), "cancel"), "amend")
    assert amended["origin"] == "first"


async def test_a_row_that_links_to_its_own_document_goes_with_it(gauge: dict[str, Any]) -> None:
    app = _admin_app(gauge)
    payload = {"name": "rel", "type": "link", "label": "Rel", "target": PARENT}
    await _customize(
        gauge["admin"], gauge["tenant"]["tenant_id"], payload, target=ROW, kind="custom_field"
    )
    document = await _create(app, lines=[{}])
    line = {"id": document["lines"][0]["id"], "rel": document["id"]}
    document = await _patch(app, document, lines=[line])
    body = {"version": document["version"]}
    deleted = await _request(app, "DELETE", f"{URL}/{document['id']}", json=body)
    assert deleted.status_code == 204, deleted.text


@pytest.mark.parametrize("read_only", [False, True])
async def test_a_link_default_whose_record_is_gone_is_left_out(
    gauge: dict[str, Any], read_only: bool
) -> None:
    admin, tenant_id = gauge["admin"], gauge["tenant"]["tenant_id"]
    app = _admin_app(gauge)
    target = await _create(app, title="the default")
    for owner in (PARENT, ROW):
        payload = {
            "name": "rel",
            "type": "link",
            "label": "Rel",
            "target": PARENT,
            "default": target["id"],
            "read_only": read_only,
        }
        await _customize(admin, tenant_id, payload, target=owner, kind="custom_field")

    there = await _create(app, lines=[{}])
    assert (there["rel"], there["lines"][0]["rel"]) == (target["id"], target["id"])

    # A record that others link to stays, also when only a row does (#564).
    body = {"version": target["version"]}
    refused = await _request(app, "DELETE", f"{URL}/{target['id']}", json=body)
    assert refused.status_code == 409, refused.text
    gone = await _request(app, "DELETE", f"{URL}/{there['id']}", json={"version": there["version"]})
    assert gone.status_code == 204, gone.text
    deleted = await _request(
        app, "DELETE", f"{URL}/{target['id']}", json={"version": target["version"]}
    )
    assert deleted.status_code == 204, deleted.text
    # Not named, or sent along as the form filled it in.
    sent = {} if read_only else {"rel": target["id"]}
    for named in ({}, sent):
        document = await _create(app, lines=[dict(named)], **named)
        assert document.get("rel") is None
        assert document["lines"][0].get("rel") is None
        changed = await _patch(app, document, lines=[{"id": document["lines"][0]["id"]}, {**named}])
        assert [line.get("rel") for line in changed["lines"]] == [None, None]
    # Any other record that is not there is still refused.
    if not read_only:
        other = "00000000-0000-4000-8000-000000000554"
        refused = await _request(app, "POST", URL, json={"title": "t", "rel": other})
        assert refused.status_code == 400, refused.text
        assert _fields(refused) == ["rel"]


@pytest.mark.parametrize("owner", [PARENT, ROW])
async def test_a_required_link_whose_default_is_gone_is_asked_for(
    gauge: dict[str, Any], owner: str
) -> None:
    admin, tenant_id = gauge["admin"], gauge["tenant"]["tenant_id"]
    app = _admin_app(gauge)
    target = await _create(app, title="there")
    gone = "00000000-0000-4000-8000-000000000554"
    payload: dict[str, Any] = {"name": "rel", "type": "link", "label": "Rel", "target": PARENT}
    payload |= {"default": gone, "required": True}
    await _customize(admin, tenant_id, payload, target=owner, kind="custom_field")

    def body(**rel: str) -> dict[str, Any]:
        return {"title": "t", **rel} if owner == PARENT else {"title": "t", "lines": [rel]}

    asked = "rel" if owner == PARENT else "lines[0].rel"
    # Not named, or sent along as the form filled it in.
    for sent in (body(), body(rel=gone)):
        refused = await _request(app, "POST", URL, json=sent)
        assert refused.status_code == 422, refused.text
        assert _fields(refused) == [asked]
    created = await _request(app, "POST", URL, json=body(rel=target["id"]))
    assert created.status_code == 201, created.text
