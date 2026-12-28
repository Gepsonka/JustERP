"""The base currency is fixed once the ledger has entries (issue #443).

Ledger amounts are stated in the base currency and carry no mark of their
own. The first posting therefore stores the currency in Invoice Settings,
and no writer may change it afterwards: not the settings API, the resource
API, module code, or a configuration apply, and neither the company
nor a country pack moves it. Before the first posting it stays free to
change. The USD default is nobody's choice: a journal entry leaves it open.
"""

from __future__ import annotations

import asyncio
import os
import sys
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import date
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_core import errors
from erp_core.data import NOW, Table, delete, update, upsert
from erp_core.modules.activation import EnablePlan
from erp_core.modules.features import invalidate_feature_cache
from erp_core.modules.lifecycle import apply_enable_plan
from erp_core.registries import build_engine_registries
from erp_core.services import get_service_registry
from erp_core.testing import clear_module_enabled_cache
from erp_invoicing import ledger_currency
from erp_invoicing import module as invoicing_module
from invoicing_helpers import (
    admin_dsn,
    api_request,
    app_for,
    cancel_doc,
    connect_admin,
    create_doc,
    patch_doc,
    seed_invoice,
    submit_doc,
)

pytestmark = pytest.mark.db

INVOICE = "invoicing.SalesInvoice"
JOURNAL = "accounting.JournalEntry"
SETTINGS = "/api/v1/settings/invoicing.InvoiceSettings"
FIXED = "invoicing.error.base_currency_fixed"
DRAFTS = "invoicing.error.base_currency_drafts"
IN_FORCE = "/api/v1/invoicing/base-currency"

type AddCompany = Callable[..., Awaitable[None]]
ENGLISH = (
    "The base currency cannot be changed from HUF: the ledger already has entries, and their"
    " amounts are stated in HUF. To keep the books in another currency, set up a new"
    " company account and enter the closing balances there."
)
HUNGARIAN = (
    "Az alappénznem nem módosítható erről: HUF. A főkönyvben már vannak tételek, és az"
    " összegeik ebben a pénznemben vannak megadva. Ha a könyvelést más pénznemben kell vezetni,"
    " hozzon létre új céges fiókot, és ott rögzítse a záróegyenlegeket."
)
TABLE = Table(
    "invoicing.invoice_settings",
    columns=("name", "base_currency", "deleted_at", "modified_at", "version"),
    register=False,
)


@pytest_asyncio.fixture(autouse=True)
async def registered_modules() -> None:
    """Hooks and services, as the API registers them; direct writes need them."""
    await build_engine_registries()


def _admin_app(tenants: dict[str, Any]) -> Any:
    return app_for(tenants["users"]["admin"], ("Tenant Admin",))


@pytest_asyncio.fixture
async def add_company(invoicing_tenants: dict[str, Any]) -> AsyncIterator[AddCompany]:
    """Create companies of the billing tenant, oldest first."""

    async def add(**values: Any) -> None:
        app = _admin_app(invoicing_tenants)
        await create_doc(app, "core.Company", {"company_name": "Acme Kft", **values})

    yield add
    await _delete_companies(invoicing_tenants["tenant_id"])


async def _in_force(app: Any) -> tuple[str, str, str | None, bool]:
    response = await api_request(app, "GET", IN_FORCE)
    assert response.status_code == 200, response.text
    body = response.json()
    return body["currency"], body["source"], body["company"], body["ledger_has_entries"]


async def _settings(app: Any) -> dict[str, Any]:
    response = await api_request(app, "GET", SETTINGS)
    assert response.status_code == 200, response.text
    return response.json()


async def _patch_base(app: Any, code: str, *, language: str | None = None) -> Any:
    current = await _settings(app)
    return await api_request(
        app,
        "PATCH",
        SETTINGS,
        json={"version": current["version"], "base_currency": code},
        headers={"Accept-Language": language} if language else {},
    )


async def _set_base(app: Any, code: str) -> None:
    response = await _patch_base(app, code)
    assert response.status_code == 200, response.text
    assert response.json()["base_currency"] == code


def _assert_fixed(response: Any) -> None:
    assert response.status_code == 400, response.text
    errors_ = response.json()["errors"]
    assert [(error["field"], error["code"]) for error in errors_] == [("base_currency", FIXED)]


