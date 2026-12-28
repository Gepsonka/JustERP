"""What works with an entity made in the app, and what says that it cannot yet (#564, #566).

Nothing may fail with a server error only because the entity has no table of its own.
"""

from __future__ import annotations

import io
import json
import os
import uuid
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_api.resource.attachments import attachment_store
from erp_api.resource.read import read_documents
from erp_cli.metadata import _compile_tenant
from erp_core.controllers import ControllerRegistry
from erp_core.db import close_pool, engine_transaction_for_job
from erp_core.hooks import HookRegistry
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.metadata.customizations import refresh_orphan_flags
from erp_core.permissions import RIGHTS
from erp_core.registries import EngineRegistries
from erp_core.sdk import EngineHandle, forget_copies, lock_records
from erp_core.storage import S3Settings
from erp_worker.attachments import _resolve_parent_table
from isolation_kit import Company, drop_companies, make_company
from made_entities import DEFINITIONS, VEHICLE, apply, changed, make_vehicles, with_field

pytestmark = pytest.mark.db

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
KEY = "custom.Vehicle"
VEHICLES = f"/api/v1/resource/{KEY}"
MODULES = (
    "compliance",
    "config_as_code",
    "crm",
    "import_export",
    "labels",
    "notifications",
    "printing",
    "reporting",
    "webhooks",
)


@pytest_asyncio.fixture
async def admin() -> AsyncIterator[asyncpg.Connection]:
    connection = await asyncpg.connect(ADMIN_DSN)
    try:
        yield connection
    finally:
        await connection.close()
        await close_pool()


@pytest_asyncio.fixture
async def company(admin: asyncpg.Connection) -> AsyncIterator[Company]:
    made = await make_company(admin, "places", MODULES)
    try:
        await make_vehicles(made)
        yield made
    finally:
        await drop_companies(admin, [made])


async def test_the_menu_lists_it_in_a_section_of_its_own(company: Company) -> None:
    menu = await company.ok("GET", "/api/v1/meta/navigation", headers={"Accept-Language": "hu"})
    entry = next(item for item in menu["navigation"] if KEY in item["path"])
    assert (entry["section"], entry["label"]) == ("Saját nyilvántartások", "Vehicle")
    assert "custom.Trip" not in json.dumps(menu)


async def test_rights_are_shown_and_narrowed_in_the_matrix(company: Company) -> None:
    grant = [{"role": "Director", "rights": ["read", "write"]}]
    await apply(company, changed(VEHICLE, label="Car"), grant)
    matrix = await company.ok("GET", "/api/v1/access/matrix", params={"entity": KEY})
    cell = next(c for c in matrix["cells"] if c["role"] == "Director")
    assert {right for right, held in cell["effective"].items() if held} == {"read", "write"}
    cells = "/api/v1/access/matrix/cells"
    body = {"entity": KEY, "role": "Director", "rights": {**cell["effective"], "write": False}}
    await company.ok("PUT", cells, json=body)
    matrix = await company.ok("GET", "/api/v1/access/matrix", params={"entity": KEY})
    cell = next(c for c in matrix["cells"] if c["role"] == "Director")
    assert cell["effective"]["write"] is False
    more = {**body, "rights": {**cell["effective"], "delete": True}}
    assert (await company.send("PUT", cells, json=more)).status_code == 400


async def test_an_upgrade_does_not_take_its_rights_for_left_over(
    company: Company, admin: asyncpg.Connection
) -> None:
    await apply(company, changed(VEHICLE, label="Car"), [{"role": "Director", "rights": ["read"]}])
    await company.ok("PUT", f"{DEFINITIONS}/access", json={"roles": ["Director"]})
    rights = dict.fromkeys(RIGHTS, False)
    body = {"entity": KEY, "role": "Director", "rights": rights}
    await company.ok("PUT", "/api/v1/access/matrix/cells", json=body)
    async with admin.transaction():
        await refresh_orphan_flags(admin)
    flags = await admin.fetch(
        "SELECT target, is_orphaned FROM meta.customization WHERE tenant_id = $1", company.tenant_id
    )
    assert {(row["target"], row["is_orphaned"]) for row in flags} == {
        ("custom.entities", False),
        (KEY, False),
    }


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("POST", "custom-fields", {"name": "extra", "type": "data", "label": "Extra"}),
        ("GET", "custom-fields/title/values", None),
        ("POST", "custom-fields/title/clear-values", {"records": 1}),
        ("POST", "view-patches", {"view": "form", "operations": [{"op": "hide"}]}),
        ("POST", "property-overrides", {"field": "title", "property": "label", "value": "T"}),
        ("PUT", "workflow", {"states": [], "transitions": []}),
    ],
)
async def test_it_is_changed_in_its_definition(
    company: Company, method: str, path: str, body: Any
) -> None:
    """The entity, and the one of its rows: shipped row types do take custom fields."""
    for key in (KEY, "custom.Trip"):
        answer = await company.send(method, f"/api/v1/meta/{key}/{path}", json=body)
        assert answer.status_code == 400, answer.text
        assert "Change its definition" in answer.json()["detail"]


