"""Entities made in the app, from the draft to the records (#564, ADR 0016)."""

from __future__ import annotations

import json
import os
import time
from collections.abc import AsyncIterator
from functools import partial
from typing import Any

import asyncpg
import pytest
import pytest_asyncio
from erp_core.db import close_pool
from erp_core.deps import RequestContext
from isolation_kit import Company, app_as, drop_companies, make_company
from made_entities import DEFINITIONS, TRIP, VEHICLE, apply, make_vehicles, with_field

pytestmark = pytest.mark.db

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
VEHICLES = "/api/v1/resource/custom.Vehicle"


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
    made = await make_company(admin, "made", ["crm"])
    try:
        yield made
    finally:
        await drop_companies(admin, [made])


async def test_from_draft_to_record(company: Company) -> None:
    await make_vehicles(company)
    first = await company.create(
        "custom.Vehicle",
        {
            "title": "Blue van",
            "plate": "AB-1",
            "kind": "Van",
            "price": "1200.50",
            "seats": 3,
            "bought": "2026-01-02",
            "seen": "2026-01-02T08:00:00Z",
            "electric": True,
            "remarks": "Scratch on the left",
            "secret": "key 7",
            "trips": [{"place": "Pécs", "km": 200}, {"place": "Győr", "km": 120}],
        },
    )
    assert first["name"] == "VEH-0001"
    assert first["price"] == "1200.50"
    read = await company.ok("GET", f"{VEHICLES}/{first['id']}")
    assert read["seats"] == 3
    assert read["secret"] == "key 7"
    assert not {"text_1", "entity_id", "custom"} & read.keys()


async def _van(company: Company, **values: Any) -> dict[str, Any]:
    return await company.create("custom.Vehicle", {"title": "Van", **values})


async def _names(company: Company, **query: Any) -> list[str]:
    answer = await company.ok("GET", VEHICLES, params=query)
    return [item["title"] for item in answer["items"]]


def _where(field: str, op: str, value: Any) -> str:
    return json.dumps({"field": field, "op": op, "value": value})


async def test_lists_filter_sort_and_count(company: Company) -> None:
    await make_vehicles(company)
    await _van(company, title="A", kind="Car", price="9.5", seats=5, bought="2026-01-02")
    await _van(company, title="B", kind="Van", price="10", seats=2, bought="2026-03-02")
    await _van(company, title="C", kind="Van", price="100", electric=True)
    assert await _names(company, order_by="price") == ["A", "B", "C"]
    assert await _names(company, order_by="-price") == ["C", "B", "A"]
    assert await _names(company, filters=_where("kind", "=", "Van"), order_by="title") == ["B", "C"]
    assert await _names(company, filters=_where("price", ">", "9.9"), order_by="title") == [
        "B",
        "C",
    ]
    assert await _names(company, filters=_where("bought", "<", "2026-02-01")) == ["A"]
    # Without a copy: read from the record itself.
    assert await _names(company, filters=_where("seats", ">=", 5)) == ["A"]
    assert await _names(company, filters=_where("electric", "=", True)) == ["C"]


async def test_changing_a_record(company: Company) -> None:
    await make_vehicles(company)
    van = await _van(company, plate="X-1", price="5", trips=[{"place": "Pécs", "km": 1}])
    path = f"{VEHICLES}/{van['id']}"
    changed_van = await company.ok(
        "PATCH", path, json={"version": van["version"], "price": "7", "plate": None}
    )
    assert (changed_van["price"], changed_van["plate"]) == ("7", None)
    assert await _names(company, filters=_where("price", "=", "7")) == ["Van"]
    assert await _names(company, filters=_where("price", "=", "5")) == []
    stale = await company.send("PATCH", path, json={"version": van["version"], "price": "8"})
    assert stale.status_code == 409
    history = await company.ok("GET", f"{path}/timeline")
    assert "price" in json.dumps(history)
    assert "number_1" not in json.dumps(history)
    gone = await company.send("DELETE", path, json={"version": changed_van["version"]})
    assert gone.status_code == 204, gone.text
    assert await _names(company) == []


async def test_unique_values(company: Company) -> None:
    await make_vehicles(company)
    await _van(company, plate="AB-1")
    twice = await company.send("POST", VEHICLES, json={"title": "Other", "plate": "AB-1"})
    assert twice.status_code == 409, twice.text
    assert twice.json()["errors"][0]["field"] == "plate"
    await _van(company, plate=None)
    await _van(company, plate=None)


