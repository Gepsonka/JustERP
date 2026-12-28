"""Deleting a custom field and using its name again (issue #482).

The values stay in the records. The same type brings them back; another type is
refused until an administrator has cleared them, told how many records change.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
import pytest_asyncio
from erp_api import customization
from erp_core.metadata import custom_fields
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.testing.locks import hold_rows
from fastapi import FastAPI
from test_custom_field_misfits import _field, _stored, _widget
from test_customization import (
    ADMIN_DSN,
    ENTITY,
    _admin,
    _app_for,
    _close_engine_pool,
    _request,
    seed,
)

__all__ = ["_close_engine_pool", "seed"]

pytestmark = pytest.mark.db

FIELDS = f"/api/v1/meta/{ENTITY}/custom-fields"
RESOURCE = f"/api/v1/resource/{ENTITY}"


@pytest_asyncio.fixture
async def app(seed: dict[str, Any]) -> AsyncIterator[FastAPI]:
    """The app for the first tenant's administrator; widgets can be submitted."""
    admin = await _admin()
    try:
        await admin.execute("UPDATE meta.entity SET is_submittable = TRUE WHERE key = $1", ENTITY)
        invalidate_all_cached()
        yield _app_for(seed["tenant_a"])
        await admin.execute(
            "DELETE FROM queue.q_default WHERE message ->> 'tenant_id' = $1",
            str(seed["tenant_a"]["tenant_id"]),
        )
    finally:
        await admin.close()


async def _delete(app: FastAPI, name: str = "grade") -> None:
    gone = await _request(app, "DELETE", f"{FIELDS}/{name}")
    assert gone.status_code == 204, gone.text


async def _create(
    app: FastAPI, fieldtype: str, language: str = "en", **extra: Any
) -> httpx.Response:
    return await _request(
        app,
        "POST",
        FIELDS,
        json={"name": "grade", "label": "Grade", "type": fieldtype, "in_filter": True, **extra},
        headers={"Accept-Language": language},
    )


async def _clear(app: FastAPI, records: int) -> httpx.Response:
    return await _request(app, "POST", f"{FIELDS}/grade/clear-values", json={"records": records})


async def _act(app: FastAPI, document: dict[str, Any], action: str) -> dict[str, Any]:
    done = await _request(
        app,
        "POST",
        f"{RESOURCE}/{document['id']}/actions/{action}",
        json={"version": document["version"]},
    )
    assert done.status_code == 200, done.text
    result: dict[str, Any] = done.json()
    return result


async def _jobs(seed: dict[str, Any], handler: str) -> list[dict[str, Any]]:
    admin = await _admin()
    try:
        rows = await admin.fetch(
            "SELECT message FROM queue.q_default WHERE message ->> 'tenant_id' = $1"
            " AND message ->> 'handler' = $2 ORDER BY msg_id",
            str(seed["tenant_a"]["tenant_id"]),
            handler,
        )
    finally:
        await admin.close()
    return [json.loads(row["message"])["payload"]["kwargs"] for row in rows]


async def test_the_same_type_brings_the_values_back(app: FastAPI) -> None:
    await _field(app, "int")
    document = await _widget(app, "Keeps", grade=5)
    await _delete(app)
    created = await _create(app, "int")
    assert created.status_code == 201, created.text
    shown = await _request(app, "GET", f"{RESOURCE}/{document['id']}")
    assert shown.json()["grade"] == 5


async def test_another_type_is_refused_while_any_record_has_a_value(app: FastAPI) -> None:
    """Drafts, submitted and cancelled documents and the trash all count; empty values do not."""
    await _field(app, "data")
    await _widget(app, "Draft", grade="tall")
    await _act(app, await _widget(app, "Submitted", grade="low"), "submit")
    await _act(
        app, await _act(app, await _widget(app, "Cancelled", grade="low"), "submit"), "cancel"
    )
    trash = await _widget(app, "Trash", grade="low")
    admin = await _admin()
    try:
        await admin.execute("UPDATE t99.widget SET deleted_at = now() WHERE id = $1", trash["id"])
    finally:
        await admin.close()
    await _widget(app, "Empty", grade="")
    await _widget(app, "None")
    await _delete(app)

    for fieldtype in ("int", "text"):
        refused = await _create(app, fieldtype)
        assert refused.status_code == 400, refused.text
        problem = refused.json()
        assert problem["details"]["old_values"] == {
            "records": 4,
            "type": "data",
            "clearing": False,
        }
        assert "4 records" in problem["detail"]
        assert problem["errors"][0]["field"] == "type"
    hungarian = (await _create(app, "int", "hu")).json()
    assert "4 rekord" in hungarian["detail"]
    assert "4 rekord" in hungarian["errors"][0]["message"]


