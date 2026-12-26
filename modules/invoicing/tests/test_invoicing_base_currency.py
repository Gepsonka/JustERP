"""The base currency is fixed once the ledger has entries (issue #443).

Ledger amounts are stated in the base currency and carry no mark of their
own. The first posting therefore stores the currency in Invoice Settings,
and no writer may change it afterwards: not the settings API, the resource
API, module code, or a configuration apply, and neither the company
country nor a country pack moves it. Before the first posting it stays
free to change.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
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
    seed_invoice,
    submit_doc,
)

pytestmark = pytest.mark.db

INVOICE = "invoicing.SalesInvoice"
JOURNAL = "accounting.JournalEntry"
SETTINGS = "/api/v1/settings/invoicing.InvoiceSettings"
FIXED = "invoicing.error.base_currency_fixed"
ENGLISH = (
    "The base currency cannot be changed from HUF: the ledger already has entries, and their"
    " amounts are stated in HUF. To keep the books in another currency, set up a new"
    " tenant and enter the closing balances there."
)
HUNGARIAN = (
    "Az alappénznem nem módosítható erről: HUF. A főkönyvben már vannak tételek, és az"
    " összegeik ebben a pénznemben vannak megadva. Ha a könyvelést más pénznemben kell vezetni,"
    " hozzon létre új bérlőt, és ott rögzítse a záróegyenlegeket."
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


async def test_a_journal_entry_fixes_the_currency(invoicing_tenants: dict[str, Any]) -> None:
    app = _admin_app(invoicing_tenants)
    await _journal_entry(app, invoicing_tenants["accounts"])

    assert await _stored(invoicing_tenants["tenant_id"]) == "USD"
    _assert_fixed(await _patch_base(app, "EUR"))


async def test_a_posting_by_another_module_fixes_the_currency(
    invoicing_tenants: dict[str, Any],
) -> None:
    async with _transaction() as connection:
        await _post_voucher(connection, invoicing_tenants)

    assert await _stored(invoicing_tenants["tenant_id"]) == "USD"
    _assert_fixed(await _patch_base(_admin_app(invoicing_tenants), "EUR"))


async def test_one_tenant_s_postings_leave_the_other_free(
    invoicing_tenants: dict[str, Any],
) -> None:
    await _post_invoice(_admin_app(invoicing_tenants))
    other = app_for(invoicing_tenants["other"], ("Tenant Admin",))

    await _set_base(other, "EUR")
    await _set_base(other, "HUF")
    _assert_fixed(await _patch_base(_admin_app(invoicing_tenants), "EUR"))


# ---------------------------------------------------------------------------
# What else moves the currency while Invoice Settings names none
# ---------------------------------------------------------------------------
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


async def test_entries_posted_before_invoicing_was_enabled_fix_it_on_enable(
    invoicing_tenants: dict[str, Any],
) -> None:
    tenants = invoicing_tenants
    tenant_id = tenants["tenant_id"]
    app = _admin_app(tenants)
    await _switch(tenant_id, "invoicing", "disabled")
    await _journal_entry(app, tenants["accounts"])
    # Accounting alone has no base currency to write down.
    assert await _stored(tenant_id) is None

    await _enable_invoicing(tenant_id)

    assert await _stored(tenant_id) == "USD"
    _assert_fixed(await _patch_base(app, "EUR"))


async def test_the_guard_counts_entries_without_a_stored_currency(
    invoicing_tenants: dict[str, Any],
) -> None:
    """Entries and no settings row: the currency in force is the one they are in."""
    tenants = invoicing_tenants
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
        await _write_base(connection, tenant_id, "USD")
    assert await _stored(tenant_id) == "USD"


# ---------------------------------------------------------------------------
# A posting and a change at the same moment
# ---------------------------------------------------------------------------
async def test_change_waits_for_a_running_first_posting(
    invoicing_tenants: dict[str, Any],
) -> None:
    """No settings row yet: the change may not slip in beside the posting."""
    tenant_id = invoicing_tenants["tenant_id"]

    async def change() -> None:
        async with _transaction() as connection:
            await _write_base(connection, tenant_id, "EUR")

    async with _transaction() as posting:
        await _post_voucher(posting, invoicing_tenants)
        task = asyncio.create_task(change())
        assert not await _settled(task)
    with pytest.raises(errors.ValidationError):
        await task
    assert await _stored(tenant_id) == "USD"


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
    invoicing_tenants: dict[str, Any], stored: str
) -> None:
    app = _admin_app(invoicing_tenants)
    await _set_base(app, stored)

    async with _transaction() as posting:
        await _post_voucher(posting, invoicing_tenants)
        task = asyncio.create_task(_patch_base(app, "EUR"))
        assert not await _settled(task)
    response = await task
    # A first posting also writes the currency, which the PATCH may see as a
    # newer version of the document instead.
    assert response.status_code in ((400, 409) if stored == "" else (400,)), response.text
    assert await _stored(invoicing_tenants["tenant_id"]) == (stored or "USD")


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
