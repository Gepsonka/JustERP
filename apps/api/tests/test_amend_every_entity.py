"""An amendment is its original, field by field, for every submittable entity (#436).

Each entity with ``submittable = True`` needs a
recipe here: a document with a non-default value in every field, taken
through submit, cancel and amend. A new submittable entity, or a new field
on one, fails these tests until the recipe covers it.
"""

from __future__ import annotations

import dataclasses
import json
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_core.db import close_pool
from erp_core.hooks import HookRegistry
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.modules.activation import plan_enable
from erp_core.modules.discovery import discover_modules, load_repo_manifests
from erp_core.modules.features import invalidate_feature_cache
from erp_core.modules.lifecycle import apply_enable_plan
from erp_core.schema import load_schema_catalog
from erp_core.testing import clear_module_enabled_cache, delete_identity_user
from pilot_fixture import ADMIN_DSN, api_request, app_for, create, make_pilot_tenant, transition

pytestmark = pytest.mark.db

ROOT = Path(__file__).resolve().parents[3]
ENTITIES: dict[str, dict[str, Any]] = {
    key: definition
    for key, definition in load_schema_catalog(
        ROOT, sorted(path.parent.name for path in ROOT.glob("modules/*/module.yaml"))
    ).items()
    if "entity" in definition
}
SUBMITTABLE = sorted(key for key, raw in ENTITIES.items() if raw.get("submittable"))

ROLES = (
    "Tenant Admin",
    "Purchase User",
    "Purchase Manager",
    "Stock Manager",
)

#: What identifies a row rather than describes the document.
ROW_COLUMNS = frozenset(
    {"id", "tenant_id", "name", "version", "owner_id"}
    | {"created_at", "created_by", "modified_at", "modified_by"}
)
#: Columns every document has besides its metadata fields.
STANDARD_COLUMNS = ROW_COLUMNS | {"docstatus", "workflow_state"}
CHILD_COLUMNS = STANDARD_COLUMNS | {"parent_id", "parent_field", "idx"}

#: ``field`` or ``table.field`` -> (value on the amendment, why it starts over).
Changed = dict[str, tuple[Any, str]]


@dataclass
class World:
    """One tenant with every module, and the masters the recipes link to."""

    app: Any
    accounts: dict[str, str]
    customer: str = ""
    supplier: str = ""
    item: str = ""
    main: str = ""
    store: str = ""

    async def new(self, entity: str, values: dict[str, Any]) -> dict[str, Any]:
        return await create(self.app, entity, values)

    async def act(self, entity: str, doc: dict[str, Any], action: str) -> dict[str, Any]:
        response = await transition(self.app, entity, doc["id"], action, doc["version"])
        assert response.status_code == 200, f"{entity} {action}: {response.text}"
        body: dict[str, Any] = response.json()
        return body

    async def submitted(self, entity: str, values: dict[str, Any]) -> dict[str, Any]:
        doc = await self.new(entity, values)
        if entity == "purchasing.PurchaseOrder":
            doc = await self.act(entity, doc, "Submit for Approval")
            return await self.act(entity, doc, "Approve")
        return await self.act(entity, doc, "submit")

    async def cancel(self, entity: str, doc: dict[str, Any]) -> dict[str, Any]:
        action = "Cancel" if entity == "purchasing.PurchaseOrder" else "cancel"
        return await self.act(entity, doc, action)


async def _delete_tenant(admin: asyncpg.Connection, tenant_id: UUID, users: list[UUID]) -> None:
    """Every row of the throwaway tenant, ledgers and frozen documents included."""
    tables = await admin.fetch(
        "SELECT format('%I.%I', c.table_schema, c.table_name) AS name"
        " FROM information_schema.columns c JOIN information_schema.tables t"
        " USING (table_schema, table_name)"
        " WHERE c.column_name = 'tenant_id' AND t.table_type = 'BASE TABLE'"
    )
    async with admin.transaction():
        await admin.execute("SET LOCAL session_replication_role = 'replica'")
        for table in tables:
            # The names come from the catalog, quoted by format('%I').
            query = f"DELETE FROM {table['name']} WHERE tenant_id = $1"  # noqa: S608
            try:
                async with admin.transaction():
                    await admin.execute(query, tenant_id)
            except asyncpg.UndefinedTableError:
                pass  # a parallel test dropped its own scratch table
        await admin.execute('DELETE FROM core."user" WHERE id = ANY($1)', users)
        await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
    for user_id in users:
        await delete_identity_user(admin, user_id)