async def test_a_shipped_entity_links_to_it(company: Company) -> None:
    van = await company.create(KEY, {"title": "Van"})
    fields = "/api/v1/meta/crm.Customer/custom-fields"
    field = {"name": "vehicle", "type": "link", "label": "Vehicle", "in_filter": True}
    for wrong in (field, {**field, "target": "custom.Nothing"}, {**field, "target": "custom.Trip"}):
        assert (await company.send("POST", fields, json=wrong)).status_code == 400
    made = await company.ok("POST", fields, json={**field, "target": KEY})
    assert made["target"] == KEY
    group = await company.create("crm.Customer", {"customer_name": "Zed", "vehicle": van["id"]})
    where = json.dumps({"field": "vehicle", "op": "=", "value": van["id"]})
    found = await company.ok("GET", "/api/v1/resource/crm.Customer", params={"filters": where})
    assert [item["id"] for item in found["items"]] == [group["id"]]
    wrong_link = {"version": group["version"], "vehicle": str(uuid.uuid4())}
    path = f"/api/v1/resource/crm.Customer/{group['id']}"
    assert (await company.send("PATCH", path, json=wrong_link)).status_code == 400
    # No foreign key guards it, the engine does.
    refused = await company.send(
        "DELETE", f"{VEHICLES}/{van['id']}", json={"version": van["version"]}
    )
    assert refused.status_code == 409


async def test_records_stay_usable_without_the_module_they_link_to(
    company: Company, admin: asyncpg.Connection
) -> None:
    customer = await company.create("crm.Customer", {"customer_name": "Zed"})
    field = {"name": "customer", "type": "link", "label": "Customer", "target": "crm.Customer"}
    await apply(company, with_field(VEHICLE, **field))
    van = await company.create(KEY, {"title": "Van", "customer": customer["id"]})
    await admin.execute(
        "UPDATE meta.tenant_module SET state = 'disabled' WHERE tenant_id = $1 AND module = 'crm'",
        company.tenant_id,
    )
    invalidate_all_cached()
    assert (await company.ok("GET", f"/api/v1/meta/{KEY}"))["label"] == "Vehicle"
    assert len((await company.ok("GET", VEHICLES))["items"]) == 1
    path = f"{VEHICLES}/{van['id']}"
    changed_van = await company.ok("PATCH", path, json={"version": van["version"], "seats": 3})
    assert changed_van["customer"] == customer["id"]


async def test_the_check_before_an_upgrade_compiles_them(company: Company) -> None:
    await company.ok("PUT", f"{DEFINITIONS}/access", json={"roles": ["Director"]})
    tenant: Any = {"id": company.tenant_id, "slug": "places"}
    failures, _ = await _compile_tenant(ADMIN_DSN, tenant, [])
    assert failures == []


async def test_a_link_field_does_not_bring_back_links_to_something_else(company: Company) -> None:
    fields = "/api/v1/meta/crm.Customer/custom-fields"
    field = {"name": "vehicle", "type": "link", "label": "Vehicle", "target": KEY}
    van = await company.create(KEY, {"title": "Van"})
    await company.ok("POST", fields, json=field)
    await company.create("crm.Customer", {"customer_name": "Zed", "vehicle": van["id"]})
    await company.ok("DELETE", f"{fields}/vehicle")
    again = await company.send("POST", fields, json={**field, "target": "core.Company"})
    assert again.status_code == 400


async def test_many_documents_are_read_together(
    company: Company, admin: asyncpg.Connection
) -> None:
    made = [
        await company.create(KEY, {"title": f"V{number}", "trips": [{"place": f"P{number}"}]})
        for number in range(3)
    ]
    pool = await asyncpg.create_pool(ADMIN_DSN, min_size=1, max_size=1, statement_cache_size=0)
    try:
        async with engine_transaction_for_job(tenant_id=company.tenant_id, pool=pool) as tx:
            engine = EngineHandle(
                tx=tx,
                tenant_id=company.tenant_id,
                registries=EngineRegistries(controllers=ControllerRegistry(), hooks=HookRegistry()),
                user_id=company.user_id,
                roles=("Tenant Admin",),
            )
            wanted = [UUID(item["id"]) for item in reversed(made)]
            pages = [page async for page in read_documents(engine, KEY, wanted)]
    finally:
        await pool.close()
    documents = [document for page in pages for document in page]
    assert [document["title"] for document in documents] == ["V2", "V1", "V0"]
    assert [document["trips"][0]["place"] for document in documents] == ["P2", "P1", "P0"]