async def _stored(tenant_id: UUID) -> str | None:
    admin = await connect_admin()
    try:
        return await admin.fetchval(
            "SELECT base_currency FROM invoicing.invoice_settings WHERE tenant_id = $1", tenant_id
        )
    finally:
        await admin.close()


async def _draft(app: Any, **values: Any) -> dict[str, Any]:
    return await seed_invoice(
        app, INVOICE, lines=[{"item": "Service", "qty": "1", "rate": "100"}], **values
    )


async def _post_invoice(app: Any, **values: Any) -> dict[str, Any]:
    response = await submit_doc(app, INVOICE, await _draft(app, **values))
    assert response.status_code == 200, response.text
    return response.json()


async def _journal_entry(app: Any, accounts: dict[str, UUID]) -> dict[str, Any]:
    draft = await create_doc(
        app,
        JOURNAL,
        {
            "posting_date": "2026-02-10",
            "lines": [
                {"account": str(accounts["6400"]), "debit": "10", "credit": "0"},
                {"account": str(accounts["6300"]), "debit": "0", "credit": "10"},
            ],
        },
    )
    response = await submit_doc(app, JOURNAL, draft)
    assert response.status_code == 200, response.text
    return response.json()


@asynccontextmanager
async def _transaction() -> AsyncIterator[asyncpg.Connection]:
    connection = await asyncpg.connect(admin_dsn())
    try:
        async with connection.transaction():
            yield connection
    finally:
        await connection.close()


async def _post_voucher(connection: Any, tenants: dict[str, Any]) -> None:
    """A posting as another module makes it: the posting service, nothing else."""
    accounts = tenants["accounts"]
    await (
        get_service_registry()
        .get("accounting.posting")
        .post_voucher(
            connection,
            tenant_id=tenants["tenant_id"],
            voucher_type=JOURNAL,
            voucher_id=uuid.uuid4(),
            posting_date=date(2026, 2, 10),
            lines=[
                {"account": accounts["6400"], "debit": "10"},
                {"account": accounts["6300"], "credit": "10"},
            ],
        )
    )


async def _write_base(connection: Any, tenant_id: UUID, code: str) -> None:
    """The write a configuration apply makes: an upsert of the singleton."""
    await upsert(
        connection,
        TABLE,
        {"name": "invoicing.InvoiceSettings", "base_currency": code},
        conflict=["tenant_id"],
        update=["base_currency"],
        tenant_id=tenant_id,
    )


async def _settled(task: asyncio.Task[Any]) -> bool:
    """Whether ``task`` finished without waiting for a lock."""
    done, _ = await asyncio.wait({task}, timeout=1.5)
    return bool(done)


# ---------------------------------------------------------------------------
# Before and after the first posting
# ---------------------------------------------------------------------------
async def test_change_is_free_before_posting_and_refused_after(
    invoicing_tenants: dict[str, Any],
) -> None:
    app = _admin_app(invoicing_tenants)
    await _set_base(app, "EUR")
    await _draft(app, currency_code="EUR")
    await _set_base(app, "HUF")
    await _post_invoice(app, currency_code="HUF")

    for code in ("EUR", ""):
        _assert_fixed(await _patch_base(app, code))
    english = await _patch_base(app, "EUR", language="en")
    assert english.json()["detail"] == ENGLISH
    hungarian = await _patch_base(app, "EUR", language="hu")
    assert hungarian.json()["detail"] == HUNGARIAN
    assert hungarian.json()["errors"][0]["message"] == HUNGARIAN

    # The same value again, and other settings, still save.
    await _set_base(app, "HUF")
    current = await _settings(app)
    other = await api_request(
        app,
        "PATCH",
        SETTINGS,
        json={
            "version": current["version"],
            "income_account": str(invoicing_tenants["accounts"]["6100"]),
        },
    )
    assert other.status_code == 200, other.text
    assert await _stored(invoicing_tenants["tenant_id"]) == "HUF"


async def test_cancelled_postings_still_count(invoicing_tenants: dict[str, Any]) -> None:
    app = _admin_app(invoicing_tenants)
    await _set_base(app, "HUF")
    invoice = await _post_invoice(app, currency_code="HUF")
    cancelled = await cancel_doc(app, INVOICE, invoice)
    assert cancelled.status_code == 200, cancelled.text

    _assert_fixed(await _patch_base(app, "EUR"))