async def test_a_name_without_values_is_free_for_any_type(app: FastAPI) -> None:
    await _field(app, "data")
    await _widget(app, "None")
    await _delete(app)
    created = await _create(app, "int")
    assert created.status_code == 201, created.text
    # The type to compare with is the last deleted field's, not the first one's.
    await _widget(app, "Five", grade=5)
    await _delete(app)
    assert (await _create(app, "data")).status_code == 400
    assert (await _create(app, "int")).status_code == 201


async def test_another_tenants_values_do_not_count(app: FastAPI, seed: dict[str, Any]) -> None:
    other = _app_for(seed["tenant_b"])
    await _field(other, "data")
    theirs = await _widget(other, "Theirs", grade="tall")
    await _delete(other)
    assert (await _create(app, "int")).status_code == 201
    await _delete(app)
    assert (await _clear(app, 0)).status_code == 200
    assert await _stored(theirs) == {"grade": "tall"}
    count = await _request(app, "GET", f"{FIELDS}/grade/values")
    assert count.json()["records"] == 0


async def test_values_nobody_knows_the_type_of_are_refused_too(app: FastAPI) -> None:
    """The field was deleted before types were remembered, or in the database."""
    await _field(app, "data")
    await _widget(app, "Old", grade="tall")
    admin = await _admin()
    try:
        await admin.execute("DELETE FROM meta.customization WHERE target = $1", ENTITY)
    finally:
        await admin.close()
    invalidate_all_cached()
    refused = await _create(app, "data")
    assert refused.status_code == 400, refused.text
    assert refused.json()["details"]["old_values"]["type"] is None
    assert (await _clear(app, 1)).json()["records"] == 0
    assert (await _create(app, "data")).status_code == 201


async def _events_with(seed: dict[str, Any], text: str) -> int:
    admin = await _admin()
    try:
        found = await admin.fetchval(
            "SELECT count(*) FROM events.outbox"
            " WHERE tenant_id = $1 AND strpos(payload::text, $2) > 0",
            seed["tenant_a"]["tenant_id"],
            text,
        )
    finally:
        await admin.close()
    return int(found)


async def test_clearing_frees_the_name(app: FastAPI, seed: dict[str, Any]) -> None:
    await _field(app, "data")
    await _field(app, "data", "shade")
    await _widget(app, "not to be cleared", shade="red")
    draft = await _widget(app, "Draft", grade="tall", shade="red")
    assert await _events_with(seed, "tall") == 1
    submitted = await _act(app, await _widget(app, "Submitted", grade="low"), "submit")
    cancelled = await _act(
        app, await _act(app, await _widget(app, "Cancelled", grade="low"), "submit"), "cancel"
    )
    await _delete(app)
    cleared = await _clear(app, 3)
    assert cleared.status_code == 200, cleared.text
    assert cleared.json() == {
        "records": 0,
        "deleted_type": None,
        "clearing": False,
        "personal_data": False,
    }
    assert await _stored(draft) == {"shade": "red"}
    # Nor do the events of the records keep a value; the others stay.
    assert await _events_with(seed, "tall") == 0
    assert await _events_with(seed, "low") == 0
    assert await _events_with(seed, "not to be cleared") == 1
    assert "grade" not in await _stored(submitted)
    assert "grade" not in await _stored(cancelled)
    after = (await _request(app, "GET", f"{RESOURCE}/{draft['id']}")).json()
    assert after["version"] == draft["version"] + 1
    assert after["modified_at"] == draft["modified_at"]
    created = await _create(app, "int")
    assert created.status_code == 201, created.text

    admin = await _admin()
    try:
        entries = await admin.fetch(
            "SELECT entity, action, actor, diff FROM audit.change_log"
            " WHERE tenant_id = $1 ORDER BY id DESC",
            seed["tenant_a"]["tenant_id"],
        )
    finally:
        await admin.close()
    person = seed["tenant_a"]["user_id"]
    widgets = [
        entry
        for entry in entries
        if "tall" in entry["diff"] and entry["action"].lower() == "update"
    ]
    assert [entry["actor"] for entry in widgets] == [person]
    summary = next(entry for entry in entries if "deleted_custom_field" in entry["entity"])
    assert summary["actor"] == person
    assert "grade" in summary["diff"]
    assert "3" in summary["diff"]


