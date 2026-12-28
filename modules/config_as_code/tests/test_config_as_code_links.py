"""Links that configuration sets are checked like links in a form (issue #571).

The record must exist in this company, not be deleted, and be one the person
applying may read: in settings (module and custom fields), in the default of a
custom link field and in a ``default`` override. ``plan`` says so before
``apply``.
"""

from __future__ import annotations

import json
import sys
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_API_TESTS = Path(__file__).resolve().parents[3] / "apps" / "api" / "tests"
if str(_API_TESTS) not in sys.path:
    sys.path.insert(0, str(_API_TESTS))

import asyncpg  # noqa: E402
import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402
from erp_config_as_code.engine import apply_plan, parse_desired, plan_for_apply  # noqa: E402
from erp_core.db import CheckedConnection, close_pool  # noqa: E402
from erp_core.metadata.compiler import invalidate_all_cached  # noqa: E402
from erp_core.testing import clear_module_enabled_cache  # noqa: E402
from isolation_kit import ADMIN_DSN, Company, drop_companies, make_company  # noqa: E402

pytestmark = [pytest.mark.db, pytest.mark.asyncio(loop_scope="module")]

SETTINGS = "invoicing.InvoiceSettings"
MODULES = ("invoicing", "crm", "config_as_code")


@dataclass
class Companies:
    a: Company
    b: Company
    admin: asyncpg.Connection


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def companies() -> AsyncIterator[Companies]:
    admin = await asyncpg.connect(ADMIN_DSN)
    made: list[Company] = []
    try:
        made.append(await make_company(admin, "A", MODULES))
        made.append(await make_company(admin, "B", MODULES))
        clear_module_enabled_cache()
        invalidate_all_cached()
        yield Companies(made[0], made[1], admin)
    finally:
        await close_pool()
        await drop_companies(admin, made)
        await admin.close()
        clear_module_enabled_cache()
        invalidate_all_cached()


@pytest_asyncio.fixture(autouse=True, loop_scope="module")
async def _clean(companies: Companies) -> AsyncIterator[None]:
    """Each test starts without settings, custom fields and restrictions."""
    yield
    for table in ("meta.customization", "core.user_permission", "invoicing.invoice_settings"):
        await companies.admin.execute(
            f"DELETE FROM {table} WHERE tenant_id = $1",  # noqa: S608 names of this file
            companies.a.tenant_id,
        )
    invalidate_all_cached()


async def _account(c: Company) -> str:
    made = await c.create(
        "accounting.Account",
        {
            "account_code": c.unique("4-"),
            "account_name": c.unique("Sales "),
            "root_type": "Income",
            "account_type": "none",
            "is_group": False,
        },
    )
    return str(made["id"])


async def _customer(c: Company) -> str:
    made = await c.create("crm.Customer", {"customer_name": c.unique("cust-"), "status": "Active"})
    return str(made["id"])


async def _delete(companies: Companies, table: str, record: str) -> None:
    await companies.admin.execute(
        f"UPDATE {table} SET deleted_at = now() WHERE id = $1",  # noqa: S608 names of this file
        uuid.UUID(record),
    )


async def _unusable(companies: Companies, make: Any, table: str) -> dict[str, str]:
    """Ids that no link of company A may hold."""
    deleted = await make(companies.a)
    await _delete(companies, table, deleted)
    return {
        "made up": str(uuid.uuid4()),
        "another company's": await make(companies.b),
        "deleted": deleted,
        "no id": "nonsense",
    }


def _file(**kinds: list[dict[str, Any]]) -> str:
    return json.dumps({"format_version": 1, "kinds": kinds})


def _settings_item(**values: Any) -> dict[str, Any]:
    return {"entity": SETTINGS, "values": values}


def _field(name: str, **more: Any) -> dict[str, Any]:
    payload = {"name": name, "type": "link", "target": "crm.Customer", "label": name, **more}
    return {"target": SETTINGS, "kind": "custom_field", "payload": payload}


def _default(value: str) -> dict[str, Any]:
    payload = {"field": "income_account", "property": "default", "value": value}
    return {"target": SETTINGS, "kind": "property_override", "payload": payload}


async def _refused(c: Company, content: str, *named: str) -> None:
    """``plan`` says what is wrong, ``apply`` answers 400 with the same, nothing changes."""
    before = await c.ok("GET", "/api/v1/config/export")
    plan = await c.ok("POST", "/api/v1/config/plan", content=content)
    applied = await c.send("POST", "/api/v1/config/apply", content=content)
    assert applied.status_code == 400, applied.text
    for errors in (plan["errors"], applied.json()["errors"]):
        assert len(errors) == 1, errors
        for word in named:
            assert word in errors[0], errors
    after = await c.ok("GET", "/api/v1/config/export")
    assert after["kinds"] == before["kinds"]