async def test_rows_belong_to_their_document(company: Company) -> None:
    await make_vehicles(company)
    van = await _van(company, trips=[{"place": "Pécs", "km": 1}, {"place": "Győr", "km": 2}])
    path = f"{VEHICLES}/{van['id']}"
    rows = (await company.ok("GET", path))["trips"]
    assert [row["place"] for row in rows] == ["Pécs", "Győr"]
    kept = {"id": rows[1]["id"], "place": "Sopron", "km": 3}
    await company.ok(
        "PATCH", path, json={"version": van["version"], "trips": [kept, {"place": "Eger"}]}
    )
    rows = (await company.ok("GET", path))["trips"]
    assert [(row["place"], row["km"]) for row in rows] == [("Sopron", 3), ("Eger", None)]
    refused = await company.send("POST", VEHICLES, json={"title": "T", "trips": [{"km": 1}]})
    assert refused.status_code == 400, refused.text


async def test_submit_cancel_amend(company: Company) -> None:
    await make_vehicles(company)
    van = await _van(company, plate="S-1", trips=[{"place": "Pécs", "km": 1}])
    submitted = await company.act("custom.Vehicle", van, "submit")
    path = f"{VEHICLES}/{van['id']}"
    locked = await company.send("PATCH", path, json={"version": submitted["version"], "price": "1"})
    assert locked.status_code in (400, 409), locked.text
    cancelled = await company.act("custom.Vehicle", submitted, "cancel")
    refused = await company.send(
        "POST", f"{path}/actions/amend", json={"version": cancelled["version"]}
    )
    assert refused.status_code == 409, refused.text  # the plate is unique
    assert refused.json()["errors"][0]["field"] == "plate"
    other = await _van(company, trips=[{"place": "Eger", "km": 9}])
    other = await company.act("custom.Vehicle", other, "submit")
    other = await company.act("custom.Vehicle", other, "cancel")
    amended = await company.act("custom.Vehicle", other, "amend")
    rows = (await company.ok("GET", f"{VEHICLES}/{amended['id']}"))["trips"]
    assert [(row["place"], row["km"]) for row in rows] == [("Eger", 9)]


FLEET: dict[str, Any] = {
    "entity": "Fleet",
    "label": "Fleet",
    "title_field": "title",
    "search_fields": ["title"],
    "tree": {"parent": "parent_fleet", "max_depth": 3},
    "fields": [
        {"name": "title", "type": "data", "label": "Title"},
        {"name": "parent_fleet", "type": "link", "label": "Parent", "target": "custom.Fleet"},
    ],
}


async def test_a_tree(company: Company) -> None:
    await apply(company, FLEET)
    make = partial(company.create, "custom.Fleet")
    top = await make({"title": "All"})
    middle = await make({"title": "Hungary", "parent_fleet": top["id"]})
    low = await make({"title": "Pécs", "parent_fleet": middle["id"]})
    fleets = "/api/v1/resource/custom.Fleet"
    children = await company.ok("GET", f"{fleets}/{top['id']}/children")
    assert [item["title"] for item in children["items"]] == ["Hungary"]
    ancestors = await company.ok("GET", f"{fleets}/{low['id']}/ancestors")
    assert "All" in json.dumps(ancestors)
    below = await company.ok(
        "GET", fleets, params={"filters": _where("parent_fleet", "descendant_of", top["id"])}
    )
    assert {item["title"] for item in below["items"]} >= {"Pécs"}
    circle = await company.send(
        "PATCH",
        f"{fleets}/{top['id']}",
        json={"version": top["version"], "parent_fleet": low["id"]},
    )
    assert circle.status_code == 400, circle.text
    assert circle.json()["errors"] == [
        {
            "field": "parent_fleet",
            "code": "tree_loop",
            "message": "A record cannot be below itself in the tree. Choose another one.",
        }
    ]
    deep = await company.send("POST", fleets, json={"title": "Low", "parent_fleet": low["id"]})
    assert deep.status_code == 400, deep.text
    used = await company.send("DELETE", f"{fleets}/{top['id']}", json={"version": top["version"]})
    assert used.status_code in (400, 409), used.text


