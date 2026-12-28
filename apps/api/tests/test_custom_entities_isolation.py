"""Two companies that call their own entity the same (#564, ADR 0016).

``custom.Vehicle`` is another thing in each company, and both keep its records in one
table. Company A sends company B's ids to every generic route, and the ids of its
own records of another entity, which are in that table as well. Each answer has to be
the one a made-up id gets, and nothing may have changed.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_core.custom_entities.applied import applied_entity
from erp_core.db import close_pool, engine_transaction_for_job
from erp_worker import custom_entities as jobs
from erp_worker.runner import DetachedContext
from isolation_kit import Company, drop_companies, make_company
from made_entities import DEFINITIONS, TRIP, VEHICLE, apply, changed, with_field

pytestmark = pytest.mark.db

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
VEHICLES = "/api/v1/resource/custom.Vehicle"
#: What B calls a vehicle: other fields, another numbering, a tree.
THEIR_VEHICLE: dict[str, Any] = {
    "entity": "Vehicle",
    "label": "Their ship",
    "attachments": True,
    "submittable": True,
    "title_field": "title",
    "naming": {"series": "SHIP-.####"},
    "tree": {"parent": "parent_vehicle"},
    "search_fields": ["title"],
    "fields": [
        {"name": "title", "type": "data", "label": "Name of ship", "unique": True},
        {"name": "plate", "type": "int", "label": "Port number", "in_filter": True},
        {"name": "parent_vehicle", "type": "link", "label": "Fleet", "target": "custom.Vehicle"},
        {"name": "captain", "type": "data", "label": "Captain", "in_filter": True},
    ],
}


@dataclass(frozen=True)
class World:
    """Both companies, and three records in one table."""

    a: Company
    b: Company
    admin: asyncpg.Connection
    own: dict[str, Any]
    theirs: dict[str, Any]
    #: A's, of another entity.
    boat: dict[str, Any]


@pytest_asyncio.fixture
async def world() -> AsyncIterator[World]:
    admin = await asyncpg.connect(ADMIN_DSN)
    companies: list[Company] = []
    try:
        a = await make_company(admin, "A", ["crm"])
        companies.append(a)
        b = await make_company(admin, "B", ["crm"], a.user_id)
        companies.append(b)
        await apply(a, TRIP)
        await apply(a, VEHICLE)
        await apply(a, changed(VEHICLE, entity="Boat", label="Boat", naming={"series": "B-.#"}))
        await apply(b, THEIR_VEHICLE)
        await apply(b, changed(TRIP, entity="OnlyTheirs", is_child=False))
        yield World(
            a,
            b,
            admin,
            own=await a.create("custom.Vehicle", {"title": "Mine", "plate": "A-1"}),
            theirs=await b.create(
                "custom.Vehicle", {"title": b.marker, "plate": 7, "captain": b.marker}
            ),
            boat=await a.create("custom.Boat", {"title": "Boat", "plate": "A-1"}),
        )
    finally:
        await drop_companies(admin, companies)
        await admin.close()
        await close_pool()


async def _stored(world: World) -> list[str]:
    rows = await world.admin.fetch(
        "SELECT * FROM core.record WHERE tenant_id = ANY($1::uuid[]) ORDER BY id",
        [world.a.tenant_id, world.b.tenant_id],
    )
    return [str(dict(row)) for row in rows]


def _requests(record_id: str) -> list[tuple[str, str, dict[str, Any]]]:
    """Every generic route that takes the id of a record."""
    one = f"{VEHICLES}/{record_id}"
    file = {"filename": "a.pdf", "size": 5, "content_type": "application/pdf"}
    share = {"entity_key": "custom.Vehicle", "document_id": record_id}
    item = {"id": record_id, "version": 1}
    return [
        ("GET", one, {}),
        *(
            ("GET", f"{one}/{part}", {})
            for part in (
                "children",
                "ancestors",
                "timeline",
                "comments",
                "mentionable",
                "attachments",
            )
        ),
        ("PATCH", one, {"json": {"version": 1, "title": "Taken"}}),
        ("DELETE", one, {"json": {"version": 1}}),
        ("POST", f"{one}/comments", {"json": {"body": "Hello"}}),
        ("POST", f"{one}/attachments/uploads", {"json": file}),
        *(
            ("POST", f"{one}/actions/{action}", {"json": {"version": 1}})
            for action in ("submit", "cancel", "amend")
        ),
        (
            "POST",
            f"{VEHICLES}/bulk",
            {"json": {"mode": "update", "items": [{**item, "title": "Taken"}]}},
        ),
        ("POST", VEHICLES, {"json": {"title": "Link", "replaces": record_id}}),
        ("POST", "/api/v1/shares", {"json": share}),
        ("GET", "/api/v1/shares", {"params": share}),
        ("GET", VEHICLES, {"params": {"filters": _where("id", record_id)}}),
        ("GET", VEHICLES, {"params": {"filters": _where("replaces", record_id)}}),
    ]


def _where(field: str, value: Any) -> str:
    return json.dumps({"field": field, "op": "=", "value": value})


@pytest.mark.parametrize("whose", ["theirs", "boat"])
async def test_a_record_of_another_company_or_entity_is_unknown(world: World, whose: str) -> None:
    foreign = {"theirs": world.theirs, "boat": world.boat}[whose]["id"]
    nobody = str(uuid.uuid4())
    before = await _stored(world)
    for (method, url, body), (_, same, made_up) in zip(
        _requests(foreign), _requests(nobody), strict=True
    ):
        answer = await world.a.send(method, url, **body)
        expected = await world.a.send(method, same, **made_up)
        assert answer.status_code < 500, (method, url, answer.text)
        assert answer.status_code == expected.status_code, (method, url, answer.text)
        assert answer.text.replace(foreign, "") == expected.text.replace(nobody, ""), (method, url)
        assert await _stored(world) == before, (method, url)


async def test_the_same_requests_work_for_a_record_of_its_own(world: World) -> None:
    """Otherwise the refusals above would prove nothing."""
    works = {}
    for method, url, body in _requests(world.own["id"]):
        if method == "GET":
            works[url] = (await world.a.send(method, url, **body)).status_code
    trees = {f"{VEHICLES}/{world.own['id']}/{part}" for part in ("children", "ancestors")}
    assert {url for url, status in works.items() if status != 200} <= {*trees, "/api/v1/shares"}
    edited = await world.a.send(
        "PATCH", f"{VEHICLES}/{world.own['id']}", json={"version": 1, "seats": 2}
    )
    assert edited.status_code == 200


async def test_every_list_shows_records_of_one_company_and_entity(world: World) -> None:
    for query in ({}, {"filters": _where("title", world.b.marker)}, {"order_by": "title"}):
        listed = await world.a.send("GET", VEHICLES, params=query)
        assert listed.status_code == 200
        assert world.b.marker not in listed.text
        assert "Boat" not in listed.text
    found = await world.a.ok("GET", f"{VEHICLES}/search", params={"q": world.b.marker[:6]})
    assert found["items"] == []
    count = {"group_by": "kind", "measure": "count"}
    groups = await world.a.ok("GET", f"{VEHICLES}/aggregate", params=count)
    assert [group["value"] for group in groups["groups"]] == [1]
    theirs = await world.b.ok("GET", VEHICLES)
    assert [item["title"] for item in theirs["items"]] == [world.b.marker]
    for field in ("captain", "parent_vehicle"):
        refused = await world.a.send("GET", VEHICLES, params={"filters": _where(field, "x")})
        assert refused.status_code == 400


async def test_each_company_has_its_own_definition(world: World) -> None:
    """In turns, so that whatever one company left in a cache would show in the other."""
    for _ in range(2):
        for company, label, series in (
            (world.a, "Vehicle", "VEH-"),
            (world.b, "Their ship", "SHIP-"),
        ):
            meta = await company.send("GET", "/api/v1/meta/custom.Vehicle")
            assert meta.json()["label"] == label
            fields = {field["name"] for field in meta.json()["fields"]}
            assert ("captain" in fields) is (company is world.b)
            made = await company.create("custom.Vehicle", {"title": company.unique()})
            assert made["name"].startswith(series)
            menu = (await company.send("GET", "/api/v1/meta/navigation")).text
            assert ("Their ship" in menu) is (company is world.b)
            assert ("OnlyTheirs" in menu) is (company is world.b)
            schema = (await company.send("GET", "/api/v1/openapi.json")).text
            assert '"/api/v1/resource/custom.Vehicle"' in schema
            assert ("captain" in schema) is (company is world.b)
            types = await company.ok("GET", "/api/v1/access/service-accounts/record-types")
            keys = {item["entity"] for item in types["items"]}
            assert "custom.Vehicle" in keys
            assert ("custom.OnlyTheirs" in keys) is (company is world.b)
    tags = {
        (await company.send("GET", "/api/v1/meta/custom.Vehicle")).headers["etag"]
        for company in (world.a, world.b)
    }
    assert len(tags) == 2


async def test_applying_in_one_company_changes_nothing_in_the_other(world: World) -> None:
    mine = await world.a.ok("GET", "/api/v1/meta/custom.Vehicle")
    held = await world.a.ok("GET", f"{DEFINITIONS}/custom.Vehicle")
    # Fails if a cache or the applied row is found by the key alone.
    await apply(world.b, with_field(THEIR_VEHICLE, name="draught", type="int", label="Draught"))
    assert await world.a.ok("GET", "/api/v1/meta/custom.Vehicle") == mine
    assert await world.a.ok("GET", f"{DEFINITIONS}/custom.Vehicle") == held
    versions = await world.a.ok("GET", f"{DEFINITIONS}/custom.Vehicle/versions")
    assert len(versions["items"]) == 1
    first = await world.a.ok("GET", f"{DEFINITIONS}/custom.Vehicle/versions/1")
    assert first["definition"] == held["definition"]
    assert (await world.a.send("POST", VEHICLES, json={"title": "x", "draught": 1})).is_error


async def test_unique_values_are_unique_in_one_company_and_entity(world: World) -> None:
    # "A-1" is taken by A's vehicle and by its boat, B's plates are numbers.
    again = await world.a.send("POST", VEHICLES, json={"title": "Two", "plate": "A-1"})
    assert again.status_code == 409, again.text
    # Unique in B, free in A.
    await world.a.create("custom.Vehicle", {"title": world.b.marker})
    twice = await world.b.send("POST", VEHICLES, json={"title": world.b.marker})
    assert twice.status_code == 409


async def test_rights_hold_for_one_company(world: World) -> None:
    grant = [{"role": "Director", "rights": ["read"]}]
    await apply(world.b, with_field(THEIR_VEHICLE, name="x_1", type="int", label="X"), grant)
    matrix = "/api/v1/access/matrix"
    theirs = await world.b.send("GET", matrix, params={"entity": "custom.Vehicle"})
    mine = await world.a.send("GET", matrix, params={"entity": "custom.Vehicle"})
    assert theirs.status_code == mine.status_code == 200
    held = {
        company.tag: {
            row["role"]
            for row in answer.json()["cells"]
            if row["effective"]["read"] and row["permlevel"] == 0
        }
        for company, answer in ((world.a, mine), (world.b, theirs))
    }
    assert "Director" in held["B"]
    assert "Director" not in held["A"]


async def test_the_fill_job_of_one_company_leaves_the_other_alone(world: World) -> None:
    pool = await asyncpg.create_pool(ADMIN_DSN, min_size=1, max_size=2, statement_cache_size=0)
    try:
        async with engine_transaction_for_job(tenant_id=world.b.tenant_id, pool=pool) as tx:
            theirs = await applied_entity(
                tx.connection, tenant_id=world.b.tenant_id, key="custom.Vehicle"
            )
        assert theirs is not None
        await world.admin.execute(
            "UPDATE core.record SET text_1 = NULL WHERE tenant_id = $1", world.b.tenant_id
        )
        await world.admin.execute(
            "UPDATE meta.custom_entity_copy SET is_complete = false WHERE tenant_id = $1",
            world.b.tenant_id,
        )
        before = await _stored(world)
        ctx = DetachedContext(tenant_id=world.a.tenant_id, event_id=None, engine_pool=pool)
        await jobs.fill_record_copies(ctx, str(theirs.id), str(UUID(int=0)))
        assert await _stored(world) == before
        assert not await world.admin.fetchval(
            "SELECT bool_or(is_complete) FROM meta.custom_entity_copy WHERE tenant_id = $1",
            world.b.tenant_id,
        )
    finally:
        await pool.close()


async def test_an_event_says_whose_record_it_is(world: World) -> None:
    rows = await world.admin.fetch(
        "SELECT tenant_id, document_id FROM events.outbox WHERE entity_key = 'custom.Vehicle'"
        " AND document_id = ANY($1::uuid[])",
        [UUID(world.own["id"]), UUID(world.theirs["id"])],
    )
    owners = {str(row["document_id"]): row["tenant_id"] for row in rows}
    assert owners == {
        world.own["id"]: world.a.tenant_id,
        world.theirs["id"]: world.b.tenant_id,
    }


async def test_a_stored_answer_belongs_to_one_company(world: World) -> None:
    key = {"Idempotency-Key": str(uuid.uuid4())}
    mine = await world.a.ok("POST", VEHICLES, json={"title": "Once"}, headers=key)
    theirs = await world.b.ok("POST", VEHICLES, json={"title": "Once"}, headers=key)
    assert mine["id"] != theirs["id"]
    assert "captain" in theirs
    assert "captain" not in mine
