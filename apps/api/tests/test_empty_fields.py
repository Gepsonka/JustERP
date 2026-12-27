"""``null`` empties an optional field, on documents and in rows (issue #449).

``t449.Sheet`` and its rows ``t449.SheetRow`` have a field of every type in
``FIELD_TYPES``, once in a column of its own and once as a custom field. A new
type fails :func:`test_every_field_type_has_a_sample` until it is listed here,
and is then emptied like the others.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Final

import asyncpg
import httpx
import pytest
import pytest_asyncio
from erp_api.main import create_app
from erp_api.sdk_backend import ApiEngineBackend
from erp_core import errors
from erp_core.controllers import ControllerRegistry
from erp_core.db import close_pool, engine_transaction_for_job
from erp_core.deps import RequestContext, get_request_context
from erp_core.hooks import HookRegistry
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.metadata.patches import FIELD_TYPES
from erp_core.registries import EngineRegistries
from erp_core.sdk import EngineHandle
from erp_core.testing import create_identity_user, delete_identity_user
from erp_core.testing.schema import create_entity_table
from fastapi import FastAPI

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
pytestmark = pytest.mark.db

SHEET = "t449.Sheet"
ROW = "t449.SheetRow"
URL = f"/api/v1/resource/{SHEET}"

#: Never stored, so there is nothing to empty.
NOT_STORED: Final = frozenset({"computed"})
#: Files live in ``core.attachment`` and belong to documents, not to rows.
FILES: Final = frozenset({"attachment", "image"})

#: Column type and a value. ``None`` as the value: made in the test.
SAMPLES: Final[dict[str, tuple[str, Any]]] = {
    "data": ("text", "short"),
    "text": ("text", "some\ntext"),
    "long_text": ("text", "long"),
    "rich_text": ("text", "<p>rich</p>"),
    "int": ("bigint", 7),
    "decimal": ("numeric", "1.5"),
    "currency": ("numeric", "19.99"),
    "percent": ("numeric", "5"),
    "quantity": ("numeric", "3"),
    "check": ("boolean", True),
    "date": ("date", "2026-03-01"),
    "datetime": ("timestamptz", "2026-03-01T10:00:00+00:00"),
    "time": ("time", "10:30:00"),
    "select": ("text", "Open"),
    "multi_select": ("text[]", ["Open", "Closed"]),
    "link": ("uuid", None),
    "dynamic_link": ("uuid", None),
    "json": ("jsonb", {"a": [1]}),
    "attachment": ("", None),
    "image": ("", None),
    "table": ("", None),
}

_CHOICES: Final = {"choices": ["Open", "Closed"]}


def _fields(*, child: bool) -> list[dict[str, Any]]:
    """Every type as ``f_<type>`` and, where it has a value of its own, ``c_<type>``."""
    options = {
        "select": _CHOICES,
        "multi_select": _CHOICES,
        "dynamic_link": {"entity_field": "target_kind"},
    }
    fields: list[dict[str, Any]] = [{"name": "target_kind", "type": "data"}]
    for kind in sorted(SAMPLES):
        if child and (kind == "table" or kind in FILES):
            continue
        field: dict[str, Any] = {"name": f"f_{kind}", "type": kind, "options": options.get(kind)}
        if kind == "link":
            field["target"] = SHEET
        if kind == "table":
            field["target"] = ROW
        virtual = kind == "table" or kind in FILES
        fields.append({**field, "storage": "virtual" if virtual else "column"})
        if not virtual:
            fields.append({**field, "name": f"c_{kind}", "storage": "custom"})
    fields += [
        {
            "name": "must",
            "type": "data",
            "label": "Must have",
            "required": True,
            "sql": "text NOT NULL",
        },
        # A default makes the column NOT NULL: only an empty default stands for empty.
        {"name": "zero", "type": "decimal", "default": 0, "sql": "numeric NOT NULL DEFAULT 0"},
        {
            "name": "stage",
            "type": "select",
            "options": _CHOICES,
            "default": "Open",
            "sql": "text NOT NULL DEFAULT 'Open'",
        },
        {
            "name": "coin",
            "type": "data",
            "default": "USD",
            "sql": "text NOT NULL DEFAULT 'USD'",
        },
        {"name": "mood", "type": "data", "default": "calm", "storage": "custom"},
        {"name": "secret", "type": "data", "permlevel": 1},
    ]
    if not child:
        fields.append({"name": "late", "type": "data", "allow_on_submit": True})
    return fields


async def _create_entity(admin: asyncpg.Connection, key: str, table: str, *, child: bool) -> None:
    await create_entity_table(admin, "t449", table, parent="sheet" if child else "")
    fields = _fields(child=child)
    for field in fields:
        if field.setdefault("storage", "column") == "column":
            column = field.pop("sql", None) or SAMPLES[field["type"]][0]
            await admin.execute(f'ALTER TABLE t449.{table} ADD COLUMN "{field["name"]}" {column}')
    await admin.execute(
        "INSERT INTO meta.entity (key, module, table_name, label, is_submittable, is_child,"
        " naming_rule, definition) VALUES ($1, 't449', $2, $3, $4, $5, $6::jsonb, $7::jsonb)",
        key,
        f"t449.{table}",
        key.split(".")[1],
        not child,
        child,
        None if child else json.dumps({"series": "SHT-.#####"}),
        json.dumps({"entity": key.split(".")[1], "fields": fields}),
    )
    for field in fields:
        await admin.execute(
            "INSERT INTO meta.field (entity_key, fieldname, module, fieldtype, label, storage,"
            " options, required, default_val, permlevel, allow_on_submit)"
            " VALUES ($1, $2, 't449', $3, $4, $5, $6::jsonb, $7, $8::jsonb, $9, $10)",
            key,
            field["name"],
            field["type"],
            field.get("label", field["name"]),
            field["storage"],
            None if field.get("options") is None else json.dumps(field["options"]),
            field.get("required", False),
            None if "default" not in field else json.dumps(field["default"]),
            field.get("permlevel", 0),
            field.get("allow_on_submit", False),
        )
    for role, level in (("Clerk", 0), ("Boss", 0), ("Boss", 1)):
        await admin.execute(
            "INSERT INTO meta.permission (entity_key, role, permlevel, module, can_read,"
            " can_write, can_create, can_delete, can_submit, can_cancel)"
            " VALUES ($1, $2, $3, 't449', TRUE, TRUE, TRUE, TRUE, TRUE, TRUE)",
            key,
            role,
            level,
        )


async def _drop_entities(admin: asyncpg.Connection) -> None:
    for table in ("permission", "field"):
        await admin.execute(
            f"DELETE FROM meta.{table} WHERE entity_key = ANY ($1)",  # noqa: S608 fixed names
            [ROW, SHEET],
        )
    await admin.execute("DELETE FROM meta.entity WHERE key = ANY ($1)", [ROW, SHEET])
    await admin.execute("DROP SCHEMA IF EXISTS t449 CASCADE")
    invalidate_all_cached()


Hook = Callable[[Any, Any], Awaitable[None]]


@dataclass
class World:
    """One tenant with the two entities, and requests in the name of its people."""

    admin: asyncpg.Connection
    tenant_id: uuid.UUID
    user_id: uuid.UUID

    def app(self, role: str = "Boss", hooks: dict[str, Hook] | None = None) -> FastAPI:
        app = create_app()
        app.dependency_overrides[get_request_context] = lambda: RequestContext(
            user_id=str(self.user_id),
            tenant_id=str(self.tenant_id),
            roles=(role,),
            platform_admin=False,
            principal_type="user",
            scopes=(),
        )
        if hooks is not None:
            registry = HookRegistry()
            for event, hook in hooks.items():
                registry.register(SHEET, event, hook)  # type: ignore[arg-type]
            registry.freeze(module_order=["t449"])
            controllers = ControllerRegistry()
            controllers.freeze(module_order=["t449"])
            app.state.engine_registries = EngineRegistries(
                controllers=controllers, hooks=registry, order=("t449",), dependencies={"t449": ()}
            )
        return app

    async def request(
        self, method: str, url: str, *, app: FastAPI | None = None, **kwargs: Any
    ) -> httpx.Response:
        transport = httpx.ASGITransport(app=app or self.app())
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.request(method, url, **kwargs)

    async def create(self, **values: Any) -> dict[str, Any]:
        made = await self.request("POST", URL, json={"must": "x", **values})
        assert made.status_code == 201, made.text
        document: dict[str, Any] = made.json()
        return document

    async def patch(
        self, document: dict[str, Any], *, app: FastAPI | None = None, **values: Any
    ) -> httpx.Response:
        body = {"version": document["version"], **values}
        return await self.request("PATCH", f"{URL}/{document['id']}", app=app, json=body)

    async def patched(self, document: dict[str, Any], **values: Any) -> dict[str, Any]:
        saved = await self.patch(document, **values)
        assert saved.status_code == 200, f"{values}: {saved.text}"
        after: dict[str, Any] = saved.json()
        return after

    async def restrict(self, *documents: dict[str, Any]) -> None:
        """Leave the person only these documents."""
        for allowed in documents:
            await self.admin.execute(
                "INSERT INTO core.user_permission"
                " (tenant_id, user_id, entity_key, value, apply_to_all)"
                " VALUES ($1, $2, $3, $4, TRUE)",
                self.tenant_id,
                self.user_id,
                SHEET,
                allowed["id"],
            )

    async def check(self, app: FastAPI | None = None, **values: Any) -> dict[str, Any]:
        """The check of a new document without a write."""
        registries = (app or self.app(hooks={})).state.engine_registries
        async with engine_transaction_for_job(tenant_id=self.tenant_id) as tx:
            engine = EngineHandle(tx, registries, self.tenant_id, self.user_id, ("Boss",))
            return await ApiEngineBackend().validate_document(
                engine, SHEET, {"must": "x", **values}
            )

    async def file(self, field_name: str) -> str:
        """An uploaded file that no document has yet."""
        file_id = await self.admin.fetchval(
            "INSERT INTO core.attachment (tenant_id, parent_entity, field_name, filename,"
            " content_type, size_bytes, storage_key, status, uploaded_by, attached_at)"
            " VALUES ($1, $2, $3, 'a.png', 'image/png', 1, $4, 'attached', $5, now())"
            " RETURNING id",
            self.tenant_id,
            SHEET,
            field_name,
            uuid.uuid4().hex,
            self.user_id,
        )
        return str(file_id)

    async def values(self, *, child: bool) -> dict[str, Any]:
        """A value for every field of a document, or of a row."""
        other = await self.create()
        values: dict[str, Any] = {"target_kind": SHEET, "must": "x"}
        for field in _fields(child=child):
            kind = field["type"]
            if not field["name"].startswith(("f_", "c_")):
                continue
            if kind in FILES:
                file_id = await self.file(field["name"])
                values[field["name"]] = [file_id] if kind == "attachment" else file_id
            elif kind == "table":
                values[field["name"]] = [{"must": "row"}]
            else:
                sample = SAMPLES[kind][1]
                values[field["name"]] = other["id"] if sample is None else sample
        return values


@pytest_asyncio.fixture
async def world() -> AsyncIterator[World]:
    admin = await asyncpg.connect(ADMIN_DSN)
    tenant_id, user_id = uuid.uuid4(), uuid.uuid4()
    await _drop_entities(admin)
    await admin.execute("CREATE SCHEMA t449")
    await create_identity_user(admin, user_id, f"empty449-{user_id.hex}@test.example")
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, 'Empty449', $2)",
        tenant_id,
        f"empty449-{tenant_id.hex[:12]}",
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
    for role in ("Boss", "Clerk"):
        role_id = await admin.fetchval(
            "INSERT INTO core.role (tenant_id, name) VALUES ($1, $2) RETURNING id", tenant_id, role
        )
        await admin.execute(
            "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
            tenant_id,
            user_id,
            role_id,
        )
    await _create_entity(admin, SHEET, "sheet", child=False)
    await _create_entity(admin, ROW, "sheet_row", child=True)
    invalidate_all_cached()
    try:
        yield World(admin, tenant_id, user_id)
    finally:
        await close_pool()
        await _drop_entities(admin)
        for table in (
            "core.attachment",
            "core.naming_counter",
            "core.user_permission",
            "events.outbox",
            "audit.change_log",
            "meta.customization",
            "core.user_role",
            "core.role",
        ):
            await admin.execute(
                f"DELETE FROM {table} WHERE tenant_id = $1",  # noqa: S608 fixed names
                tenant_id,
            )
        await admin.execute('DELETE FROM core."user" WHERE id = $1', user_id)
        await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
        await delete_identity_user(admin, user_id)
        await admin.close()


#: What an emptied field of these types reads as.
_READS_EMPTY: Final[dict[str, list[Any]]] = {"table": [], "attachment": []}
#: What the engine changes with every write.
_MOVES: Final = frozenset({"version", "modified_at"})


def test_every_field_type_has_a_sample() -> None:
    assert set(SAMPLES) | NOT_STORED == FIELD_TYPES


async def test_null_empties_every_field_type_of_a_document(world: World) -> None:
    """One field at a time: the others stay as they are."""
    document = await world.create(**await world.values(child=False))
    problems: dict[str, str] = {}
    for field in _fields(child=False):
        name = field["name"]
        if not name.startswith(("f_", "c_")):
            continue
        assert document[name] not in (None, []), name
        saved = await world.patch(document, **{name: None})
        if saved.status_code != 200:
            problems[name] = saved.text
            continue
        after = saved.json()
        moved = {key for key in after if after[key] != document[key]} - _MOVES
        if after[name] != _READS_EMPTY.get(field["type"]) or moved != {name}:
            problems[name] = f"{after[name]!r}, moved {moved}"
        document = after
    assert problems == {}


async def test_null_empties_every_field_type_of_a_row(world: World) -> None:
    """Only what is sent of a row counts: the other cells stay as they are."""
    document = await world.create(f_table=[await world.values(child=True)])
    problems: dict[str, str] = {}
    for field in _fields(child=True):
        name = field["name"]
        if not name.startswith(("f_", "c_")):
            continue
        row = document["f_table"][0]
        assert row[name] is not None, name
        saved = await world.patch(document, f_table=[{"id": row["id"], name: None}])
        if saved.status_code != 200:
            problems[name] = saved.text
            continue
        document = saved.json()
        after = document["f_table"][0]
        moved = {key for key in after if after[key] != row[key]} - _MOVES
        if after[name] is not None or moved != {name}:
            problems[name] = f"{after[name]!r}, moved {moved}"
    assert problems == {}


async def test_null_on_a_new_document_leaves_the_default_out(world: World) -> None:
    """``null`` says "nothing", on documents and rows; a field left out gets its default."""
    blank = {field["name"]: None for field in _fields(child=False)} | {"must": "x"}
    del blank["stage"], blank["coin"]
    row = {field["name"]: None for field in _fields(child=True)} | {"must": "x"}
    del row["stage"], row["coin"]
    made = await world.create(**{**blank, "f_table": [row, {"must": "y"}]})
    assert (made["mood"], made["zero"], made["f_data"]) == (None, "0", None)
    emptied, left_out = made["f_table"]
    assert (emptied["mood"], emptied["zero"]) == (None, "0")
    assert left_out["mood"] == "calm"
    assert (await world.create())["mood"] == "calm"


async def test_an_emptied_field_does_not_get_its_default_again(world: World) -> None:
    document = await world.create(mood="wild", zero="4", f_table=[{"must": "r", "mood": "wild"}])
    row = document["f_table"][0]
    emptied = await world.patched(
        document, mood=None, zero=None, f_table=[{"id": row["id"], "mood": None}]
    )
    assert (emptied["mood"], emptied["zero"]) == (None, "0")
    assert emptied["f_table"][0]["mood"] is None
    # Nor with the next change.
    later = await world.patched(emptied, f_data="x", f_table=[{"id": row["id"], "f_data": "x"}])
    assert (later["mood"], later["f_table"][0]["mood"]) == (None, None)


async def test_an_amendment_keeps_an_emptied_field_empty(world: World) -> None:
    document = await world.create(mood=None, f_table=[{"must": "r", "mood": None}])
    for action in ("submit", "cancel", "amend"):
        answer = await world.request(
            "POST",
            f"{URL}/{document['id']}/actions/{action}",
            json={"version": document["version"]},
        )
        assert answer.status_code in (200, 201), answer.text
        document = answer.json()
    assert document["docstatus"] == 0
    assert (document["mood"], document["f_table"][0]["mood"]) == (None, None)


async def test_a_check_sees_an_emptied_field_as_a_create_does(world: World) -> None:
    checked = await world.check(mood=None, zero=None)
    made = await world.create(mood=None, zero=None)
    assert (checked["mood"], str(checked["zero"])) == (made["mood"], made["zero"]) == (None, "0")
    assert (await world.check())["mood"] == "calm"


async def test_a_check_refuses_an_emptied_field_that_needs_a_value(world: World) -> None:
    with pytest.raises(errors.UnprocessableError, match="Must not be empty: stage"):
        await world.check(stage=None)


async def test_a_check_lets_a_hook_fill_an_emptied_field(world: World) -> None:
    seen: list[tuple[set[str], bool]] = []

    async def fill(doc: Any, ctx: Any) -> None:
        seen.append((set(ctx.emptied_fields), "late" in ctx.provided_fields))
        doc["stage"] = "Closed"

    app = world.app(hooks={"validate": fill})
    await world.check(app, stage=None, late="x")
    made = await world.request("POST", URL, app=app, json={"must": "x", "stage": None, "late": "x"})
    assert made.status_code == 201, made.text
    assert seen == [({"stage"}, True)] * 2


async def test_a_check_fills_a_restricted_link_as_a_create_does(world: World) -> None:
    """Who may see one record only gets it in an empty link, also in one sent as ``null``."""
    first = await world.create()
    # It links to itself: a document that links to no permitted one is hidden.
    only = await world.patched(first, f_link=first["id"], c_link=first["id"])
    await world.restrict(only)
    seen: list[str] = []

    async def note(doc: Any, ctx: Any) -> None:
        seen.append(str(doc["f_link"]))

    app = world.app(hooks={"validate": note})
    await world.check(app, f_link=None)
    # Hidden from the person as soon as it is made: it is not the one record.
    await world.request("POST", URL, app=app, json={"must": "x", "f_link": None})
    assert seen == [only["id"]] * 2


async def test_a_field_that_needs_a_value_is_named(world: World) -> None:
    """Required by the module, by the tenant, or by a column with a default of its own."""
    await world.admin.execute(
        "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
        " VALUES ($1, $2, 'property_override', $3::jsonb)",
        world.tenant_id,
        SHEET,
        json.dumps({"field": "f_data", "property": "required", "value": True}),
    )
    invalidate_all_cached()
    document = await world.create(f_data="x", f_table=[{"must": "r"}])
    row = {"id": document["f_table"][0]["id"]}
    cases: list[tuple[dict[str, Any], str, str]] = [
        ({"must": None}, "must", "Must have"),
        ({"f_data": None}, "f_data", "f_data"),
        ({"stage": None}, "stage", "stage"),
        ({"f_table": [{**row, "must": None}]}, "f_table[0].must", "Must have"),
        ({"f_table": [row, {"must": "new", "stage": None}]}, "f_table[1].stage", "stage"),
    ]
    for values, field, label in cases:
        refused = await world.patch(document, **values)
        assert refused.status_code == 422, (values, refused.text)
        problem = refused.json()
        assert problem["detail"] == f"Must not be empty: {label}."
        assert [(e["field"], e["code"]) for e in problem["errors"]] == [(field, "required")]
        new = await world.request("POST", URL, json={"must": "x", "f_data": "x", **values})
        if "id" not in json.dumps(values):
            assert new.status_code == 422, (values, new.text)
    stored = await world.request("GET", f"{URL}/{document['id']}")
    assert stored.json() == document


async def test_the_metadata_says_which_fields_need_a_value(world: World) -> None:
    """The form learns from it what the API would refuse to empty, in rows as well."""
    # A column may need a value although its field has no default.
    for table in ("sheet", "sheet_row"):
        await world.admin.execute(f"ALTER TABLE t449.{table} ALTER COLUMN f_time SET NOT NULL")
    needing = ["f_time", "stage", "coin"]
    served = (await world.request("GET", f"/api/v1/meta/{SHEET}")).json()["fields"]
    fields = {field["name"]: field for field in served}
    columns = {column["name"]: column for column in fields["f_table"]["options"]["fields"]}
    # Not ``must``: that one is required. Not ``zero``: its column stores 0 for empty.
    assert [name for name, field in fields.items() if field["needs_value"]] == needing
    assert [name for name, column in columns.items() if column.get("needs_value")] == needing
    assert "not_null" not in fields["stage"]


async def test_a_field_that_needs_a_value_may_be_left_out_of_a_new_document(world: World) -> None:
    document = await world.create(f_table=[{"must": "r"}])
    assert (document["stage"], document["f_table"][0]["stage"]) == ("Open", "Open")


async def test_a_row_added_by_an_update_is_as_new_as_one_of_a_new_document(world: World) -> None:
    document = await world.create(f_table=[{"must": "first", "mood": "wild"}])
    first = {"id": document["f_table"][0]["id"]}
    refused = await world.patch(document, f_table=[first, {"f_data": "x"}])
    assert refused.status_code == 400, refused.text
    [problem] = refused.json()["errors"]
    assert (problem["field"], problem["code"]) == ("f_table[1].must", "required")
    after = await world.patched(
        document, f_table=[first, {"must": "x"}, {"must": "y", "mood": None}]
    )
    kept, new, without = after["f_table"]
    assert (new["mood"], new["stage"], new["zero"]) == ("calm", "Open", "0")
    assert (without["mood"], without["stage"]) == (None, "Open")
    # The defaults are for new rows only.
    assert (kept["mood"], kept["must"]) == ("wild", "first")


@pytest.mark.parametrize("text", ["", "   ", "\n\t"])
async def test_a_blank_text_is_no_value_where_one_is_needed(world: World, text: str) -> None:
    document = await world.create(f_data="x", f_table=[{"must": "r"}])
    row = {"id": document["f_table"][0]["id"]}
    for values, field in (
        ({"must": text}, "must"),
        ({"coin": text}, "coin"),
        ({"f_table": [{**row, "must": text}]}, "f_table[0].must"),
        ({"f_table": [row, {"must": text}]}, "f_table[1].must"),
    ):
        refused = await world.patch(document, **values)
        assert refused.status_code == 422, (values, refused.text)
        assert [(e["field"], e["code"]) for e in refused.json()["errors"]] == [(field, "required")]
    new = await world.request("POST", URL, json={"must": text})
    assert new.status_code == 422, new.text
    # Elsewhere it is a text like any other.
    assert (await world.patched(document, f_data=text))["f_data"] == text


async def test_a_needed_field_without_a_default_is_named_when_it_is_left_out(world: World) -> None:
    for table in ("sheet", "sheet_row"):
        await world.admin.execute(f"ALTER TABLE t449.{table} ALTER COLUMN f_time SET NOT NULL")

    async def fill(doc: Any, ctx: Any) -> None:
        doc["f_time"] = "10:00"

    time = {"must": "x", "f_time": "09:00"}
    for body, field in (
        ({"must": "x"}, "f_time"),
        ({**time, "f_table": [{"must": "r"}]}, "f_table[0].f_time"),
    ):
        refused = await world.request("POST", URL, json=body)
        assert refused.status_code == 422, refused.text
        [problem] = refused.json()["errors"]
        assert problem == {"field": field, "code": "required", "message": problem["message"]}
        assert problem["message"] == "This field is required."
    with pytest.raises(errors.UnprocessableError, match="f_time"):
        await world.check()
    app = world.app(hooks={"before_insert": fill})
    made = await world.request("POST", URL, app=app, json={"must": "x"})
    assert (made.status_code, made.json()["f_time"]) == (201, "10:00:00")


async def test_the_check_refuses_a_link_in_a_row_that_a_create_refuses(world: World) -> None:
    rows = [{"must": "r"}, {"must": "s", "f_link": str(uuid.uuid4())}]
    refused = await world.request("POST", URL, json={"must": "x", "f_table": rows})
    with pytest.raises(errors.ValidationError) as raised:
        await world.check(f_table=rows)
    assert refused.status_code == 400, refused.text
    assert [e["field"] for e in refused.json()["errors"]] == ["f_table[1].f_link"]
    assert [e["field"] for e in raised.value.field_errors] == ["f_table[1].f_link"]
    checked = await world.check(f_table=rows[:1])
    assert (checked["f_table"][0]["must"], checked["f_table"][0]["mood"]) == ("r", "calm")


async def test_a_tenants_change_to_a_row_field_reaches_the_grid(world: World) -> None:
    async def columns() -> dict[str, dict[str, Any]]:
        response = await world.request("GET", f"/api/v1/meta/{SHEET}")
        assert response.status_code == 200, response.text
        fields = {field["name"]: field for field in response.json()["fields"]}
        return {column["name"]: column for column in fields["f_table"]["options"]["fields"]}

    before = await columns()
    assert (before["f_data"]["required"], before["mood"]["default"]) == (False, "calm")
    for payload in (
        {"field": "f_data", "property": "required", "value": True},
        {"field": "mood", "property": "default", "value": "bright"},
    ):
        await world.admin.execute(
            "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
            " VALUES ($1, $2, 'property_override', $3::jsonb)",
            world.tenant_id,
            ROW,
            json.dumps(payload),
        )
    after = await columns()
    assert (after["f_data"]["required"], after["mood"]["default"]) == (True, "bright")
    refused = await world.request("POST", URL, json={"must": "x", "f_table": [{"must": "r"}]})
    assert [e["field"] for e in refused.json()["errors"]] == ["f_table[0].f_data"]


async def test_a_modules_change_to_a_row_field_reaches_the_grid(world: World) -> None:
    """The grid shows what the API stores and asks for (#538)."""
    await world.admin.execute("ALTER TABLE t449.sheet_row ADD COLUMN lot text")
    patch = {
        "add_fields": [{"name": "lot", "type": "data", "label": "Lot", "default": "A"}],
        "modify_fields": [{"name": "f_data", "required": True}],
    }
    await world.admin.execute(
        "INSERT INTO meta.patch (module, target, kind, payload)"
        " VALUES ('core', $1, 'entity_patch', $2::jsonb)",
        ROW,
        json.dumps(patch),
    )
    try:
        served = (await world.request("GET", f"/api/v1/meta/{SHEET}")).json()["fields"]
        fields = {field["name"]: field for field in served}
        columns = {column["name"]: column for column in fields["f_table"]["options"]["fields"]}
        assert columns["f_data"]["required"] is True
        assert (columns["lot"]["label"], columns["lot"]["default"]) == ("Lot", "A")
        refused = await world.request("POST", URL, json={"must": "x", "f_table": [{"must": "r"}]})
        assert [e["field"] for e in refused.json()["errors"]] == ["f_table[0].f_data"]
        document = await world.create(f_table=[{"must": "r", "f_data": "d"}])
        assert document["f_table"][0]["lot"] == "A"
    finally:
        await world.admin.execute("DELETE FROM meta.patch WHERE target = $1", ROW)


async def test_a_required_table_cannot_be_emptied(world: World) -> None:
    await world.admin.execute(
        "UPDATE meta.field SET required = TRUE WHERE entity_key = $1 AND fieldname = 'f_table'",
        SHEET,
    )
    invalidate_all_cached()
    document = await world.create(f_table=[{"must": "r"}])
    refused = await world.patch(document, f_table=None)
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"] == "Must not be empty: f_table."
    assert [error["field"] for error in refused.json()["errors"]] == ["f_table"]
    stored = await world.request("GET", f"{URL}/{document['id']}")
    assert stored.json()["f_table"] == document["f_table"]


async def test_the_refusal_is_in_the_language_of_the_reader(world: World) -> None:
    document = await world.create()
    refused = await world.request(
        "PATCH",
        f"{URL}/{document['id']}",
        json={"version": document["version"], "must": None},
        headers={"Accept-Language": "hu"},
    )
    assert refused.json()["detail"] == "Nem lehet üres: Must have."


async def test_the_link_and_the_kind_of_a_dynamic_link(world: World) -> None:
    """Together or the link alone; the kind of a link that stays is needed."""
    other = await world.create()
    linked = {"target_kind": SHEET, "f_dynamic_link": other["id"]}
    document = await world.create(**linked, f_table=[{"must": "r", **linked}])
    refused = await world.patch(document, target_kind=None)
    assert refused.status_code == 400, refused.text
    assert refused.json()["errors"][0]["field"] == "target_kind"
    neither = {"target_kind": None, "f_dynamic_link": None}
    emptied = await world.patched(
        document, **neither, f_table=[{"id": document["f_table"][0]["id"], **neither}]
    )
    for values in (emptied, emptied["f_table"][0]):
        assert (values["target_kind"], values["f_dynamic_link"]) == (None, None)


async def test_who_may_not_write_a_field_may_not_empty_it(world: World) -> None:
    document = await world.create(secret="s", f_table=[{"must": "r", "secret": "s"}])
    clerk = world.app("Clerk")
    row = {"id": document["f_table"][0]["id"]}
    for values, field in (
        ({"secret": None}, "secret"),
        ({"f_table": [{**row, "secret": None}]}, "f_table[0].secret"),
    ):
        refused = await world.patch(document, app=clerk, **values)
        assert refused.status_code == 400, refused.text
        assert [entry["field"] for entry in refused.json()["errors"]] == [field]
    stored = await world.request("GET", f"{URL}/{document['id']}")
    assert stored.json() == document


async def test_a_restricted_link_cannot_be_emptied(world: World) -> None:
    """Without it the document would leave the records of the one who empties it."""
    other = await world.create()
    document = await world.create(f_link=other["id"], c_link=other["id"])
    await world.restrict(other, document)
    refused = await world.patch(document, f_link=None)
    assert refused.status_code == 403, refused.text
    assert "f_link" in refused.json()["detail"]


async def test_a_submitted_document_stays_protected(world: World) -> None:
    draft = await world.create(f_data="x", late="x")
    submitted = await world.request(
        "POST", f"{URL}/{draft['id']}/actions/submit", json={"version": draft["version"]}
    )
    assert submitted.status_code == 200, submitted.text
    document = submitted.json()
    refused = await world.patch(document, f_data=None)
    assert refused.status_code == 400, refused.text
    assert (await world.patched(document, late=None))["late"] is None


async def test_a_list_on_a_submitted_document_counts_as_unchanged(world: World) -> None:
    """The write binds an unchanged list as an array; that is no change of a frozen field."""
    draft = await world.create(f_multi_select=["Open", "Closed"], late="x")
    submitted = await world.request(
        "POST", f"{URL}/{draft['id']}/actions/submit", json={"version": draft["version"]}
    )
    saved = await world.patched(submitted.json(), late="y")
    assert (saved["late"], saved["f_multi_select"]) == ("y", ["Open", "Closed"])
    for changed in (["Open"], ["Closed", "Open"], None):
        refused = await world.patch(saved, f_multi_select=changed)
        assert refused.status_code == 400, refused.text


async def test_audit_trail_and_event_show_the_change_to_empty(world: World) -> None:
    file_id = await world.file("f_attachment")
    document = await world.create(
        f_date="2026-03-01", c_data="x", f_attachment=[file_id], f_table=[{"must": "r"}]
    )
    await world.patched(document, f_date=None, c_data=None, f_attachment=None, f_table=None)
    event = await world.admin.fetchval(
        "SELECT payload FROM events.outbox WHERE tenant_id = $1 AND event_type = $2",
        world.tenant_id,
        f"{SHEET}.updated",
    )
    values = json.loads(event)["values"]
    assert values == {"f_date": None, "c_data": None, "f_attachment": [], "f_table": []}
    timeline = await world.request("GET", f"{URL}/{document['id']}/timeline")
    assert timeline.status_code == 200, timeline.text
    changes = {
        change["field"]: (change.get("old"), change.get("new"))
        for item in timeline.json()["items"]
        if item.get("action") == "update"
        for change in item.get("changes", [])
    }
    assert changes["f_date"] == ("2026-03-01", None)
    assert changes["c_data"] == ("x", None)


async def test_a_hook_tells_emptied_from_not_sent_and_may_fill_it(world: World) -> None:
    seen: list[frozenset[str]] = []

    async def fill(doc: Any, ctx: Any) -> None:
        seen.append(ctx.emptied_fields)
        if "f_decimal" in ctx.emptied_fields:
            assert doc["f_decimal"] is None
            doc["f_decimal"] = "2.5"
        if doc.get("stage") is None:
            doc["stage"] = "Closed"

    app = world.app(hooks={"before_insert": fill, "before_update": fill})
    document = await world.create(f_decimal="9", f_date="2026-03-01")
    saved = await world.patch(document, app=app, f_decimal=None, stage=None, f_data="x")
    assert saved.status_code == 200, saved.text
    after = saved.json()
    assert (after["f_decimal"], after["stage"]) == ("2.5", "Closed")
    event = await world.admin.fetchval(
        "SELECT payload FROM events.outbox WHERE tenant_id = $1 AND event_type = $2",
        world.tenant_id,
        f"{SHEET}.updated",
    )
    assert json.loads(event)["values"] == {"f_decimal": "2.5", "stage": "Closed", "f_data": "x"}
    untouched = await world.patch(after, app=app, f_data="y")
    assert untouched.json()["f_decimal"] == "2.5"
    made = await world.request("POST", URL, app=app, json={"must": "x", "f_decimal": None})
    assert made.json()["f_decimal"] == "2.5"
    assert seen == [{"f_decimal", "stage"}, set(), {"f_decimal"}]