class _Storage:
    """An S3 client that signs, and has every file that was asked for."""

    def generate_presigned_url(self, operation: str, **_: Any) -> str:
        return f"https://files.test/{operation}"

    def head_object(self, **_: Any) -> dict[str, Any]:
        return {"ContentLength": 5}

    def get_object(self, **_: Any) -> dict[str, Any]:
        return {"Body": io.BytesIO(b"hello")}


async def test_an_erased_record_goes_from_the_stored_answers(company: Company) -> None:
    """Also when only a row was erased, and rows of the same kind are in two entities."""
    lorry = changed(VEHICLE, entity="Lorry", label="Lorry", naming={"series": "LOR-.####"})
    await apply(company, lorry)
    trips = [{"place": "Győr"}]
    answers = {}
    for name, key in (("van", KEY), ("bus", KEY), ("lorry", "custom.Lorry")):
        request = {
            "headers": {"Idempotency-Key": uuid.uuid4().hex},
            "json": {"title": name, "trips": trips},
        }
        made = await company.ok("POST", f"/api/v1/resource/{key}", **request)
        answers[name] = (key, request, made)

    async def erase(records: dict[str, list[UUID]]) -> None:
        async with engine_transaction_for_job(tenant_id=company.tenant_id) as tx:
            await lock_records(tx.connection, tenant_id=company.tenant_id, records=records)
            await forget_copies(tx.connection, tenant_id=company.tenant_id, records=records)

    async def repeated(name: str) -> int:
        key, request, _ = answers[name]
        return (await company.send("POST", f"/api/v1/resource/{key}", **request)).status_code

    assert [await repeated(name) for name in answers] == [201, 201, 201]
    await erase({"custom.Trip": [UUID(answers["lorry"][2]["trips"][0]["id"])]})
    assert [await repeated(name) for name in answers] == [201, 201, 410]
    await erase({KEY: [UUID(answers["van"][2]["id"])]})
    assert [await repeated(name) for name in answers] == [410, 201, 410]


async def test_files_and_the_history_of_a_record(company: Company) -> None:
    settings = S3Settings(
        endpoint_url="https://files.test", access_key="a", secret_key="b", bucket="c"
    )
    company.app.dependency_overrides[attachment_store] = lambda: (_Storage(), settings)
    van = await company.create(KEY, {"title": "Van"})
    record = f"{VEHICLES}/{van['id']}"
    file = {"filename": "a.pdf", "size": 5, "content_type": "application/pdf"}
    upload = await company.ok("POST", f"{record}/attachments/uploads", json=file)
    await company.ok("POST", f"{VEHICLES}/attachments/{upload['id']}/finalize", json={})
    listed = await company.ok("GET", f"{record}/attachments")
    assert [item["filename"] for item in listed["items"]] == ["a.pdf"]

    await company.ok("PATCH", record, json={"version": van["version"], "title": "Bus"})
    history = json.dumps(await company.ok("GET", f"{record}/timeline"))
    assert '"Bus"' in history
    assert "text_1" not in history


async def test_the_clean_up_of_files_finds_the_record(
    company: Company, admin: asyncpg.Connection
) -> None:
    assert await _resolve_parent_table(admin, company.tenant_id, KEY) == ("core", "record")
    assert await _resolve_parent_table(admin, company.tenant_id, "custom.Gone") is None


async def test_a_service_account_gets_a_scope_on_it(company: Company) -> None:
    types = await company.ok("GET", "/api/v1/access/service-accounts/record-types")
    item = next(item for item in types["items"] if item["entity"] == KEY)
    assert {"read", "write", "submit"} <= set(item["actions"])
    assert item["field_levels"] == [1]
    assert "core.Company" in item["links"]


_COLUMNS = {
    "fields": ["title", "price"],
    "limit": 50,
    "filters": {"field": "title", "op": "=", "value": "Van"},
}
_GROUPS = {"fields": ["title"], "group_by": "kind", "measure": "count", "limit": 50}
_M = "/api/v1/m"