async def test_the_resource_route_is_refused_too(invoicing_tenants: dict[str, Any]) -> None:
    app = _admin_app(invoicing_tenants)
    await _post_invoice(app)
    current = await _settings(app)

    response = await api_request(
        app,
        "PATCH",
        f"/api/v1/resource/invoicing.InvoiceSettings/{current['id']}",
        json={"version": current["version"], "base_currency": "EUR"},
    )
    _assert_fixed(response)


async def test_module_code_and_config_writes_are_refused(
    invoicing_tenants: dict[str, Any],
) -> None:
    app = _admin_app(invoicing_tenants)
    tenant_id = invoicing_tenants["tenant_id"]
    await _set_base(app, "HUF")
    async with _transaction() as connection:
        await _write_base(connection, tenant_id, "EUR")  # allowed: nothing is posted
        await _write_base(connection, tenant_id, "HUF")
    await _post_invoice(app, currency_code="HUF")
    row_id = (await _settings(app))["id"]

    writes = [
        lambda connection: update(
            connection, TABLE, row_id, {"base_currency": "EUR"}, tenant_id=tenant_id
        ),
        lambda connection: update(
            connection, TABLE, row_id, {"deleted_at": NOW}, tenant_id=tenant_id
        ),
        lambda connection: delete(connection, TABLE, row_id, tenant_id=tenant_id),
        lambda connection: _write_base(connection, tenant_id, "EUR"),
    ]
    for write in writes:
        async with _transaction() as connection:
            with pytest.raises(errors.ValidationError) as refusal:
                await write(connection)
            assert refusal.value.code == FIXED
    assert await _stored(tenant_id) == "HUF"
    async with _transaction() as connection:
        await _write_base(connection, tenant_id, "HUF")


async def _post_journal_entry(tenants: dict[str, Any]) -> None:
    await _journal_entry(_admin_app(tenants), tenants["accounts"])


async def _post_by_another_module(tenants: dict[str, Any]) -> None:
    async with _transaction() as connection:
        await _post_voucher(connection, tenants)


async def _post_before_enabling_invoicing(tenants: dict[str, Any]) -> None:
    await _switch(tenants["tenant_id"], "invoicing", "disabled")
    await _post_journal_entry(tenants)
    # Accounting alone has no base currency to write down.
    assert await _stored(tenants["tenant_id"]) is None
    await _enable_invoicing(tenants["tenant_id"])


#: Postings that show no base currency.
silent_postings = pytest.mark.parametrize(
    "post", [_post_journal_entry, _post_by_another_module, _post_before_enabling_invoicing]
)


@silent_postings
async def test_a_posting_fixes_the_currency_the_company_chose(
    invoicing_tenants: dict[str, Any],
    add_company: AddCompany,
    post: Callable[[dict[str, Any]], Awaitable[None]],
) -> None:
    await add_company(currency="HUF")
    await post(invoicing_tenants)

    assert await _stored(invoicing_tenants["tenant_id"]) == "HUF"
    _assert_fixed(await _patch_base(_admin_app(invoicing_tenants), "EUR"))


@silent_postings
async def test_a_posting_leaves_the_default_open_for_the_first_choice(
    invoicing_tenants: dict[str, Any], post: Callable[[dict[str, Any]], Awaitable[None]]
) -> None:
    """Nobody chose USD, so the entries may turn out to be in forints."""
    app = _admin_app(invoicing_tenants)
    await post(invoicing_tenants)
    assert not await _stored(invoicing_tenants["tenant_id"])
    assert await _in_force(app) == ("USD", "default", None, True)

    await _set_base(app, "HUF")

    assert await _in_force(app) == ("HUF", "settings", None, True)
    for code in ("USD", ""):
        _assert_fixed(await _patch_base(app, code))


async def test_an_invoice_fixes_the_default_it_shows(invoicing_tenants: dict[str, Any]) -> None:
    app = _admin_app(invoicing_tenants)
    assert (await _post_invoice(app))["base_currency"] == "USD"

    assert await _stored(invoicing_tenants["tenant_id"]) == "USD"
    _assert_fixed(await _patch_base(app, "HUF"))


