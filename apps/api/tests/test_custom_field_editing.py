"""Editing a custom field keeps what the edit does not name (issue #482).

A configuration file can set more on a field than the app shows. The app and
the API must not take any of it away.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from erp_api import customization
from erp_core.data import writes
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

FIELDS = f"/api/v1/meta/{ENTITY}/custom-fields"

#: Every property a configuration file may set on a field, and one nobody knows.
FROM_FILE: dict[str, Any] = {
    "name": "tier",
    "type": "select",
    "label": "Tier",
    "description": "Pick one.",
    "options": {"choices": ["Gold", "Silver"], "max_length": 9},
    "required": False,
    "read_only": True,
    "in_list_view": False,
    "in_filter": True,
    "personal_data": True,
    "ignore_user_permissions": True,
    "depends_on": "eval:doc.widget_name",
    "target": "t99.Widget",
    "of_the_future": {"a": [1]},
}


async def _put(seed: dict[str, Any], payload: dict[str, Any]) -> None:
    """Store a field as a configuration apply does."""
    admin = await _admin()
    try:
        await admin.execute(
            "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
            " VALUES ($1, $2, 'custom_field', $3::jsonb)",
            seed["tenant_a"]["tenant_id"],
            ENTITY,
            json.dumps(payload),
        )
    finally:
        await admin.close()


async def _payload(seed: dict[str, Any]) -> dict[str, Any]:
    admin = await _admin()
    try:
        raw = await admin.fetchval(
            "SELECT payload FROM meta.customization WHERE tenant_id = $1 AND target = $2",
            seed["tenant_a"]["tenant_id"],
            ENTITY,
        )
    finally:
        await admin.close()
    payload: dict[str, Any] = json.loads(raw)
    return payload


async def _edit(app: FastAPI, name: str = "tier", **patch: Any) -> dict[str, Any]:
    edited = await _request(app, "PATCH", f"{FIELDS}/{name}", json=patch)
    assert edited.status_code == 200, edited.text
    answer: dict[str, Any] = edited.json()
    return answer


@pytest.mark.parametrize(
    ("patch", "changed"),
    [
        ({}, {}),
        ({"label": "Level"}, {"label": "Level"}),
        ({"options": ["Gold"]}, {"options": {"choices": ["Gold"], "max_length": 9}}),
        ({"required": True}, {"required": True}),
        ({"in_filter": False}, {"in_filter": False}),
        ({"help_text": "Why?"}, {"description": "Why?"}),
        ({"help_text": ""}, {"description": None}),
        ({"personal_data": False}, {"personal_data": False}),
        # What the form of an older version sends when nothing was changed.
        (
            {
                "label": "Tier",
                "options": ["Gold", "Silver"],
                "required": False,
                "in_list_view": False,
                "help_text": "Pick one.",
            },
            {},
        ),
        # A field that comes into the list gets a filter, as before.
        ({"in_list_view": True}, {"in_list_view": True}),
    ],
)
async def test_an_edit_changes_only_what_it_names(
    seed: dict[str, Any], patch: dict[str, Any], changed: dict[str, Any]
) -> None:
    await _put(seed, FROM_FILE)
    await _edit(_app_for(seed["tenant_a"]), **patch)
    expected = {key: value for key, value in {**FROM_FILE, **changed}.items() if value is not None}
    assert await _payload(seed) == expected


async def test_a_help_text_written_as_a_modules_is_edited_like_any_other(
    seed: dict[str, Any],
) -> None:
    await _put(seed, {"name": "tier", "type": "data", "options": {"help": "From a file."}})
    app = _app_for(seed["tenant_a"])
    listed = (await _request(app, "GET", FIELDS)).json()
    assert listed[0]["help_text"] == "From a file."
    await _edit(app, help_text="From a file.", label="Tier")
    assert (await _payload(seed))["options"] == {"help": "From a file."}

    assert (await _edit(app, help_text=""))["help_text"] is None
    assert await _payload(seed) == {"name": "tier", "type": "data", "label": "Tier", "options": {}}


async def test_an_edit_adds_no_defaults(seed: dict[str, Any]) -> None:
    """Else the next plan would report changes nobody made."""
    await _put(seed, {"name": "tier", "type": "data"})
    app = _app_for(seed["tenant_a"])
    listed = (await _request(app, "GET", FIELDS)).json()
    assert (listed[0]["label"], listed[0]["personal_data"]) == ("tier", False)
    await _edit(app, label="tier", required=False, in_list_view=False, personal_data=False)
    assert await _payload(seed) == {"name": "tier", "type": "data"}


async def test_the_list_and_the_filter_go_together_unless_said_otherwise(
    seed: dict[str, Any],
) -> None:
    await _put(seed, {"name": "tier", "type": "data", "label": "Tier"})
    app = _app_for(seed["tenant_a"])
    assert (await _edit(app, in_list_view=True))["in_filter"] is True
    assert (await _edit(app, in_list_view=False))["in_filter"] is False
    assert (await _edit(app, in_list_view=True, in_filter=False))["in_filter"] is False


async def test_choices_keep_the_name_they_were_stored_under(seed: dict[str, Any]) -> None:
    """``options.options`` means the same as ``options.choices``; ``choices`` wins."""
    await _put(seed, {**FROM_FILE, "options": {"options": ["Gold"]}})
    app = _app_for(seed["tenant_a"])
    assert (await _edit(app, options=["Gold", "Tin"]))["options"] == ["Gold", "Tin"]
    assert (await _payload(seed))["options"] == {"options": ["Gold", "Tin"]}


async def test_personal_data_is_set_and_shown(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    for name, more in (("plain", {}), ("private", {"personal_data": True})):
        body = {"name": name, "type": "data", "label": name, **more}
        created = await _request(app, "POST", FIELDS, json=body)
        assert created.status_code == 201, created.text
        assert created.json()["personal_data"] is (name == "private")

    async def personal() -> set[str]:
        meta = await _request(app, "GET", f"/api/v1/meta/{ENTITY}")
        return {field["name"] for field in meta.json()["fields"] if field["personal_data"]}

    assert await personal() == {"private"}
    assert (await _edit(app, "plain", personal_data=True))["personal_data"] is True
    assert (await _edit(app, "private", personal_data=False))["personal_data"] is False
    assert await personal() == {"plain"}


async def test_two_edits_at_once_both_count(
    seed: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second waits for the first and builds on it: the flag is not lost."""
    await _put(seed, {"name": "tier", "type": "data", "label": "Tier"})
    app = _app_for(seed["tenant_a"])
    write = writes.update
    others: list[asyncio.Task[dict[str, Any]]] = []

    async def write_with_another_waiting(*args: Any, **kwargs: Any) -> Any:
        if not others:
            others.append(asyncio.create_task(_edit(app, label="Level")))
            await _until_one_waits()
        return await write(*args, **kwargs)

    monkeypatch.setattr(customization, "update", write_with_another_waiting)
    await _edit(app, personal_data=True)
    await others[0]
    stored = await _payload(seed)
    assert (stored["label"], stored["personal_data"]) == ("Level", True)


async def _until_one_waits() -> None:
    admin = await _admin()
    try:
        async with asyncio.timeout(20):
            while not await admin.fetchval(  # noqa: ASYNC110 the database tells no event
                "SELECT EXISTS (SELECT 1 FROM pg_stat_activity WHERE datname = current_database()"
                " AND wait_event_type = 'Lock' AND query LIKE '%meta.customization%')"
            ):
                await asyncio.sleep(0.02)
    finally:
        await admin.close()