async def test_clearing_needs_the_number_the_administrator_saw(app: FastAPI) -> None:
    await _field(app, "data")
    document = await _widget(app, "One", grade="tall")
    await _delete(app)
    stale = await _clear(app, 2)
    assert stale.status_code == 409, stale.text
    assert "1" in stale.json()["detail"]
    assert await _stored(document) == {"grade": "tall"}


async def test_the_values_of_an_existing_field_cannot_be_cleared(app: FastAPI) -> None:
    await _field(app, "data")
    document = await _widget(app, "One", grade="tall")
    refused = await _clear(app, 1)
    assert refused.status_code == 400, refused.text
    assert await _stored(document) == {"grade": "tall"}
    # A name that belongs to the module's own field is not to be cleared either.
    own = await _request(app, "POST", f"{FIELDS}/widget_name/clear-values", json={"records": 1})
    assert own.status_code == 400, own.text


async def test_only_a_tenant_admin_counts_and_clears(app: FastAPI, seed: dict[str, Any]) -> None:
    await _field(app, "data")
    document = await _widget(app, "One", grade="tall")
    await _delete(app)
    seller = _app_for(seed["tenant_a"], roles=("Sales Manager",))
    assert (await _request(seller, "GET", f"{FIELDS}/grade/values")).status_code == 403
    assert (await _clear(seller, 1)).status_code == 403
    assert await _stored(document) == {"grade": "tall"}


