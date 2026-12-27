"""Stored custom values that do not fit their field's type (issue #482).

They should not be there, but whatever put one into a record must not fail a
list, a filter, a total or a form for everybody (400 and 500 before). The value
reads as empty and stays stored as it is.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi import FastAPI
from test_customization import (
    ENTITY,
    _admin,
    _app_for,
    _close_engine_pool,
    _request,
    seed,
)

__all__ = ["_close_engine_pool", "seed"]

pytestmark = pytest.mark.db

#: Field type, a value that fits, one that does not, and a filter only the first meets.
CASES = [
    ("int", 5, "tall", {"op": ">", "value": 1}),
    ("int", 5, 99999999999999999999, {"op": ">", "value": 1}),
    ("int", 5, [7], {"op": ">", "value": 1}),
    ("decimal", 2.5, "NaN", {"op": ">", "value": 1}),
    ("check", True, "maybe", {"op": "=", "value": True}),
    ("date", "2026-05-01", "soon", {"op": ">", "value": "2026-01-01"}),
    ("date", "2026-05-01", 12, {"op": ">", "value": "2026-01-01"}),
]


async def _field(app: FastAPI, fieldtype: str, name: str = "grade") -> None:
    created = await _request(
        app,
        "POST",
        f"/api/v1/meta/{ENTITY}/custom-fields",
        json={"name": name, "label": name, "type": fieldtype, "in_filter": True},
    )
    assert created.status_code == 201, created.text


async def _widget(app: FastAPI, name: str, **values: Any) -> dict[str, Any]:
    created = await _request(
        app, "POST", f"/api/v1/resource/{ENTITY}", json={"widget_name": name, **values}
    )
    assert created.status_code == 201, created.text
    document: dict[str, Any] = created.json()
    return document


async def _store(document: dict[str, Any], **custom: Any) -> None:
    admin = await _admin()
    try:
        await admin.execute(
            "UPDATE t99.widget SET custom = custom || $2::jsonb WHERE id = $1",
            document["id"],
            json.dumps(custom),
        )
    finally:
        await admin.close()


async def _stored(document: dict[str, Any]) -> dict[str, Any]:
    admin = await _admin()
    try:
        raw = await admin.fetchval("SELECT custom FROM t99.widget WHERE id = $1", document["id"])
    finally:
        await admin.close()
    custom: dict[str, Any] = json.loads(raw)
    return custom


@pytest.mark.parametrize(("fieldtype", "fits", "misfit", "condition"), CASES)
async def test_a_misfit_reads_as_empty_everywhere(
    seed: dict[str, Any], fieldtype: str, fits: Any, misfit: Any, condition: dict[str, Any]
) -> None:
    app = _app_for(seed["tenant_a"])
    await _field(app, fieldtype)
    await _widget(app, "Good", grade=fits)
    bad = await _widget(app, "Bad")
    await _store(bad, grade=misfit)
    resource = f"/api/v1/resource/{ENTITY}"

    listed = await _request(app, "GET", resource)
    assert listed.status_code == 200, listed.text
    shown = {item["widget_name"]: item["grade"] for item in listed.json()["items"]}
    assert shown["Bad"] is None
    assert shown["Good"] is not None

    filters = json.dumps({"field": "grade", **condition})
    filtered = await _request(app, "GET", resource, params={"filters": filters})
    assert filtered.status_code == 200, filtered.text
    assert [item["widget_name"] for item in filtered.json()["items"]] == ["Good"]

    if fieldtype in ("int", "decimal"):
        params = {"group_by": "status", "measure": "sum", "field": "grade"}
    else:
        params = {"group_by": "grade"}
    grouped = await _request(app, "GET", f"{resource}/aggregate", params=params)
    assert grouped.status_code == 200, grouped.text
    if fieldtype in ("int", "decimal"):
        assert [float(group["value"]) for group in grouped.json()["groups"]] == [fits]

    opened = await _request(app, "GET", f"{resource}/{bad['id']}")
    assert opened.status_code == 200, opened.text
    assert opened.json()["grade"] is None


async def test_saving_another_field_leaves_a_misfit_alone(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    await _field(app, "int")
    document = await _widget(app, "Bad")
    await _store(document, grade="tall")
    path = f"/api/v1/resource/{ENTITY}/{document['id']}"

    saved = await _request(
        app, "PATCH", path, json={"version": document["version"], "phone": "123"}
    )
    assert saved.status_code == 200, saved.text
    assert await _stored(document) == {"grade": "tall"}

    corrected = await _request(
        app, "PATCH", path, json={"version": saved.json()["version"], "grade": 4}
    )
    assert corrected.status_code == 200, corrected.text
    assert await _stored(document) == {"grade": 4}


async def test_a_new_value_the_field_could_not_show_is_refused(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    await _field(app, "int")
    refused = await _request(
        app, "POST", f"/api/v1/resource/{ENTITY}", json={"widget_name": "Big", "grade": 10**20}
    )
    assert refused.status_code == 400, refused.text
    assert refused.json()["errors"][0]["field"] == "grade"


async def test_saving_a_record_keeps_the_values_of_deleted_fields(seed: dict[str, Any]) -> None:
    """They were lost with the next save of the record, so a field came back without them."""
    app = _app_for(seed["tenant_a"])
    await _field(app, "int")
    await _field(app, "data", "shade")
    document = await _widget(app, "Keeps", grade=5, shade="blue")
    gone = await _request(app, "DELETE", f"/api/v1/meta/{ENTITY}/custom-fields/grade")
    assert gone.status_code == 204, gone.text

    saved = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{ENTITY}/{document['id']}",
        json={"version": document["version"], "shade": "red"},
    )
    assert saved.status_code == 200, saved.text
    assert "grade" not in saved.json()
    assert await _stored(document) == {"grade": 5, "shade": "red"}