async def test_search_and_aggregate(company: Company) -> None:
    await make_vehicles(company)
    await _van(company, title="Blue", kind="Van", price="1.5", remarks="slow engine")
    await _van(company, title="Red", kind="Van", price="2", seats=4, electric=False)
    await _van(company, title="Green", kind="Car", seats=2, electric=False)
    found = await company.ok("GET", f"{VEHICLES}/search", params={"q": "blu"})
    assert "Blue" in json.dumps(found)
    assert "Red" not in json.dumps(found)
    found = await company.ok("GET", f"{VEHICLES}/search", params={"q": "ENGINE"})
    assert "Blue" in json.dumps(found)
    groups = await company.ok(
        "GET",
        f"{VEHICLES}/aggregate",
        params={"group_by": "kind", "measure": "sum", "field": "price"},
    )
    assert "3.5" in json.dumps(groups)
    groups = await company.ok(
        "GET",
        f"{VEHICLES}/aggregate",
        params={"group_by": "electric", "measure": "sum", "field": "seats"},
    )
    assert "6" in json.dumps(groups)


async def test_links_to_shipped_and_own_records(company: Company) -> None:
    await make_vehicles(company)
    old = await _van(company, title="Old")
    new = await _van(company, title="New", replaces=old["id"])
    assert await _names(company, filters=_where("replaces", "=", old["id"])) == ["New"]
    wrong = await company.send(
        "POST", VEHICLES, json={"title": "X", "replaces": "018f0000-0000-7000-8000-000000000001"}
    )
    assert wrong.status_code == 400, wrong.text
    wrong = await company.send("POST", VEHICLES, json={"title": "X", "company": new["id"]})
    assert wrong.status_code == 400, wrong.text


async def test_comments_and_bulk(company: Company) -> None:
    await make_vehicles(company)
    van = await _van(company)
    path = f"{VEHICLES}/{van['id']}"
    await company.ok("POST", f"{path}/comments", json={"body": "Nice van"})
    assert "Nice van" in json.dumps(await company.ok("GET", f"{path}/comments"))
    assert "comment" in json.dumps(await company.ok("GET", f"{path}/timeline"))
    created = {"mode": "create", "items": [{"title": "1"}, {"title": "2"}]}
    await company.ok("POST", f"{VEHICLES}/bulk", json=created)
    edit = {"id": van["id"], "version": van["version"], "price": "3"}
    await company.ok("POST", f"{VEHICLES}/bulk", json={"mode": "update", "items": [edit]})
    assert await _names(company, order_by="title") == ["1", "2", "Van"]
    assert await _names(company, filters=_where("price", "=", "3")) == ["Van"]


async def test_a_long_text_does_not_fit_a_field_that_lists_use(company: Company) -> None:
    await make_vehicles(company)
    await _van(company, remarks="x" * 5000)
    refused = await company.send("POST", VEHICLES, json={"title": "x" * 501})
    assert refused.status_code == 400, refused.text
    assert refused.json()["errors"][0]["field"] == "title"


# ---------------------------------------------------------------------------
# Drafts, the check, versions
# ---------------------------------------------------------------------------
async def _draft(
    company: Company, definition: dict[str, Any], permissions: list[Any] | None = None
) -> dict[str, Any]:
    body = {"definition": definition, "permissions": permissions or []}
    draft: dict[str, Any] = await company.ok("POST", DEFINITIONS, json=body)
    return draft


async def _problems(
    company: Company, definition: dict[str, Any], permissions: list[Any] | None = None
) -> dict[str, str]:
    """What the check says of a draft, which is dropped again, by path."""
    draft = await _draft(company, definition, permissions)
    path = f"{DEFINITIONS}/{draft['key']}"
    checked = await company.ok("POST", f"{path}/check")
    refused = await company.send("POST", f"{path}/apply", json={"version": draft["version"]})
    assert checked["can_apply"] is (not checked["problems"])
    assert refused.status_code == (200 if checked["can_apply"] else 400), refused.text
    if not checked["can_apply"]:
        await company.ok("DELETE", path, params={"version": draft["version"]})
    return {".".join(map(str, item["path"])): item["message"] for item in checked["problems"]}


def _simple(**options: Any) -> dict[str, Any]:
    fields = [{"name": "title", "type": "data", "label": "Title"}]
    return {"entity": "Thing", "label": "Thing", "fields": fields, **options}