async def test_many_records_are_cleared_in_portions(
    app: FastAPI, seed: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(custom_fields, "PORTION", 2)
    await _field(app, "data")
    for number in range(5):
        await _widget(app, f"W{number}", grade="tall")
    await _delete(app)
    started = await _clear(app, 5)
    assert started.json() == {
        "records": 3,
        "deleted_type": "data",
        "clearing": True,
        "personal_data": False,
    }
    refused = await _create(app, "data")
    assert refused.status_code == 400, refused.text
    assert refused.json()["details"]["old_values"] == {
        "records": 3,
        "type": "data",
        "clearing": True,
    }
    jobs = await _jobs(seed, custom_fields.CLEAR_VALUES_JOB)
    assert [job["name"] for job in jobs] == ["grade"]
    assert jobs[0]["actor"] == str(seed["tenant_a"]["user_id"])


@pytest.mark.parametrize("path", ["field", "discard"])
async def test_every_deletion_remembers_the_type_and_drops_the_index(
    app: FastAPI, seed: dict[str, Any], path: str
) -> None:
    await _create(app, "data", personal_data=True)
    await _widget(app, "One", grade="tall")
    if path == "field":
        await _delete(app)
    else:
        admin = await _admin()
        try:
            row = await admin.fetchval(
                "SELECT id FROM meta.customization WHERE target = $1", ENTITY
            )
        finally:
            await admin.close()
        gone = await _request(app, "DELETE", f"/api/v1/meta/{ENTITY}/customizations/{row}")
        assert gone.status_code == 204, gone.text
    count = await _request(app, "GET", f"{FIELDS}/grade/values")
    assert count.json() == {
        "records": 1,
        "deleted_type": "data",
        "clearing": False,
        "personal_data": True,
    }
    jobs = await _jobs(seed, custom_fields.DROP_INDEX_JOB)
    assert jobs == [{"entity_key": ENTITY, "name": "grade"}]


async def test_two_people_create_the_same_field_at_once(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two fields of one name would break every request for the record type."""
    both = asyncio.Barrier(2)
    check = custom_fields.check_new_field

    async def checked_by_both(*args: Any, **kwargs: Any) -> bool:
        personal = await check(*args, **kwargs)
        await both.wait()
        return personal

    monkeypatch.setattr(customization, "check_new_field", checked_by_both)
    first, second = sorted(
        await asyncio.gather(_create(app, "int"), _create(app, "data")),
        key=lambda answer: answer.status_code,
    )
    assert (first.status_code, second.status_code) == (201, 400), second.text
    assert second.json()["errors"] == [{"field": "name", "message": "field 'grade' already exists"}]
    fields = await _request(app, "GET", FIELDS)
    assert [field["type"] for field in fields.json()] == [first.json()["type"]]
    assert (await _request(app, "GET", RESOURCE)).status_code == 200


async def test_the_second_who_brings_a_field_back_reads_that_it_exists(app: FastAPI) -> None:
    """Both wait for the deleted field; its values are the new field's by the second turn."""
    await _field(app, "data")
    await _widget(app, "One", grade="tall")
    await _delete(app)
    async with hold_rows(
        ADMIN_DSN,
        "SELECT id FROM meta.deleted_custom_field WHERE target = $1 FOR UPDATE",
        ENTITY,
    ) as queue:
        creating = asyncio.gather(_create(app, "data"), _create(app, "data"))
        await queue.waiting(2)
    first, second = sorted(await creating, key=lambda answer: answer.status_code)
    assert (first.status_code, second.status_code) == (201, 400), second.text
    assert second.json()["errors"] == [{"field": "name", "message": "field 'grade' already exists"}]


async def test_a_field_that_comes_back_is_personal_data_again(app: FastAPI) -> None:
    """Otherwise an anonymization would leave its values in the records."""
    await _create(app, "data", personal_data=True)
    await _widget(app, "One", grade="tall")
    await _delete(app)

    async def bring_back(**extra: Any) -> bool:
        created = await _create(app, "data", **extra)
        assert created.status_code == 201, created.text
        [stored] = (await _request(app, "GET", FIELDS)).json()
        assert stored == created.json()
        await _delete(app)
        found = (await _request(app, "GET", f"{FIELDS}/grade/values")).json()
        assert found["personal_data"] is stored["personal_data"]
        return bool(stored["personal_data"])

    assert await bring_back() is True
    # It is remembered every time, until an administrator says otherwise.
    assert await bring_back() is True
    assert await bring_back(personal_data=False) is False
    assert await bring_back() is False


async def test_without_old_values_a_new_field_starts_as_usual(app: FastAPI) -> None:
    await _create(app, "data", personal_data=True)
    await _widget(app, "One", grade="tall")
    await _delete(app)
    assert (await _clear(app, 1)).json()["records"] == 0
    assert (await _create(app, "data")).json()["personal_data"] is False


async def test_clearing_nothing_keeps_what_a_new_field_gets(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing is locked then, so somebody may create the field and save a value."""

    async def never(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("there is nothing to clear")

    monkeypatch.setattr(custom_fields, "clear_portion", never)
    for remembered in (False, True):
        if remembered:
            await _field(app, "data")
            await _delete(app)
        cleared = await _clear(app, 0)
        assert cleared.status_code == 200, cleared.text
        assert cleared.json()["records"] == 0


async def test_a_modules_new_column_does_not_show_the_deleted_fields_value(app: FastAPI) -> None:
    await _field(app, "int")
    document = await _widget(app, "Older", grade=5)
    await _delete(app)
    admin = await _admin()
    try:
        await admin.execute("ALTER TABLE t99.widget ADD COLUMN grade text")
        await admin.execute(
            "INSERT INTO meta.field (entity_key, fieldname, module, fieldtype, label, storage)"
            " VALUES ($1, 'grade', 't99', 'data', 'Grade', 'column')",
            ENTITY,
        )
        await admin.execute("UPDATE meta.metadata_version SET version = version + 1")
        invalidate_all_cached()
        shown = await _request(app, "GET", f"{RESOURCE}/{document['id']}")
        assert shown.status_code == 200, shown.text
        assert shown.json()["grade"] is None
    finally:
        await admin.execute(
            "DELETE FROM meta.field WHERE entity_key = $1 AND fieldname = 'grade'", ENTITY
        )
        await admin.execute("ALTER TABLE t99.widget DROP COLUMN IF EXISTS grade")
        await admin.execute("UPDATE meta.metadata_version SET version = version + 1")
        invalidate_all_cached()
        await admin.close()


async def test_a_ledger_takes_no_custom_field(app: FastAPI) -> None:
    """Only postings write its entries, and they know no custom fields."""
    admin = await _admin()
    ledger = json.dumps({"ledger": {"dimensions": ["email"], "amounts": ["amount"]}})
    try:
        await admin.execute(
            "UPDATE meta.entity SET is_submittable = FALSE, definition = definition || $2::jsonb"
            " WHERE key = $1",
            ENTITY,
            ledger,
        )
        await admin.execute(
            "INSERT INTO meta.field (entity_key, fieldname, module, fieldtype, label, storage)"
            " VALUES ($1, 'amount', 't99', 'decimal', 'Amount', 'column')",
            ENTITY,
        )
        invalidate_all_cached()
        refused = await _create(app, "int")
        assert refused.status_code == 400, refused.text
        assert "ledger" in refused.json()["detail"]
        assert "napló" in (await _create(app, "int", "hu")).json()["detail"]
    finally:
        await admin.execute(
            "UPDATE meta.entity SET definition = definition - 'ledger' WHERE key = $1", ENTITY
        )
        await admin.execute(
            "DELETE FROM meta.field WHERE entity_key = $1 AND fieldname = 'amount'", ENTITY
        )
        invalidate_all_cached()
        await admin.close()