@pytest_asyncio.fixture
async def world() -> AsyncIterator[World]:
    admin = await asyncpg.connect(ADMIN_DSN)
    shop = await make_pilot_tenant(admin, "amend", slug_prefix="amend")
    tenant_id = shop["tenant_id"]
    try:
        manifests = load_repo_manifests(ROOT / "modules")
        await apply_enable_plan(
            admin,
            tenant_id=tenant_id,
            plan=plan_enable(set(manifests) - {"core"}, set(), manifests),
            modules=dict(discover_modules()),
        )
        clear_module_enabled_cache()
        invalidate_all_cached()
        invalidate_feature_cache()
        rows = await admin.fetch(
            "SELECT account_code, id FROM accounting.account WHERE tenant_id = $1", tenant_id
        )
        world = World(
            app=app_for(shop["users"]["Tenant Admin"], ROLES),
            accounts={row["account_code"]: str(row["id"]) for row in rows},
        )
        await _seed_masters(world)
        yield world
    finally:
        try:
            await _delete_tenant(admin, tenant_id, [v["user_id"] for v in shop["users"].values()])
        finally:
            clear_module_enabled_cache()
            invalidate_all_cached()
            invalidate_feature_cache()
            await close_pool()
            await admin.close()


#: Our own details, which an invoice stores when it is submitted.
OUR_COMPANY = {
    "company_name": "Amend Kft.",
    "country": "HU",
    "address_line1": "Fő utca 1.",
    "address_line2": "A épület",
    "postal_code": "1011",
    "city": "Budapest",
    "tax_id": "12345678-2-41",
    "vat_id": "HU12345678",
    "registration_number": "01-09-123456",
    "email": "office@amend.example",
    "phone": "+36 1 234 5678",
    "website": "https://amend.example",
}


async def _seed_masters(world: World) -> None:
    run = uuid.uuid4().hex[:6]
    # A base other than the column default, so losing it would show.
    path = "/api/v1/settings/invoicing.InvoiceSettings"
    settings = await api_request(world.app, "GET", path)
    patched = await api_request(
        world.app,
        "PATCH",
        path,
        json={"version": settings.json()["version"], "base_currency": "HUF"},
    )
    assert patched.status_code == 200, patched.text
    await _seed_quote(world)
    await world.new("core.Company", OUR_COMPANY)
    await world.new(
        "payments.BankAccount",
        {
            "bank_name": "Our Bank",
            "account": world.accounts["1110"],
            "currency_code": "EUR",
            "account_number": "11773016-11111018",
            "iban": "HU42117730161111101800000000",
            "bic": "OTPVHUHB",
            "invoice_default": True,
        },
    )
    world.customer = (
        await world.new("crm.Customer", {"customer_name": f"Amend {run}", "status": "Active"})
    )["id"]
    world.supplier = (
        await world.new("purchasing.Supplier", {"supplier_name": f"Amend Supply {run}"})
    )["id"]
    world.item = (
        await world.new(
            "inventory.Item",
            {"item_code": f"AMD-{run}", "item_name": "Part", "uom": "pc", "is_stock_item": True},
        )
    )["id"]
    world.main = (await world.new("inventory.Warehouse", {"warehouse_name": f"Amend Main {run}"}))[
        "id"
    ]
    world.store = (
        await world.new("inventory.Warehouse", {"warehouse_name": f"Amend Store {run}"})
    )["id"]
    await world.submitted(
        "inventory.StockEntry",
        {
            "entry_type": "Receipt",
            "posting_date": "2026-01-05",
            "lines": [{"item": world.item, "qty": "50", "target_warehouse": world.main}],
        },
    )