async def test_one_tenant_s_postings_leave_the_other_free(
    invoicing_tenants: dict[str, Any],
) -> None:
    await _post_invoice(_admin_app(invoicing_tenants))
    other = app_for(invoicing_tenants["other"], ("Tenant Admin",))

    await _set_base(other, "EUR")
    await _set_base(other, "HUF")
    _assert_fixed(await _patch_base(_admin_app(invoicing_tenants), "EUR"))


# ---------------------------------------------------------------------------
# What decides the currency while Invoice Settings names none
# ---------------------------------------------------------------------------
async def test_the_company_s_currency_goes_before_its_country_and_usd(
    hu_tenant: dict[str, Any], add_company: AddCompany
) -> None:
    app = _admin_app(hu_tenant)
    assert await _in_force(app) == ("USD", "default", None, False)
    await add_company(country="DE", currency="EUR")
    assert await _in_force(app) == ("EUR", "company", "Acme Kft", False)
    assert (await _draft(app, currency_code=""))["base_currency"] == "EUR"
    await _delete_companies(hu_tenant["tenant_id"])

    await add_company(country="HU")
    async with _transaction() as connection:
        # As for a company that existed before its country pack was enabled.
        await connection.execute(
            "UPDATE core.company SET currency = NULL WHERE tenant_id = $1", hu_tenant["tenant_id"]
        )
    assert await _in_force(app) == ("HUF", "country_pack", "Acme Kft", False)
    await _delete_companies(hu_tenant["tenant_id"])

    await add_company(country="HU", currency="EUR")
    assert await _in_force(app) == ("EUR", "company", "Acme Kft", False)


async def test_the_oldest_of_two_companies_decides(
    invoicing_tenants: dict[str, Any], add_company: AddCompany
) -> None:
    app = _admin_app(invoicing_tenants)
    await add_company(company_name="First", currency="HUF")
    await add_company(company_name="Second", currency="EUR")

    assert await _in_force(app) == ("HUF", "company", "First", False)


async def test_a_mistyped_company_currency_is_not_fixed(
    fx_tenant: dict[str, Any], add_company: AddCompany
) -> None:
    """Master data does not know it, so nothing could ever be invoiced in it."""
    app = _admin_app(fx_tenant)
    await add_company(currency="HUX")
    await _journal_entry(app, fx_tenant["accounts"])

    assert await _in_force(app) == ("USD", "default", None, True)
    assert not await _stored(fx_tenant["tenant_id"])


async def test_the_currency_in_force_needs_the_settings_grant(
    invoicing_tenants: dict[str, Any],
) -> None:
    app = app_for(invoicing_tenants["users"]["admin"], ("Nobody",))
    assert (await api_request(app, "GET", IN_FORCE)).status_code == 403


async def _hungarian_company(app: Any) -> None:
    await create_doc(app, "core.Company", {"company_name": "Acme Kft", "country": "HU"})


async def _delete_companies(tenant_id: UUID) -> None:
    admin = await connect_admin()
    try:
        await admin.execute("DELETE FROM core.company WHERE tenant_id = $1", tenant_id)
    finally:
        await admin.close()


async def test_company_country_moves_the_currency_only_before_posting(
    hu_tenant: dict[str, Any],
) -> None:
    app = _admin_app(hu_tenant)
    tenant_id = hu_tenant["tenant_id"]
    try:
        # No company yet, so no pack: a draft starts in the USD fallback.
        assert (await _draft(app, currency_code=""))["base_currency"] == "USD"
        await _post_invoice(app)
        await _hungarian_company(app)

        assert (await _settings(app))["base_currency"] == "USD"
        assert (await _draft(app))["base_currency"] == "USD"
    finally:
        await _delete_companies(tenant_id)


async def test_company_country_moves_the_currency_before_any_posting(
    hu_tenant: dict[str, Any],
) -> None:
    app = _admin_app(hu_tenant)
    try:
        await _hungarian_company(app)
        assert (await _draft(app, currency_code="HUF"))["base_currency"] == "HUF"
        await _post_invoice(app, currency_code="HUF")

        assert (await _settings(app))["base_currency"] == "HUF"
        await _delete_companies(hu_tenant["tenant_id"])
        assert (await _draft(app, currency_code="HUF"))["base_currency"] == "HUF"
    finally:
        await _delete_companies(hu_tenant["tenant_id"])