async def test_nobody_uses_an_entity_before_it_is_applied(company: Company) -> None:
    draft = await _draft(company, _simple())
    assert draft["is_draft"] is True
    assert draft["applied_version"] is None
    before = await company.send("GET", "/api/v1/resource/custom.Thing")
    assert before.status_code == 404
    checked = await company.ok("POST", f"{DEFINITIONS}/custom.Thing/check")
    assert checked["changes"] == [{"kind": "entity_added", "field": None, "options": []}]
    applied = await company.ok("POST", f"{DEFINITIONS}/custom.Thing/apply", json={"version": 1})
    assert (applied["is_draft"], applied["applied_version"]) == (False, 1)
    thing = await company.create("custom.Thing", {"title": "One"})
    assert thing["name"] == "THING_00001"
    again = await company.send(
        "POST", f"{DEFINITIONS}/custom.Thing/apply", json={"version": applied["version"]}
    )
    assert again.status_code == 409


async def test_two_people_do_not_overwrite_each_other(company: Company) -> None:
    draft = await _draft(company, _simple())
    path = f"{DEFINITIONS}/custom.Thing"
    body = {"definition": _simple(label="Mine"), "permissions": [], "version": draft["version"]}
    await company.ok("PUT", path, json=body)
    late = await company.send("PUT", path, json=body)
    assert late.status_code == 409
    assert late.json()["details"]["current_version"] == draft["version"] + 1
    stale = await company.send("POST", f"{path}/apply", json={"version": draft["version"]})
    assert stale.status_code == 409
    twice = await company.send(
        "POST", DEFINITIONS, json={"definition": _simple(), "permissions": []}
    )
    assert twice.status_code == 409


async def test_the_name_can_change_until_the_first_apply(company: Company) -> None:
    draft = await _draft(company, _simple())
    renamed = {"definition": _simple(entity="Item"), "permissions": [], "version": draft["version"]}
    draft = await company.ok("PUT", f"{DEFINITIONS}/custom.Thing", json=renamed)
    assert draft["key"] == "custom.Item"
    draft = await company.ok(
        "POST", f"{DEFINITIONS}/custom.Item/apply", json={"version": draft["version"]}
    )
    late = {"definition": _simple(), "permissions": [], "version": draft["version"]}
    refused = await company.send("PUT", f"{DEFINITIONS}/custom.Item", json=late)
    assert refused.status_code == 400, refused.text


@pytest.mark.parametrize(
    ("options", "path"),
    [
        ({"table": "crm.customer"}, "definition.table"),
        ({"module": "crm"}, "definition.module"),
        ({"checks": [{"name": "ck_a", "expression": "true"}]}, "definition.checks"),
        ({"ledger": {"dimensions": ["title"], "amounts": ["title"]}}, "definition.ledger"),
        ({"singleton": True}, "definition.singleton"),
        ({"title_field": "none"}, "definition.title_field"),
        ({"naming": {"series": "A-{none}-.##"}}, "definition.naming.series"),
        ({"naming": {"series": "A"}}, "definition.naming.series"),
        ({"tree": {"parent": "title"}}, "definition.tree.parent"),
        ({"is_child": True, "submittable": True}, "definition.submittable"),
        ({"unknown": 1}, "definition.unknown"),
    ],
)
async def test_what_an_entity_cannot_be(
    company: Company, options: dict[str, Any], path: str
) -> None:
    assert list(await _problems(company, _simple(**options))) == [path]


@pytest.mark.parametrize(
    ("field", "option"),
    [
        ({"name": "docstatus", "type": "int"}, "name"),
        ({"name": "entity_id", "type": "data"}, "name"),
        ({"name": "text_1", "type": "data"}, "name"),
        ({"name": "title", "type": "data"}, "name"),
        ({"name": "x", "type": "computed"}, "type"),
        ({"name": "x", "type": "data", "storage": "column"}, "storage"),
        ({"name": "x", "type": "link", "target": "crm.Nothing"}, "target"),
        ({"name": "x", "type": "link", "target": "sales.SalesOrder"}, "target"),
        ({"name": "x", "type": "table", "target": "crm.Customer"}, "target"),
        ({"name": "x", "type": "json", "unique": True}, "unique"),
        ({"name": "x", "type": "date", "default": "20261231"}, "default"),
        (
            {"name": "x", "type": "currency", "options": {"currency_field": "none"}},
            "",
        ),
    ],
)
async def test_what_a_field_cannot_be(company: Company, field: dict[str, Any], option: str) -> None:
    definition = _simple()
    definition["fields"].append({"label": "X", **field})
    path = f"definition.fields.1.{option}" if option else "definition"
    assert list(await _problems(company, definition)) == [path]