#: Method, path, request, and what comes back.
_ELSEWHERE: list[tuple[str, str, dict[str, Any], int]] = [
    ("POST", f"{_M}/reporting/run/builder", {"json": {"entity": KEY, "definition": _COLUMNS}}, 200),
    ("POST", f"{_M}/reporting/run/builder", {"json": {"entity": KEY, "definition": _GROUPS}}, 200),
    (
        "POST",
        f"{_M}/reporting/reports/validate",
        {"json": {"kind": "builder", "entity_key": KEY, "definition": _COLUMNS}},
        200,
    ),
    ("GET", f"{_M}/printing/formats/fields", {"params": {"entity": KEY}}, 200),
    ("GET", f"{_M}/printing/formats/choices", {"params": {"entity": KEY}}, 200),
    (
        "POST",
        f"{_M}/printing/formats",
        {"json": {"title": "F", "entity": KEY, "template": "<p>{{ doc.title }}</p>"}},
        201,
    ),
    (
        "POST",
        f"{_M}/printing/lists/render",
        {"json": {"entity": KEY, "columns": ["title"]}},
        202,
    ),
    ("GET", f"{_M}/labels/entities", {}, 200),
    ("GET", f"{_M}/labels/fields", {"params": {"entity": KEY}}, 404),
    ("POST", f"{_M}/import_export/export/{KEY}", {"json": {"format": "csv"}}, 201),
    ("POST", f"{_M}/compliance/exports", {"json": {"kind": "full"}}, 201),
    (
        "POST",
        f"{_M}/compliance/exports",
        {"json": {"kind": "subject", "entity": KEY, "document_id": "{id}"}},
        400,
    ),
    (
        "POST",
        f"{_M}/compliance/anonymizations/preview",
        {"json": {"kind": "document", "entity": KEY, "document_id": "{id}"}},
        400,
    ),
    ("GET", f"{_M}/webhooks/event-types", {}, 200),
    ("GET", f"{_M}/config_as_code/export", {}, 200),
    ("GET", f"/api/v1/settings/{KEY}", {}, 400),
    ("GET", f"/api/v1/meta/{KEY}/workflow", {}, 200),
    ("GET", f"/api/v1/meta/{KEY}/customizations", {}, 200),
    ("GET", f"/api/v1/meta/{KEY}/orphans", {}, 200),
    ("GET", f"/api/v1/meta/{KEY}/views/list", {}, 200),
    ("GET", f"/api/v1/meta/{KEY}/views/list/preferences", {}, 200),
    ("GET", "/api/v1/openapi.json", {}, 200),
]


async def test_no_other_place_fails_on_it(company: Company) -> None:
    van = await company.create(KEY, {"title": "Van", "price": "2.5", "kind": "Van"})
    other = {}
    for method, url, request, status in _ELSEWHERE:
        filled = json.loads(json.dumps(request).replace("{id}", van["id"]))
        response = await company.send(method, url, **filled)
        if response.status_code != status:
            other[f"{method} {url} {filled}"] = (response.status_code, response.text[:400])
    assert not other


async def test_rows_of_a_file_become_records(company: Company) -> None:
    api = f"{_M}/import_export/import/{KEY}"
    file = {"file": ("a.csv", b"Title,Plate\nVan,P-1\nCar,P-1\n", "text/csv")}
    job = (await company.ok("POST", api, files=file))["job"]
    mapping = {"Title": "title", "Plate": "plate"}
    done = await company.ok("POST", f"{api}/{job['id']}/run", json={"column_mapping": mapping})
    listed = await company.ok("GET", VEHICLES)
    assert [item["title"] for item in listed["items"]] == ["Van"], done


async def test_a_file_keeps_its_amounts_and_dates(company: Company) -> None:
    """They are read as for a shipped entity (#546), and stored so that filters find them."""
    api, person = f"{_M}/import_export/import/{KEY}", {"accept-language": "hu"}
    text = (
        "Title;Price;Seats;Bought;Seen\n"
        "Van;1234,56;1.000;2026. 04. 03.;2026. 04. 03. 14:30\n"
        "Car;0,5;4;2026. 12. 31.;2026. 12. 31. 8:05\n"
    )
    file = {"file": ("a.csv", text.encode(), "text/csv")}
    preview = await company.ok("POST", api, files=file, headers=person)
    reading = preview["reading"]
    assert preview["validation"]["invalid"] == 0
    done = await company.ok(
        "POST",
        f"{api}/{preview['job']['id']}/run",
        json={
            "column_mapping": preview["suggested_mapping"],
            "decimal_sign": reading["decimal_sign"]["value"],
            "date_order": reading["date_order"]["value"],
        },
        headers=person,
    )
    assert done["summary"]["created"] == 2
    van = {
        "title": "Van",
        "price": "1234.56",
        "seats": 1000,
        "bought": "2026-04-03",
        "seen": "2026-04-03T14:30:00+00:00",
    }
    for field, op, value in (("price", "=", "1234.56"), ("bought", "<", "2026-05-01")):
        params = {"filters": json.dumps({"field": field, "op": op, "value": value})}
        [found] = (await company.ok("GET", VEHICLES, params=params))["items"]
        assert {name: found[name] for name in van} == van