async def _seed_quote(world: World) -> None:
    """A EUR quote that differs from the rate the recipes enter.

    A rate quoted again on amendment, instead of copied, would show.
    """
    currencies = {}
    for code in ("EUR", "HUF"):
        found = await api_request(
            world.app,
            "GET",
            "/api/v1/resource/masterdata.Currency",
            params={"filters": json.dumps({"field": "code", "op": "=", "value": code})},
        )
        assert found.status_code == 200, found.text
        [currency] = found.json()["items"]
        currencies[code] = currency["id"]
    await world.new(
        "masterdata.CurrencyRate",
        {
            "from_currency": currencies["EUR"],
            "to_currency": currencies["HUF"],
            "rate_date": "2026-01-01",
            "rate": "388",
        },
    )


def _order_values(world: World) -> dict[str, Any]:
    return {
        "customer": world.customer,
        "order_date": "2026-02-02",
        "delivery_date": "2026-02-20",
        "currency_code": "EUR",
        "notes": "Deliver to the back door",
        "lines": [
            {
                "item": world.item,
                "qty": "3",
                "rate": "40",
                "discount_percent": "10",
                "tax_rate": "27",
            }
        ],
    }


def _delivery_values(world: World, order: dict[str, Any]) -> dict[str, Any]:
    return {
        "customer": world.customer,
        "sales_order": order["id"],
        "posting_date": "2026-02-05",
        "warehouse": world.main,
        "currency_code": "EUR",
        "notes": "Two boxes",
        "lines": [
            {
                "item": world.item,
                "qty": "3",
                "rate": "40",
                "discount_percent": "10",
                "tax_rate": "27",
                "sales_order_line": order["lines"][0]["id"],
            }
        ],
    }


def _purchase_values(world: World) -> dict[str, Any]:
    return {
        "supplier": world.supplier,
        "order_date": "2026-02-02",
        "required_by_date": "2026-02-20",
        "currency_code": "EUR",
        "exchange_rate": "380",
        "lines": [{"item": world.item, "qty": "3", "rate": "40", "tax_rate": "27"}],
    }


def _receipt_values(world: World, order: dict[str, Any]) -> dict[str, Any]:
    return {
        "supplier": world.supplier,
        "purchase_order": order["id"],
        "posting_date": "2026-02-05",
        "warehouse": world.main,
        "lines": [
            {
                "item": world.item,
                "qty": "3",
                "rate": "40",
                "purchase_order_line": order["lines"][0]["id"],
            }
        ],
    }


def _invoice_values(world: World) -> dict[str, Any]:
    """What both invoice kinds share; EUR at its own rate, not the quote."""
    return {
        "posting_date": "2026-02-10",
        "due_date": "2026-03-10",
        "delivery_date": "2026-02-09",
        "currency_code": "EUR",
        "exchange_rate": "390.5",
        "party_country": "DE",
        "tax_country": "AT",
        "tax_number": "DE123456789",
        "party_address_line1": "Hauptstrasse 1",
        "party_address_line2": "2nd floor",
        "party_postal_code": "10115",
        "party_city": "Berlin",
        "party_address_country": "DE",
        "tax_status": "Consumer",
        "source_reference": "PO-BY-PHONE",
        "tax_account": world.accounts["2200"],
        "remarks": "Net 30",
    }


def _invoice_line(world: World) -> dict[str, Any]:
    return {
        "item": "Part",
        "item_id": world.item,
        "qty": "3",
        "uom": "box",
        "rate": "40",
        "tax_category": "standard",
        "tax_rate": "27",
    }


async def _journal_entry(world: World) -> dict[str, Any]:
    year = await world.new(
        "accounting.FiscalYear",
        {"year_name": "FY2026", "start_date": "2026-01-01", "end_date": "2026-12-31"},
    )
    foreign = {
        "transaction_currency": "EUR",
        "transaction_amount": "2",
        "exchange_rate": "390.5",
        "party_type": "Customer",
        "party": "ACME",
        "remarks": "Opening balance",
    }
    return await world.submitted(
        "accounting.JournalEntry",
        {
            "posting_date": "2026-02-10",
            "fiscal_year": year["id"],
            "remarks": "Accrual",
            "lines": [
                {"account": world.accounts["1200"], "debit": "781", **foreign},
                {"account": world.accounts["4100"], "credit": "781"},
            ],
        },
    )