# ---------------------------------------------------------------------------
# Without Invoicing or Accounting
# ---------------------------------------------------------------------------
async def _switch(tenant_id: UUID, module: str, state: str) -> None:
    admin = await connect_admin()
    try:
        await admin.execute(
            "UPDATE meta.tenant_module SET state = $3 WHERE tenant_id = $1 AND module = $2",
            tenant_id,
            module,
            state,
        )
    finally:
        await admin.close()
    invalidate_feature_cache(str(tenant_id))
    clear_module_enabled_cache()


async def _enable_invoicing(tenant_id: UUID) -> None:
    async with _transaction() as connection:
        await apply_enable_plan(
            connection,
            tenant_id=tenant_id,
            plan=EnablePlan(to_enable=("invoicing",), already_enabled=()),
            modules={"invoicing": invoicing_module},
        )
    invalidate_feature_cache(str(tenant_id))
    clear_module_enabled_cache()


async def test_without_accounting_the_currency_stays_free(
    invoicing_tenants: dict[str, Any],
) -> None:
    """Stock movements are a ledger too, but carry no money."""
    tenants = invoicing_tenants
    tenant_id = tenants["tenant_id"]
    for module in ("invoicing", "accounting"):
        await _switch(tenant_id, module, "disabled")
    admin = await connect_admin()
    try:
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, 'inventory', 'enabled')",
            tenant_id,
        )
    finally:
        await admin.close()
    app = _admin_app(tenants)
    warehouse = await create_doc(app, "inventory.Warehouse", {"warehouse_name": "Main"})
    item = await create_doc(app, "inventory.Item", {"item_code": "W-1", "item_name": "Widget"})
    receipt = await create_doc(
        app,
        "inventory.StockEntry",
        {
            "entry_type": "Receipt",
            "posting_date": "2026-02-10",
            "lines": [{"item": item["id"], "qty": "1", "target_warehouse": warehouse["id"]}],
        },
    )
    assert (await submit_doc(app, "inventory.StockEntry", receipt)).status_code == 200

    async with _transaction() as connection:
        await _write_base(connection, tenant_id, "EUR")
        await _write_base(connection, tenant_id, "HUF")
    assert await _stored(tenant_id) == "HUF"


#: Enabling Invoicing as the first request of a new API process.
_ENABLE = """
import asyncio, json, sys
import httpx
from erp_core.deps import RequestContext, get_request_context
from erp_core.testing import create_app

tenant_id, user_id = sys.argv[1:]
app = create_app()
app.dependency_overrides[get_request_context] = lambda: RequestContext(
    user_id=user_id, tenant_id=tenant_id, roles=("Tenant Admin",),
    platform_admin=False, principal_type="user", scopes=(),
)

async def main():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post("/api/v1/modules/invoicing/enable", json={})
    print(response.status_code, response.text)

asyncio.run(main())
"""


async def test_enabling_invoicing_in_a_new_process_fixes_the_currency(
    invoicing_tenants: dict[str, Any], add_company: AddCompany
) -> None:
    tenants = invoicing_tenants
    tenant_id = tenants["tenant_id"]
    await add_company(currency="HUF")
    await _switch(tenant_id, "invoicing", "disabled")
    await _post_journal_entry(tenants)

    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        _ENABLE,
        str(tenant_id),
        str(tenants["users"]["admin"]["user_id"]),
        env={**os.environ, "DATABASE_URL": admin_dsn()},
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    output, problems = await asyncio.wait_for(process.communicate(), timeout=180)

    assert process.returncode == 0, problems.decode()
    assert output.decode().strip().splitlines()[-1].startswith("200 "), output.decode()
    assert await _stored(tenant_id) == "HUF"


async def test_the_guard_counts_entries_without_a_stored_currency(
    invoicing_tenants: dict[str, Any], add_company: AddCompany
) -> None:
    """Entries and no settings row: the company's currency is the one they are in."""
    tenants = invoicing_tenants
    await add_company(currency="HUF")
    tenant_id = tenants["tenant_id"]
    app = _admin_app(tenants)
    await _switch(tenant_id, "invoicing", "disabled")
    await _journal_entry(app, tenants["accounts"])

    async with _transaction() as connection:
        with pytest.raises(errors.ValidationError):
            await _write_base(connection, tenant_id, "EUR")
    async with _transaction() as connection:
        with pytest.raises(errors.ValidationError):
            await upsert(
                connection,
                TABLE,
                {"name": "invoicing.InvoiceSettings", "base_currency": "EUR"},
                conflict=None,
                tenant_id=tenant_id,
            )
    async with _transaction() as connection:
        await _write_base(connection, tenant_id, "HUF")
    assert await _stored(tenant_id) == "HUF"