async def _applied(c: Company, content: str) -> None:
    plan = await c.ok("POST", "/api/v1/config/plan", content=content)
    assert plan["errors"] == [], plan
    report = await c.ok("POST", "/api/v1/config/apply", content=content)
    assert report["ok"], report


async def _stored(c: Company) -> dict[str, Any]:
    return dict(await c.ok("GET", f"/api/v1/settings/{SETTINGS}"))


async def test_a_link_in_settings_names_a_record_of_the_company(companies: Companies) -> None:
    a = companies.a
    for why, account in (await _unusable(companies, _account, "accounting.account")).items():
        content = _file(settings=[_settings_item(income_account=account)])
        await _refused(a, content, "income_account")
        assert (await _stored(a)).get("income_account") is None, why
    mine = await _account(a)
    await _applied(a, _file(settings=[_settings_item(income_account=mine)]))
    assert (await _stored(a))["income_account"] == mine


async def test_a_custom_link_field_of_settings_is_checked(companies: Companies) -> None:
    a = companies.a
    await _applied(a, _file(customizations=[_field("x_buyer")]))
    for customer in (await _unusable(companies, _customer, "crm.customer")).values():
        await _refused(a, _file(settings=[_settings_item(custom={"x_buyer": customer})]), "x_buyer")
    mine = await _customer(a)
    await _applied(a, _file(settings=[_settings_item(custom={"x_buyer": mine})]))
    assert (await _stored(a))["x_buyer"] == mine


async def test_a_field_and_its_value_can_come_in_one_file(companies: Companies) -> None:
    """The plan takes the field from the file; apply adds it before the settings."""
    a = companies.a
    field = _field("x_payer")
    theirs = await _customer(companies.b)
    settings = _settings_item(custom={"x_payer": theirs})
    await _refused(a, _file(customizations=[field], settings=[settings]), "x_payer")
    mine = await _customer(a)
    settings = _settings_item(custom={"x_payer": mine})
    await _applied(a, _file(customizations=[field], settings=[settings]))
    assert (await _stored(a))["x_payer"] == mine


async def test_what_a_file_does_not_change_is_not_judged_again(companies: Companies) -> None:
    a = companies.a
    account = await _account(a)
    await _applied(a, _file(settings=[_settings_item(income_account=account)]))
    await _delete(companies, "accounting.account", account)
    exported = await a.ok("GET", "/api/v1/config/export")
    [item] = [s for s in exported["kinds"]["settings"] if s["data"]["entity"] == SETTINGS]
    item["data"]["values"]["base_currency"] = "EUR"
    await _applied(a, json.dumps(exported))
    assert (await _stored(a))["base_currency"] == "EUR"


async def test_the_default_of_a_custom_link_field_is_checked(companies: Companies) -> None:
    a = companies.a
    for customer in (await _unusable(companies, _customer, "crm.customer")).values():
        await _refused(a, _file(customizations=[_field("x_to", default=customer)]), "x_to")
    mine = await _customer(a)
    await _applied(a, _file(customizations=[_field("x_to", default=mine)]))
    # A link with no target has nothing a default could name.
    nowhere = _field("x_nowhere", default=mine)
    del nowhere["payload"]["target"]
    applied = await a.send("POST", "/api/v1/config/apply", content=_file(customizations=[nowhere]))
    assert applied.status_code == 400, applied.text


async def test_a_default_override_of_a_link_is_checked(companies: Companies) -> None:
    a = companies.a
    theirs, mine = await _account(companies.b), await _account(a)
    url = f"/api/v1/meta/{SETTINGS}/property-overrides"
    body = {"field": "income_account", "property": "default", "value": theirs}
    await _refused(a, _file(customizations=[_default(theirs)]), "income_account")
    refused = await a.send("POST", url, json=body)
    assert refused.status_code == 400, refused.text
    await a.ok("POST", url, json={**body, "value": mine})
    refused = await a.send("PATCH", f"{url}/income_account/default", json={"value": theirs})
    assert refused.status_code == 400, refused.text
    other = await _account(a)
    await a.ok("PATCH", f"{url}/income_account/default", json={"value": other})
    await _applied(a, _file(customizations=[_default(mine)]))