async def _stock_entry(world: World) -> dict[str, Any]:
    return await world.submitted(
        "inventory.StockEntry",
        {
            "entry_type": "Transfer",
            "posting_date": "2026-02-10",
            "remarks": "To the shop",
            "lines": [
                {
                    "item": world.item,
                    "qty": "2",
                    "source_warehouse": world.main,
                    "target_warehouse": world.store,
                }
            ],
        },
    )


async def _sales_order(world: World) -> dict[str, Any]:
    quotation = await world.new(
        "sales.Quotation",
        {
            "customer": world.customer,
            "valid_until": "2027-06-30",
            "currency_code": "EUR",
            "lines": [{"item": world.item, "qty": "3", "rate": "40"}],
        },
    )
    return await world.submitted(
        "sales.SalesOrder", {**_order_values(world), "source_quotation": quotation["id"]}
    )


async def _delivery_note(world: World) -> dict[str, Any]:
    order = await world.submitted("sales.SalesOrder", _order_values(world))
    return await world.submitted("sales.DeliveryNote", _delivery_values(world, order))


async def _purchase_order(world: World) -> dict[str, Any]:
    return await world.submitted("purchasing.PurchaseOrder", _purchase_values(world))


async def _purchase_receipt(world: World) -> dict[str, Any]:
    order = await _purchase_order(world)
    return await world.submitted("purchasing.PurchaseReceipt", _receipt_values(world, order))


async def _sales_invoice(world: World) -> dict[str, Any]:
    order = await world.submitted("sales.SalesOrder", _order_values(world))
    note = await world.submitted("sales.DeliveryNote", _delivery_values(world, order))
    return await world.submitted(
        "invoicing.SalesInvoice",
        {
            **_invoice_values(world),
            "customer": "ACME",
            "customer_id": world.customer,
            "sales_order": order["id"],
            "delivery_note": note["id"],
            "lines": [
                {
                    **_invoice_line(world),
                    "discount_percent": "10",
                    "income_account": world.accounts["4100"],
                    "sales_order_line": order["lines"][0]["id"],
                    "delivery_note_line": note["lines"][0]["id"],
                }
            ],
        },
    )


async def _purchase_invoice(world: World) -> dict[str, Any]:
    order = await _purchase_order(world)
    receipt = await world.submitted("purchasing.PurchaseReceipt", _receipt_values(world, order))
    return await world.submitted(
        "invoicing.PurchaseInvoice",
        {
            **_invoice_values(world),
            "supplier": "Supply Co",
            "supplier_id": world.supplier,
            "purchase_order": order["id"],
            "purchase_receipt": receipt["id"],
            "lines": [
                {
                    **_invoice_line(world),
                    "expense_account": world.accounts["5200"],
                    "purchase_order_line": order["lines"][0]["id"],
                    "purchase_receipt_line": receipt["lines"][0]["id"],
                }
            ],
        },
    )


async def _payment_entry(world: World) -> dict[str, Any]:
    invoice = await world.submitted(
        "invoicing.PurchaseInvoice",
        {
            **_invoice_values(world),
            "supplier": "Supply Co",
            "lines": [_invoice_line(world)],
        },
    )
    bank = await world.new(
        "payments.BankAccount",
        {"bank_name": "Amend Bank", "account": world.accounts["1110"], "currency_code": "EUR"},
    )
    payment = await world.new(
        "payments.PaymentEntry",
        {
            "payment_type": "Pay",
            "party": "Supply Co",
            "posting_date": "2026-02-12",
            "payment_account": world.accounts["1110"],
            "bank_account": bank["id"],
            "amount": invoice["grand_total"],
            "currency_code": "EUR",
            "exchange_rate": "390.5",
            "reference": "TRF-1",
            "remarks": "In full",
            "allocations": [
                {
                    "invoice_type": "Purchase Invoice",
                    "invoice": invoice["id"],
                    "invoice_name": invoice["name"],
                    "allocated_amount": invoice["grand_total"],
                }
            ],
        },
    )
    await _link_statement_line(world, bank["id"], payment)
    return await world.act("payments.PaymentEntry", payment, "submit")