@pytest.mark.parametrize(
    ("language", "message"),
    [
        (
            "en",
            (
                "The base currency cannot be changed here: the currency of Acme Kft applies (EUR),"
                " and the next posting fixes it. To use another currency, change the currency of"
                " Acme Kft first."
            ),
        ),
        (
            "hu",
            (
                "Az alappénznem itt nem módosítható: Acme Kft pénzneme érvényes (EUR), és a"
                " következő könyvelés rögzíti. Más pénznemhez előbb a vállalat pénznemét"
                " módosítsa: Acme Kft."
            ),
        ),
    ],
)
async def test_a_company_added_after_the_entries_is_changed_first(
    invoicing_tenants: dict[str, Any], add_company: AddCompany, language: str, message: str
) -> None:
    """Nothing is stored yet, so a new tenant would be the wrong advice."""
    app = _admin_app(invoicing_tenants)
    await _post_journal_entry(invoicing_tenants)
    await add_company(currency="EUR")

    refused = await _patch_base(app, "HUF", language=language)
    assert refused.status_code == 400, refused.text
    assert refused.json()["errors"][0]["code"] == "invoicing.error.base_currency_company"
    assert refused.json()["detail"] == message

    # What the message says to do.
    listed = await api_request(app, "GET", "/api/v1/resource/core.Company")
    company = listed.json()["items"][0]
    changed = await patch_doc(app, "core.Company", company, {"currency": "HUF"})
    assert changed.status_code == 200, changed.text
    await _set_base(app, "HUF")


async def test_a_write_that_names_no_currency_leaves_the_fixed_one(
    invoicing_tenants: dict[str, Any],
) -> None:
    """A configuration file exported before the first posting has it blank."""
    app = _admin_app(invoicing_tenants)
    tenant_id = invoicing_tenants["tenant_id"]
    await _set_base(app, "HUF")
    await _post_invoice(app, currency_code="HUF")

    async with _transaction() as connection:
        await _write_base(connection, tenant_id, "")
        # Inserting the row unless it exists changes nothing, whatever it names.
        await upsert(
            connection,
            TABLE,
            {"name": "invoicing.InvoiceSettings", "base_currency": "EUR"},
            conflict=None,
            tenant_id=tenant_id,
        )
        # Not a currency, so not "no choice" either.
        with pytest.raises(errors.ValidationError):
            await _write_base(connection, tenant_id, "HU")

    assert await _stored(tenant_id) == "HUF"


# ---------------------------------------------------------------------------
# Drafts with a rate against the old base
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("language", "message"),
    [
        (
            "en",
            (
                "The base currency cannot be changed from USD yet. Draft journal entries with"
                " foreign-currency lines: 1. Their amounts were converted to USD. Delete these"
                " drafts, change the base currency, then enter them again."
            ),
        ),
        (
            "hu",
            (
                "Az alappénznem egyelőre nem módosítható erről: USD. Devizás sort tartalmazó"
                " naplótétel-piszkozatok száma: 1. Az összegeiket USD pénznemre számították át."
                " Törölje ezeket a piszkozatokat, módosítsa az alappénznemet, majd rögzítse őket"
                " újra."
            ),
        ),
    ],
)
async def test_foreign_currency_journal_drafts_hold_the_change_up(
    invoicing_tenants: dict[str, Any], language: str, message: str
) -> None:
    """Submitted later, 100 EUR at 1.1 would post 110 in the new currency."""
    app = _admin_app(invoicing_tenants)
    accounts = invoicing_tenants["accounts"]
    await _set_base(app, "")

    async def draft(**foreign: Any) -> dict[str, Any]:
        return await create_doc(
            app,
            JOURNAL,
            {
                "posting_date": "2026-02-10",
                "lines": [
                    {"account": str(accounts["6400"]), "debit": "110", "credit": "0", **foreign},
                    {"account": str(accounts["6300"]), "debit": "0", "credit": "110"},
                ],
            },
        )

    await draft()
    foreign = await draft(transaction_currency="EUR", transaction_amount="100", exchange_rate="1.1")
    refused = await _patch_base(app, "HUF", language=language)
    assert refused.status_code == 400, refused.text
    assert refused.json()["errors"][0]["code"] == DRAFTS
    assert refused.json()["detail"] == message
    # Writing down the currency in force changes nothing for the draft.
    await _set_base(app, "USD")
    await _set_base(app, "")

    deleted = await api_request(
        app,
        "DELETE",
        f"/api/v1/resource/{JOURNAL}/{foreign['id']}",
        json={"version": foreign["version"]},
    )
    assert deleted.status_code in (200, 204), deleted.text
    await _set_base(app, "HUF")