async def test_a_fourth_unique_field_is_refused_and_a_ninth_text_is_slow(company: Company) -> None:
    fields = [{"name": f"u{n}", "type": "data", "label": "U", "unique": True} for n in range(4)]
    assert list(await _problems(company, _simple(fields=fields))) == ["definition.fields.3.unique"]
    fields = [{"name": f"t{n}", "type": "data", "label": "T", "in_filter": True} for n in range(9)]
    await _draft(company, _simple(fields=fields))
    checked = await company.ok("POST", f"{DEFINITIONS}/custom.Thing/check")
    assert checked["can_apply"] is True
    assert [item["path"] for item in checked["remarks"]] == [["definition", "fields", 8]]


async def test_a_large_wrong_draft_gets_a_short_answer(company: Company) -> None:
    options = {f"wrong_{number}": 1 for number in range(9_000)}
    await _draft(company, _simple(**options))
    started = time.monotonic()
    answer = await company.send("POST", f"{DEFINITIONS}/custom.Thing/check")
    assert time.monotonic() - started < 2
    assert len(answer.json()["problems"]) == 51
    assert len(answer.content) < 10_000


async def test_what_cannot_be_stored_is_refused(company: Company) -> None:
    for label in ("a\x00b", "\ud800"):
        body = {"definition": _simple(label=label), "permissions": []}
        refused = await company.send(
            "POST",
            DEFINITIONS,
            content=json.dumps(body),
            headers={"content-type": "application/json"},
        )
        assert refused.status_code == 400, refused.text
    refused = await company.send(
        "POST", DEFINITIONS, json={"definition": {"entity": "lower"}, "permissions": []}
    )
    assert refused.status_code == 400


async def test_fields_and_texts_are_added_while_there_are_records(company: Company) -> None:
    await make_vehicles(company)
    old = await _van(company, price="5")
    more = with_field(VEHICLE, name="owner_name", type="data", label="Owner", in_filter=True)
    more["label"] = "Company vehicle"
    applied = await apply(company, more)
    assert applied["changes"] == [
        {"kind": "field_added", "field": "owner_name", "options": []},
        {"kind": "entity_changed", "field": None, "options": ["label"]},
    ]
    shown = await company.ok("GET", f"{VEHICLES}/{old['id']}")
    assert (shown["price"], shown["owner_name"]) == ("5", None)
    await _van(company, title="Hers", owner_name="Ann")
    assert await _names(company, filters=_where("owner_name", "=", "Ann")) == ["Hers"]


@pytest.mark.parametrize(
    ("change", "path"),
    [
        ({"name": "seats", "type": "data"}, "type"),
        ({"name": "seats", "required": True}, "required"),
        ({"name": "title", "unique": True}, "unique"),
        ({"name": "plate", "unique": False}, "unique"),
        ({"name": "kind", "options": {"choices": ["Car"]}}, "choices"),
        ({"name": "remarks", "options": {"max_length": 3}}, "max_length"),
        ({"name": "new_one", "type": "data", "label": "N", "required": True}, "required"),
    ],
)
async def test_what_records_would_not_survive_waits(
    company: Company, change: dict[str, Any], path: str
) -> None:
    await make_vehicles(company)
    # Without records everything can change.
    await apply(company, with_field(VEHICLE, **change))
    await apply(company, VEHICLE)
    await _van(company)
    body = {"definition": with_field(VEHICLE, **change), "permissions": []}
    key = f"{DEFINITIONS}/custom.Vehicle"
    version = (await company.ok("GET", key))["version"]
    draft = await company.ok("PUT", key, json={**body, "version": version})
    checked = await company.ok("POST", f"{key}/check")
    assert [item["path"][-1] for item in checked["problems"]] == [path]
    assert checked["records"] == 1
    refused = await company.send("POST", f"{key}/apply", json={"version": draft["version"]})
    assert refused.status_code == 400


async def test_an_older_version_is_applied_again(company: Company) -> None:
    await apply(company, _simple())
    applied = await apply(company, _simple(label="Other"))
    path = f"{DEFINITIONS}/custom.Thing"
    history = await company.ok("GET", f"{path}/versions")
    assert [item["version"] for item in history["items"]] == [2, 1]
    draft = await company.ok(
        "POST", f"{path}/restore", json={"version": applied["version"], "applied_version": 1}
    )
    assert draft["definition"]["label"] == "Thing"
    done = await company.ok("POST", f"{path}/apply", json={"version": draft["version"]})
    assert done["applied_version"] == 3
    # A draft can be dropped; the entity in use stays.
    draft = await company.ok(
        "PUT",
        path,
        json={"definition": _simple(label="No"), "permissions": [], "version": done["version"]},
    )
    await company.ok("DELETE", path, params={"version": draft["version"]})
    assert (await company.ok("GET", path))["definition"]["label"] == "Thing"


