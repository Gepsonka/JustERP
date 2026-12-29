"""Changing an entity in use: what is refused, and what a save at the same time finds (#564)."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from typing import Any

import asyncpg
import pytest
import pytest_asyncio
from erp_core.custom_entities.drafts import apply_draft
from erp_core.db import close_pool, engine_transaction_for_job
from isolation_kit import Company, drop_companies, make_company
from made_entities import DEFINITIONS, TRIP, VEHICLE, apply, changed, make_vehicles, with_field

pytestmark = pytest.mark.db

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
KEY = "custom.Vehicle"
PATH = f"{DEFINITIONS}/{KEY}"
VEHICLES = f"/api/v1/resource/{KEY}"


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
    made = await make_company(admin, "changes", ["crm"])
    try:
        yield made
    finally:
        await drop_companies(admin, [made])


async def _draft(company: Company, definition: dict[str, Any]) -> int:
    """Save a draft of an entity in use; its version."""
    path = f"{DEFINITIONS}/custom.{definition['entity']}"
    version = (await company.ok("GET", path))["version"]
    body = {"definition": definition, "permissions": [], "version": version}
    return int((await company.ok("PUT", path, json=body))["version"])


async def _problems(company: Company, definition: dict[str, Any]) -> list[tuple[str, str]]:
    await _draft(company, definition)
    checked = await company.ok("POST", f"{DEFINITIONS}/custom.{definition['entity']}/check")
    return [(".".join(map(str, item["path"][1:])), item["message"]) for item in checked["problems"]]


# ---------------------------------------------------------------------------
# A save and an apply at the same time
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("new_record", [True, False])
async def test_a_save_that_waits_for_a_new_definition_is_refused(
    company: Company, new_record: bool
) -> None:
    """Its values were checked against the old one; fails without the lock on the entity."""
    await make_vehicles(company)
    van = await company.create(KEY, {"title": "Van"})
    version = await _draft(company, changed(VEHICLE, label="Car"))
    async with engine_transaction_for_job(tenant_id=company.tenant_id) as tx:
        await apply_draft(
            tx.connection,
            tenant_id=company.tenant_id,
            user_id=company.user_id,
            key=KEY,
            version=version,
            by_admin=True,
        )
        values = {"title": "Late"}
        late = asyncio.create_task(
            company.send("POST", VEHICLES, json=values)
            if new_record
            else company.send(
                "PATCH", f"{VEHICLES}/{van['id']}", json={**values, "version": van["version"]}
            )
        )
        await asyncio.sleep(1)
        assert not late.done()
    answer = await late
    assert answer.status_code == 409
    assert "changed while you were saving" in answer.json()["detail"]
    # Loaded again it goes through, and the new text is there: the old entity is not kept.
    await company.create(KEY, values)
    assert (await company.ok("GET", f"/api/v1/meta/{KEY}"))["label"] == "Car"


async def test_a_new_text_shows_although_nothing_else_changed(company: Company) -> None:
    await make_vehicles(company)
    assert (await company.ok("GET", f"/api/v1/meta/{KEY}"))["label"] == "Vehicle"
    await apply(company, changed(VEHICLE, label="Car"))
    assert (await company.ok("GET", f"/api/v1/meta/{KEY}"))["label"] == "Car"


# ---------------------------------------------------------------------------
# What can change while there are records
# ---------------------------------------------------------------------------
MONEY: dict[str, Any] = {
    "entity": "Claim",
    "label": "Claim",
    "fields": [
        {"name": "ccy", "type": "data", "label": "Currency"},
        {"name": "ccy2", "type": "data", "label": "Currency"},
        {
            "name": "amount",
            "type": "currency",
            "label": "Amount",
            "options": {"currency_field": "ccy"},
        },
        {
            "name": "about_entity",
            "type": "select",
            "label": "Type",
            "options": {"choices": [KEY, "custom.Claim"]},
        },
        {
            "name": "about",
            "type": "dynamic_link",
            "label": "About",
            "options": {"entity_field": "about_entity"},
        },
        {"name": "about_type", "type": "data", "label": "Other type"},
    ],
}


@pytest.mark.parametrize(
    ("change", "option"),
    [
        ({"name": "amount", "options": {"currency_field": "ccy2"}}, "options.currency_field"),
        ({"name": "about", "options": {"entity_field": "about_type"}}, "options.entity_field"),
    ],
)
async def test_what_a_stored_value_means_stays(
    company: Company, change: dict[str, Any], option: str
) -> None:
    await apply(company, MONEY)
    assert await _problems(company, with_field(MONEY, **change)) == []
    await company.create("custom.Claim", {"amount": "5"})
    index = [field["name"] for field in MONEY["fields"]].index(change["name"])
    paths = [path for path, _ in await _problems(company, with_field(MONEY, **change))]
    assert paths == [f"fields.{index}.{option}"]


async def test_the_currency_of_a_document_stays_while_its_rows_name_it(company: Company) -> None:
    line = changed(TRIP, entity="ClaimLine", label="Line")
    line = with_field(
        line,
        name="amount",
        type="currency",
        label="Amount",
        options={"currency_field": "parent.ccy"},
    )
    claim = with_field(MONEY, name="lines", type="table", label="Lines", target="custom.ClaimLine")
    plain = with_field(line, name="amount", options={})
    await apply(company, plain)
    await apply(company, claim)
    await apply(company, line)
    # The rows are another entity, but the document says what their amounts mean.
    without = {**claim, "fields": [item for item in claim["fields"] if item["name"] != "ccy"]}
    without = with_field(without, name="amount", options={"currency_field": "ccy2"})
    messages = [message for _, message in await _problems(company, without)]
    assert any("custom.ClaimLine" in message and "ccy" in message for message in messages)


# ---------------------------------------------------------------------------
# Numbers
# ---------------------------------------------------------------------------
async def test_two_entities_do_not_share_their_numbers(company: Company) -> None:
    await make_vehicles(company)
    thing = {**TRIP, "entity": "Thing", "is_child": False}
    shared = changed(thing, naming={"series": "VEH-.##"})
    body = {"definition": shared, "permissions": []}
    await company.ok("POST", DEFINITIONS, json=body)
    checked = await company.ok("POST", f"{DEFINITIONS}/custom.Thing/check")
    assert [item["path"] for item in checked["problems"]] == [["definition", "naming", "series"]]
    assert KEY in checked["problems"][0]["message"]
    refused = await company.send("POST", f"{DEFINITIONS}/custom.Thing/apply", json={"version": 1})
    assert refused.status_code == 400
    # Nor with a shipped one: crm.Customer of this company counts in CUST-.
    rows = await company.ok("GET", "/api/v1/meta/crm.Customer")
    version = await _draft(company, changed(thing, naming={"series": rows["naming"]["series"]}))
    refused = await company.send(
        "POST", f"{DEFINITIONS}/custom.Thing/apply", json={"version": version}
    )
    assert "crm.Customer" in refused.text


# ---------------------------------------------------------------------------
# A module that is switched off
# ---------------------------------------------------------------------------
async def test_a_module_that_is_off_does_not_block_other_changes(
    company: Company, admin: asyncpg.Connection
) -> None:
    linked = with_field(
        VEHICLE, name="customer", type="link", label="Customer", target="crm.Customer"
    )
    await apply(company, TRIP)
    await apply(company, linked)
    await admin.execute(
        "UPDATE meta.tenant_module SET state = 'disabled' WHERE tenant_id = $1 AND module = 'crm'",
        company.tenant_id,
    )
    await apply(company, changed(linked, label="Car"))
    more = with_field(linked, name="buyer", type="link", label="Buyer", target="crm.Customer")
    problems = await _problems(company, more)
    assert [path for path, _ in problems] == [f"fields.{len(linked['fields'])}.target"]
    assert "switched off" in problems[0][1]


# ---------------------------------------------------------------------------
# Values as shipped entities store them
# ---------------------------------------------------------------------------
async def test_values_and_defaults_come_back_alike(
    company: Company, admin: asyncpg.Connection
) -> None:
    await apply(company, TRIP)
    fields = with_field(VEHICLE, name="price", default=19.99)
    await apply(company, with_field(fields, name="seen", default="2026-01-02T03:04:05"))
    by_default = await company.create(KEY, {"title": "A"})
    by_hand = await company.create(
        KEY, {"title": "B", "price": "19.99", "seen": "2026-01-02T03:04:05"}
    )
    elsewhere = await company.create(
        KEY, {"title": "C", "price": "19.99", "seen": "2026-01-02T05:04:05+02:00"}
    )
    for van in (by_default, by_hand, elsewhere):
        assert (van["price"], van["seen"]) == ("19.99", "2026-01-02T03:04:05+00:00")
    # What the copy says does not depend on the time zone of the database.
    moments = await admin.fetch(
        "SELECT DISTINCT custom ->> 'seen' AS stored FROM core.record WHERE tenant_id = $1",
        company.tenant_id,
    )
    assert [row["stored"] for row in moments] == ["2026-01-02T03:04:05+00:00"]


@pytest.mark.parametrize(
    ("kind", "default", "shown"),
    [
        ("decimal", 19.99, "19.99"),
        ("currency", 5, "5"),
        ("datetime", "2026-01-05T10:00:00", "2026-01-05T10:00:00+00:00"),
        ("datetime", "2026-01-05T10:00:00+02:00", "2026-01-05T08:00:00+00:00"),
        ("time", "08:30", "08:30:00"),
        ("date", "2026-01-05", "2026-01-05"),
        ("int", 5, 5),
        ("check", True, True),
    ],
)
async def test_a_read_only_default_is_stored_like_any_other(
    company: Company, kind: str, default: Any, shown: Any
) -> None:
    await apply(company, TRIP)
    field = {"type": kind, "label": "Preset", "default": default}
    both = with_field(VEHICLE, name="open_preset", **field)
    await apply(company, with_field(both, name="fixed_preset", read_only=True, **field))
    van = await company.create(KEY, {"title": "A"})
    assert (van["open_preset"], van["fixed_preset"]) == (shown, shown)


async def test_a_duplicate_names_the_field(company: Company) -> None:
    await make_vehicles(company)
    await company.create(KEY, {"title": "A", "plate": "P-1"})
    answer = await company.send("POST", VEHICLES, json={"title": "B", "plate": "P-1"})
    assert answer.status_code == 409
    assert answer.json()["detail"] == "This plate is already in use."
    assert answer.json()["details"] == {"field": "plate"}
    assert "record_p" not in answer.text


async def test_unique_numbers_are_equal_however_they_are_written(company: Company) -> None:
    await apply(company, TRIP)
    await apply(company, with_field(VEHICLE, name="price", unique=True))
    await company.create(KEY, {"title": "A", "price": "1.5"})
    answer = await company.send("POST", VEHICLES, json={"title": "B", "price": "1.50"})
    assert answer.status_code == 409


async def test_a_report_has_only_the_chosen_fields(company: Company, admin: Any) -> None:
    await make_vehicles(company)
    await admin.execute(
        "INSERT INTO meta.tenant_module (tenant_id, module, state)"
        " VALUES ($1, 'reporting', 'enabled') ON CONFLICT DO NOTHING",
        company.tenant_id,
    )
    for title, price in (("A", "2"), ("B", None), ("C", "1")):
        await company.create(KEY, {"title": title, "price": price, "remarks": "long"})
    for order, expected in (("price", ["C", "A", "B"]), ("-price", ["A", "C", "B"])):
        definition = {"fields": ["title"], "sort": order, "limit": 50}
        found = await company.ok(
            "POST",
            "/api/v1/m/reporting/run/builder",
            json={"entity": KEY, "definition": definition},
        )
        assert [row["title"] for row in found["rows"]] == expected
        assert {name for row in found["rows"] for name in row} == {"id", "title"}


async def test_a_field_stays_while_there_are_records(company: Company) -> None:
    await make_vehicles(company)
    van = await company.create(KEY, {"title": "Van"})
    less = changed(VEHICLE, fields=[f for f in VEHICLE["fields"] if f["name"] != "seats"])
    message = "'seats' cannot be removed yet while there are records"
    assert await _problems(company, less) == [("fields", message)]
    refused = await company.send(
        "POST", f"{PATH}/apply", json={"version": (await company.ok("GET", PATH))["version"]}
    )
    assert refused.status_code == 400

    deleted = await company.send(
        "DELETE", f"{VEHICLES}/{van['id']}", json={"version": van["version"]}
    )
    assert deleted.status_code in (200, 204), deleted.text
    assert await _problems(company, less) == []


async def test_the_check_says_when_a_new_link_hides_the_records(
    company: Company, admin: asyncpg.Connection
) -> None:
    await make_vehicles(company)
    await company.create(KEY, {"title": "Van"})
    path = f"{PATH}/check"

    async def remarks(**options: Any) -> list[str]:
        link = {"name": "buyer", "type": "link", "label": "Buyer", "target": "crm.Customer"}
        await _draft(company, with_field(VEHICLE, **link, **options))
        return [item["message"] for item in (await company.ok("POST", path))["remarks"]]

    assert await remarks() == []
    await admin.execute(
        "INSERT INTO core.user_permission (tenant_id, user_id, entity_key, value, apply_to_all)"
        " VALUES ($1, $2, 'crm.Customer', $3, true)",
        company.tenant_id,
        company.user_id,
        "0190a000-0000-7000-8000-000000000000",
    )
    [remark] = await remarks()
    assert "'buyer' is filled in" in remark
    assert await remarks(ignore_user_permissions=True) == []