async def _link_statement_line(world: World, bank: str, payment: dict[str, Any]) -> None:
    """As if the payment came from a bank line; clients cannot set the link."""
    statement = await world.new(
        "payments.BankStatement",
        {
            "bank_account": bank,
            "statement_date": "2026-02-28",
            "opening_balance": "0",
            "closing_balance": "0",
        },
    )
    line = await world.new(
        "payments.BankStatementLine",
        {
            "bank_account": bank,
            "statement": statement["id"],
            "line_date": "2026-02-12",
            "description": "TRF-1",
            "amount": f"-{payment['amount']}",
            "currency_code": "EUR",
        },
    )
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.execute(
            "UPDATE payments.payment_entry SET statement_line = line.id,"
            " statement_line_fingerprint = line.fingerprint"
            " FROM payments.bank_statement_line line WHERE line.id = $1 AND payment_entry.id = $2",
            UUID(line["id"]),
            UUID(payment["id"]),
        )
    finally:
        await admin.close()


@dataclass(frozen=True)
class Recipe:
    #: Creates and submits the document to be amended.
    submitted: Callable[[World], Awaitable[dict[str, Any]]]
    #: Fields the amendment is meant to start over, and why.
    changed: Changed
    #: Fields that hold their default on the original too, and why
    #: (``table.field`` for a row's).
    left_default: dict[str, str]
    #: Fields above the level that roles may read, and where their amendment is tested.
    unreadable: dict[str, str] = dataclasses.field(default_factory=dict)


FULFILMENT = "the lifecycle moves the status; a new draft starts as Draft"
STOCK_POSTING = "links the stock posted on submit; a draft has posted none"
LATEST_RATE = "who approves goes by the latest quote, not by a rate from the past (#426)"
TAX_ACCOUNT = "resolved and stamped on the tax rows by the submit"
STORED_ON_SUBMIT = "the submit stores it, so a new draft has none yet (#527)"
#: What the submit stores on every invoice, and what only a sales invoice says.
STORED: Changed = dict.fromkeys(
    (
        "base_tax_total",
        "tax_breakdown.base_tax_amount",
        "company_id",
        "company_name",
        *(f"company_{field}" for field in OUR_COMPANY if field != "company_name"),
    ),
    (None, STORED_ON_SUBMIT),
)
STORED_BANK: Changed = {
    f"company_bank_{name}": (None, STORED_ON_SUBMIT)
    for name in ("name", "account_number", "iban", "bic")
}
INVOICE_DEFAULTS = {
    "outstanding_amount": "open amount: nothing is owed on a cancelled invoice",
    "lines.reverse_charge": "only a country's tax module knows it, and none is enabled here",
}

RECIPES: dict[str, Recipe] = {
    "accounting.JournalEntry": Recipe(
        _journal_entry,
        {},
        {"is_closing_entry": "only the fiscal year close sets it, never a client"},
    ),
    "inventory.StockEntry": Recipe(_stock_entry, {}, {}),
    "sales.SalesOrder": Recipe(_sales_order, {"status": ("Draft", FULFILMENT)}, {}),
    "sales.DeliveryNote": Recipe(_delivery_note, {"stock_entry": (None, STOCK_POSTING)}, {}),
    "purchasing.PurchaseOrder": Recipe(
        _purchase_order,
        {"status": ("Draft", FULFILMENT), "exchange_rate": ("388.000000", LATEST_RATE)},
        {},
    ),
    "purchasing.PurchaseReceipt": Recipe(
        _purchase_receipt, {"stock_entry": (None, STOCK_POSTING)}, {}
    ),
    "invoicing.SalesInvoice": Recipe(
        _sales_invoice,
        {
            "status": ("Draft", FULFILMENT),
            "tax_breakdown.tax_account": (None, TAX_ACCOUNT),
            **STORED,
            **STORED_BANK,
        },
        INVOICE_DEFAULTS,
    ),
    "invoicing.PurchaseInvoice": Recipe(
        _purchase_invoice,
        {
            "status": ("Draft", FULFILMENT),
            "tax_breakdown.tax_account": (None, TAX_ACCOUNT),
            **STORED,
        },
        INVOICE_DEFAULTS,
    ),
    "payments.PaymentEntry": Recipe(
        _payment_entry,
        {"status": ("Draft", FULFILMENT)},
        {"unallocated_amount": "open amount: the payment is allocated in full"},
        {"statement_line_fingerprint": "test_payments_statement_correction.py"},
    ),
}