async def test_a_draft_invoice_takes_a_rate_against_the_new_base(
    invoicing_tenants: dict[str, Any],
) -> None:
    app = _admin_app(invoicing_tenants)
    draft = await _draft(app, currency_code="EUR", exchange_rate="390.5")
    assert draft["base_currency"] == "USD"
    await _set_base(app, "HUF")

    refused = await submit_doc(app, INVOICE, draft)
    assert refused.status_code == 400, refused.text
    assert refused.json()["errors"][0]["code"] == "invoicing.error.rate_other_base"
    assert refused.json()["detail"] == (
        "The exchange rate 390.5 was entered while the base currency was USD, and it is HUF now."
        " Save the document to clear it, then enter the EUR to HUF rate."
    )

    # What the message says to do: the right rate may be the same number.
    form = {"exchange_rate": "390.5"}
    cleared = await patch_doc(app, INVOICE, draft, form)
    assert cleared.status_code == 200, cleared.text
    assert (cleared.json()["exchange_rate"], cleared.json()["base_currency"]) == (None, "HUF")
    entered = await patch_doc(app, INVOICE, cleared.json(), form)
    assert entered.status_code == 200, entered.text
    submitted = await submit_doc(app, INVOICE, entered.json())
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["exchange_rate"] == "390.5"


async def test_a_new_rate_entered_after_the_change_is_kept(
    invoicing_tenants: dict[str, Any],
) -> None:
    app = _admin_app(invoicing_tenants)
    draft = await _draft(app, currency_code="EUR", exchange_rate="1.1")
    await _set_base(app, "HUF")

    entered = await patch_doc(app, INVOICE, draft, {"exchange_rate": "390.5"})

    assert entered.status_code == 200, entered.text
    assert (entered.json()["exchange_rate"], entered.json()["base_currency"]) == ("390.5", "HUF")


# ---------------------------------------------------------------------------
# A posting and a change at the same moment
# ---------------------------------------------------------------------------
async def test_change_waits_for_a_running_first_posting(
    invoicing_tenants: dict[str, Any], add_company: AddCompany
) -> None:
    """No settings row yet: the change may not slip in beside the posting."""
    tenant_id = invoicing_tenants["tenant_id"]
    await add_company(currency="HUF")

    async def change() -> None:
        async with _transaction() as connection:
            await _write_base(connection, tenant_id, "EUR")

    async with _transaction() as posting:
        await _post_voucher(posting, invoicing_tenants)
        task = asyncio.create_task(change())
        assert not await _settled(task)
    with pytest.raises(errors.ValidationError):
        await task
    assert await _stored(tenant_id) == "HUF"


async def test_the_first_choice_waits_for_a_running_posting(
    invoicing_tenants: dict[str, Any],
) -> None:
    """Else a second change could follow before the entry shows, and be accepted."""
    tenant_id = invoicing_tenants["tenant_id"]
    # The row exists: creating it would make the change wait anyway.
    await _set_base(_admin_app(invoicing_tenants), "")

    async def choose() -> None:
        async with _transaction() as connection:
            await _write_base(connection, tenant_id, "HUF")

    async with _transaction() as posting:
        await _post_voucher(posting, invoicing_tenants)
        task = asyncio.create_task(choose())
        assert not await _settled(task)
    await task
    assert await _stored(tenant_id) == "HUF"


async def test_a_first_posting_waits_for_a_change_that_has_not_written_yet(
    invoicing_tenants: dict[str, Any],
) -> None:
    """The change holds the blank row: the posting may not store its default over it."""
    app = _admin_app(invoicing_tenants)
    tenant_id = invoicing_tenants["tenant_id"]
    await _set_base(app, "")
    draft = await _draft(app, currency_code="EUR", exchange_rate="1.1")

    async with _transaction() as change:
        await change.execute(
            "SELECT id FROM invoicing.invoice_settings WHERE tenant_id = $1 FOR NO KEY UPDATE",
            tenant_id,
        )
        task = asyncio.create_task(submit_doc(app, INVOICE, draft))
        assert not await _settled(task)
        await _write_base(change, tenant_id, "EUR")
    response = await task

    assert response.status_code == 200, response.text
    assert response.json()["base_currency"] == "EUR"
    assert await _stored(tenant_id) == "EUR"