# ---------------------------------------------------------------------------
# Rights
# ---------------------------------------------------------------------------
def _as(company: Company, *roles: str) -> Company:
    """The same person with other roles."""
    context = RequestContext(
        user_id=str(company.user_id),
        tenant_id=str(company.tenant_id),
        roles=roles,
        platform_admin=False,
        principal_type="user",
        scopes=(),
    )
    return company.acting(app_as(context))


async def test_only_administrators_see_an_entity_until_roles_are_named(company: Company) -> None:
    clerk = _as(company, "Director")
    await apply(company, _simple())
    thing = await company.create("custom.Thing", {"title": "One"})
    path = f"/api/v1/resource/custom.Thing/{thing['id']}"
    assert (await clerk.send("GET", path)).status_code == 403
    assert (await clerk.send("GET", "/api/v1/resource/custom.Thing")).status_code == 403
    await apply(company, _simple(), [{"role": "Director", "rights": ["read"]}])
    assert (await clerk.ok("GET", path))["title"] == "One"
    refused = await clerk.send("PATCH", path, json={"version": 1, "title": "Two"})
    assert refused.status_code == 403
    await company.ok("PATCH", path, json={"version": 1, "title": "Two"})


async def test_field_levels(company: Company) -> None:
    clerk = _as(company, "Director")
    await apply(company, TRIP)
    await apply(company, VEHICLE, [{"role": "Director", "rights": ["read", "write"]}])
    van = await _van(company, secret="key 7")
    shown = await clerk.ok("GET", f"{VEHICLES}/{van['id']}")
    assert "key 7" not in json.dumps(shown)


async def test_who_may_make_entities(company: Company) -> None:
    clerk = _as(company, "Director")
    body = {"definition": _simple(), "permissions": []}
    for method, path in (("GET", ""), ("GET", "/schema"), ("POST", ""), ("GET", "/access")):
        kwargs = {"json": body} if method == "POST" else {}
        assert (await clerk.send(method, DEFINITIONS + path, **kwargs)).status_code == 403
    unknown = await company.send("PUT", f"{DEFINITIONS}/access", json={"roles": ["Nobody"]})
    assert unknown.status_code == 400
    await company.ok("PUT", f"{DEFINITIONS}/access", json={"roles": ["Director"]})
    assert await company.ok("GET", f"{DEFINITIONS}/access") == {"roles": ["Director"]}
    draft = await clerk.ok("POST", DEFINITIONS, json=body)
    applied = await clerk.ok(
        "POST", f"{DEFINITIONS}/custom.Thing/apply", json={"version": draft["version"]}
    )
    assert (await clerk.send("PUT", f"{DEFINITIONS}/access", json={"roles": []})).status_code == 403
    # Later on only an administrator decides who sees the records.
    draft = await clerk.ok(
        "PUT",
        f"{DEFINITIONS}/custom.Thing",
        json={
            "definition": _simple(),
            "permissions": [{"role": "Director", "rights": ["read"]}],
            "version": applied["version"],
        },
    )
    refused = await clerk.send(
        "POST", f"{DEFINITIONS}/custom.Thing/apply", json={"version": draft["version"]}
    )
    assert refused.status_code == 400, refused.text
    await company.ok(
        "POST", f"{DEFINITIONS}/custom.Thing/apply", json={"version": draft["version"]}
    )
    await company.ok("PUT", f"{DEFINITIONS}/access", json={"roles": []})
    assert (await clerk.send("GET", DEFINITIONS)).status_code == 403


@pytest.mark.parametrize(
    ("grant", "path"),
    [
        ({"role": "Nobody", "rights": ["read"]}, "permissions.0.role"),
        ({"role": "Director", "rights": ["fly"]}, "permissions.0.rights"),
        ({"role": "Director", "rights": []}, "permissions.0.rights"),
        ({"role": "Director", "rights": ["read"], "permlevel": 10}, "permissions.0.permlevel"),
        ({"role": "Director"}, "permissions.0"),
        ("read", "permissions.0"),
    ],
)
async def test_wrong_roles(company: Company, grant: Any, path: str) -> None:
    if isinstance(grant, str):
        refused = await company.send(
            "POST", DEFINITIONS, json={"definition": _simple(), "permissions": [grant]}
        )
        assert refused.status_code == 422
        return
    assert list(await _problems(company, _simple(), [grant])) == [path]