def _value(value: Any) -> Any:
    """Compare amounts by value: a recomputed 120 may read back as 120.00."""
    if isinstance(value, str):
        try:
            return Decimal(value)
        except InvalidOperation:
            return value
    return value


def _is_default(value: Any, field: dict[str, Any]) -> bool:
    default = field.get("default", field.get("column", {}).get("default"))
    if value in (None, "", False):
        return True
    if default is None:
        return isinstance(_value(value), Decimal) and _value(value) == 0
    return bool(_value(value) == _value(str(default) if isinstance(default, int) else default))


def _without(row: dict[str, Any], ignored: frozenset[str]) -> dict[str, Any]:
    return {key: _value(value) for key, value in row.items() if key not in ignored}


def _spy_on_new_documents(monkeypatch: pytest.MonkeyPatch, wanted: str) -> list[frozenset[str]]:
    """``ctx.provided_fields`` of every new ``wanted`` document from here on."""
    seen: list[frozenset[str]] = []
    dispatch = HookRegistry.dispatch

    async def spy(
        self: HookRegistry, entity: str, event: Any, doc: Any, ctx: Any, **options: Any
    ) -> None:
        if (entity, event) == (wanted, "before_insert"):
            seen.append(ctx.provided_fields)
        await dispatch(self, entity, event, doc, ctx, **options)

    monkeypatch.setattr(HookRegistry, "dispatch", spy)
    return seen


def test_every_submittable_entity_has_a_recipe() -> None:
    assert set(SUBMITTABLE) == set(RECIPES)


@pytest.mark.parametrize("entity", SUBMITTABLE)
async def test_amendment_matches_its_original(
    world: World, entity: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    recipe = RECIPES[entity]
    fields = {item["name"]: item for item in ENTITIES[entity]["fields"]}
    assert {name for name in fields if fields[name].get("permlevel")} == set(recipe.unreadable)
    fields = {name: item for name, item in fields.items() if name not in recipe.unreadable}
    cancelled = await world.cancel(entity, await recipe.submitted(world))

    provided = _spy_on_new_documents(monkeypatch, entity)

    amended = await world.act(entity, cancelled, "amend")

    # Hooks are told everything that is copied, rows too, so none defaults it.
    assert provided == [
        {
            name
            for name, field in fields.items()
            if cancelled[name] not in (None, "", [])
            and (field["type"] == "table" or not field.get("read_only"))
        }
    ]
    assert amended["name"] == f"{cancelled['name']}-1"
    assert amended["docstatus"] == 0
    assert set(amended) - STANDARD_COLUMNS == set(fields)
    untested = {
        name
        for name, field in fields.items()
        if field["type"] != "table" and _is_default(cancelled[name], field)
    }
    assert untested == {name for name in recipe.left_default if "." not in name}
    for name, field in fields.items():
        if name in recipe.changed:
            expected, reason = recipe.changed[name]
            assert amended[name] == expected, f"{name}: {reason}"
        elif field["type"] == "table":
            _compare_rows(name, field, recipe, cancelled[name], amended[name])
        else:
            assert _value(amended[name]) == _value(cancelled[name]), name


def _compare_rows(
    table: str,
    field: dict[str, Any],
    recipe: Recipe,
    original: list[dict[str, Any]],
    amended: list[dict[str, Any]],
) -> None:
    ignored = CHILD_COLUMNS - {"idx"}
    changed = {
        key.removeprefix(f"{table}."): value
        for key, value in recipe.changed.items()
        if key.startswith(f"{table}.")
    }
    for name, (expected, reason) in changed.items():
        assert [row[name] for row in amended] == [expected] * len(original), reason
    skipped = ignored | set(changed)
    assert [_without(row, skipped) for row in amended] == [
        _without(row, skipped) for row in original
    ], table
    if field.get("read_only"):
        return  # server-computed rows: compared, but not the recipe's to fill
    untested = {
        f"{table}.{child['name']}"
        for child in ENTITIES[field["target"]]["fields"]
        if all(_is_default(row[child["name"]], child) for row in original)
    }
    assert untested == {name for name in recipe.left_default if name.startswith(f"{table}.")}