async def test_a_row_created_during_a_change_is_locked_before_the_ledger_is_read(
    invoicing_tenants: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The change found no row, then another transaction created it and posted.

    With a currency stored, the posting only share-locks the row, so nothing
    but the guard's own lock makes the change wait before it reads the ledger.
    """
    tenant_id = invoicing_tenants["tenant_id"]
    ensure_row = ledger_currency._ensure_row
    posting = await asyncpg.connect(admin_dsn())
    running = posting.transaction()
    posted = asyncio.Event()

    async def ensure_after_a_posting_started(connection: Any, *, tenant_id: UUID) -> None:
        monkeypatch.setattr(ledger_currency, "_ensure_row", ensure_row)
        async with _transaction() as other:
            await _write_base(other, tenant_id, "HUF")
        await running.start()
        await _post_voucher(posting, invoicing_tenants)
        posted.set()
        await ensure_row(connection, tenant_id=tenant_id)

    async def change() -> None:
        async with _transaction() as connection:
            await _write_base(connection, tenant_id, "EUR")

    monkeypatch.setattr(ledger_currency, "_ensure_row", ensure_after_a_posting_started)
    try:
        task = asyncio.create_task(change())
        await asyncio.wait_for(posted.wait(), timeout=30)
        assert not await _settled(task)
        await running.commit()
        with pytest.raises(errors.ValidationError):
            await task
    finally:
        await posting.close()
    assert await _stored(tenant_id) == "HUF"


@pytest.mark.parametrize("stored", ["", "HUF"], ids=["blank", "chosen"])
async def test_change_through_the_api_waits_for_a_running_posting(
    invoicing_tenants: dict[str, Any], add_company: AddCompany, stored: str
) -> None:
    app = _admin_app(invoicing_tenants)
    await add_company(currency="HUF")
    await _set_base(app, stored)

    async with _transaction() as posting:
        await _post_voucher(posting, invoicing_tenants)
        task = asyncio.create_task(_patch_base(app, "EUR"))
        assert not await _settled(task)
    response = await task
    # A first posting also writes the currency, which the PATCH may see as a
    # newer version of the document instead.
    assert response.status_code in ((400, 409) if stored == "" else (400,)), response.text
    assert await _stored(invoicing_tenants["tenant_id"]) == "HUF"


async def test_an_invoice_submitted_during_a_change_posts_in_the_new_currency(
    invoicing_tenants: dict[str, Any],
) -> None:
    app = _admin_app(invoicing_tenants)
    tenant_id = invoicing_tenants["tenant_id"]
    await _settings(app)
    draft = await _draft(app, currency_code="EUR", exchange_rate="1.1")
    assert draft["base_currency"] == "USD"

    async with _transaction() as change:
        await _write_base(change, tenant_id, "EUR")
        task = asyncio.create_task(submit_doc(app, INVOICE, draft))
        assert not await _settled(task)
    response = await task

    assert response.status_code == 200, response.text
    assert response.json()["base_currency"] == "EUR"
    assert response.json()["exchange_rate"] == "1"


async def test_a_waiting_journal_entry_holds_no_ledger_lock(
    invoicing_tenants: dict[str, Any],
) -> None:
    """Two first postings lock the settings first, so neither deadlocks."""
    app = _admin_app(invoicing_tenants)
    accounts = invoicing_tenants["accounts"]

    async with _transaction() as posting:
        await posting.execute("SET LOCAL deadlock_timeout = '200ms'")
        await (
            get_service_registry()
            .get("invoicing.invoices")
            .book_base_currency(
                posting,
                tenant_id=invoicing_tenants["tenant_id"],
                services=get_service_registry(),
            )
        )
        task = asyncio.create_task(_journal_entry(app, accounts))
        assert not await _settled(task)
        await asyncio.wait_for(_post_voucher(posting, invoicing_tenants), timeout=5)
    await task