async def test_a_default_that_does_not_fit_its_type_is_refused(companies: Companies) -> None:
    a = companies.a
    count = {"name": "x_count", "type": "int", "label": "Count", "default": "three"}
    item = {"target": SETTINGS, "kind": "custom_field", "payload": count}
    await _refused(a, _file(customizations=[item]), "x_count", "default")
    for field, value in (("income_account", 5), ("base_currency", 5)):
        override = {"field": field, "property": "default", "value": value}
        item = {"target": SETTINGS, "kind": "property_override", "payload": override}
        await _refused(a, _file(customizations=[item]), field, "default")


async def test_the_default_of_a_custom_link_field_on_rows_is_checked(companies: Companies) -> None:
    a = companies.a
    theirs, mine = await _customer(companies.b), await _customer(a)
    item = _field("x_for", default=theirs)
    item["target"] = "invoicing.SalesInvoiceLine"
    await _refused(a, _file(customizations=[item]), "x_for")
    item["payload"]["default"] = mine
    await _applied(a, _file(customizations=[item]))


async def test_a_record_the_person_may_not_use_is_refused(companies: Companies) -> None:
    a = companies.a
    await _applied(a, _file(customizations=[_field("x_buyer")]))
    allowed, other = await _customer(a), await _customer(a)
    await companies.admin.execute(
        "INSERT INTO core.user_permission (tenant_id, user_id, entity_key, value)"
        " VALUES ($1, $2, 'crm.Customer', $3)",
        a.tenant_id,
        a.user_id,
        allowed,
    )
    refused = _file(settings=[_settings_item(custom={"x_buyer": other})])
    await _refused(a, refused, "x_buyer")
    await _applied(a, _file(settings=[_settings_item(custom={"x_buyer": allowed})]))


async def test_every_bad_link_of_a_settings_item_is_named(companies: Companies) -> None:
    a = companies.a
    await _applied(a, _file(customizations=[_field("x_buyer")]))
    theirs = await _account(companies.b)
    settings = _settings_item(
        income_account=theirs,
        expense_account=theirs,
        custom={"x_buyer": await _customer(companies.b)},
    )
    await _refused(a, _file(settings=[settings]), "income_account", "expense_account", "x_buyer")


async def test_an_id_in_capitals_is_the_record_that_is_stored(companies: Companies) -> None:
    a = companies.a
    account = await _account(a)
    await _applied(a, _file(settings=[_settings_item(income_account=account)]))
    await _delete(companies, "accounting.account", account)
    settings = _settings_item(income_account=account.upper(), base_currency="EUR")
    await _applied(a, _file(settings=[settings]))
    assert (await _stored(a))["income_account"] == account


async def test_emptying_a_link_is_judged_like_in_a_form(companies: Companies) -> None:
    """Without its link the document is outside the records of a restricted person."""
    a = companies.a
    await _applied(a, _file(customizations=[_field("x_buyer")]))
    mine = await _customer(a)
    await _applied(a, _file(settings=[_settings_item(custom={"x_buyer": mine})]))
    await companies.admin.execute(
        "INSERT INTO core.user_permission (tenant_id, user_id, entity_key, value)"
        " VALUES ($1, $2, 'crm.Customer', $3)",
        a.tenant_id,
        a.user_id,
        mine,
    )
    await _refused(a, _file(settings=[_settings_item(custom={"x_buyer": None})]), "x_buyer")
    await _refused(a, _file(settings=[_settings_item(custom={})]), "x_buyer")


async def test_the_command_line_checks_the_record_too(companies: Companies) -> None:
    """``erp config`` has no person; and an apply looks again after its plan."""
    a = companies.a
    theirs, mine = await _account(companies.b), await _account(a)
    connection = await asyncpg.connect(ADMIN_DSN, connection_class=CheckedConnection)
    try:
        desired = parse_desired(json.loads(_file(settings=[_settings_item(income_account=theirs)])))
        plan = await plan_for_apply(connection, tenant_id=a.tenant_id, desired=desired)
        assert len(plan.errors) == 1, plan.errors
        assert "income_account" in plan.errors[0]

        desired = parse_desired(json.loads(_file(settings=[_settings_item(income_account=mine)])))
        plan = await plan_for_apply(connection, tenant_id=a.tenant_id, desired=desired)
        assert plan.errors == ()
        await _delete(companies, "accounting.account", mine)
        report = await apply_plan(connection, tenant_id=a.tenant_id, plan=plan)
        assert not report.ok, report
        assert report.failed_kind == "settings"
        assert "income_account" in report.errors[0]
    finally:
        await connection.close()
    assert (await _stored(a)).get("income_account") is None
