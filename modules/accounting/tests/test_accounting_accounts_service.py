"""The ``accounting.accounts`` service (issue #348).

Invoicing and payments validate and pick their posting accounts through
this service instead of reading ``accounting.account`` and
``accounting.gl_entry``. It is covered directly: batched lookups (live
accounts only, tenant-confined), the role fallback with every filter,
and a voucher's party leg; plus its registration under the feature id.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import asyncpg
import pytest
from erp_accounting.accounts import ACCOUNTS_SERVICE, AccountsService
from erp_accounting.service import PostingService
from test_accounting_helpers import ADMIN_DSN, app_for, create_doc

pytestmark = pytest.mark.db

ACCOUNT = "accounting.Account"


async def _chart(app: Any) -> dict[str, str]:
    specs = {
        "receivable": {
            "account_code": "AS-1100",
            "account_name": "Debtors EUR",
            "root_type": "Asset",
            "account_type": "receivable",
            "currency": "EUR",
        },
        "receivable_any": {
            "account_code": "AS-1200",
            "account_name": "Debtors",
            "root_type": "Asset",
            "account_type": "receivable",
        },
        "income": {"account_code": "AS-4000", "account_name": "Sales", "root_type": "Income"},
        "group": {
            "account_code": "AS-1000",
            "account_name": "Current assets",
            "root_type": "Asset",
            "is_group": True,
        },
    }
    return {key: (await create_doc(app, ACCOUNT, spec))["id"] for key, spec in specs.items()}


async def test_accounts_reads_many_live_accounts_in_one_call(
    accounting_tenants: dict[str, Any],
) -> None:
    app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    tenant_id = accounting_tenants["tenant_id"]
    chart = await _chart(app)
    service = AccountsService()
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        found = await service.accounts(
            admin,
            tenant_id=tenant_id,
            ids=[UUID(chart["receivable"]), UUID(chart["group"]), UUID(int=5)],
        )
        assert set(found) == {UUID(chart["receivable"]), UUID(chart["group"])}
        debtors = found[UUID(chart["receivable"])]
        assert (debtors.account_type, debtors.root_type, debtors.currency) == (
            "receivable",
            "Asset",
            "EUR",
        )
        assert not debtors.is_group
        assert not debtors.disabled
        assert found[UUID(chart["group"])].is_group
        # Another tenant sees none of them.
        other = accounting_tenants["other"]["tenant_id"]
        assert await service.accounts(admin, tenant_id=other, ids=[UUID(chart["income"])]) == {}
        assert await service.accounts(admin, tenant_id=tenant_id, ids=[]) == {}
    finally:
        await admin.close()


async def test_first_leaf_applies_every_filter(accounting_tenants: dict[str, Any]) -> None:
    app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    tenant_id = accounting_tenants["tenant_id"]
    chart = await _chart(app)
    service = AccountsService()
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        # Lowest account code first; a group is never a candidate.
        assert await service.first_leaf(
            admin, tenant_id=tenant_id, account_type="receivable"
        ) == UUID(chart["receivable"])
        # A currency admits accounts kept in it or in none.
        assert await service.first_leaf(
            admin, tenant_id=tenant_id, account_type="receivable", currency="usd"
        ) == UUID(chart["receivable_any"])
        assert await service.first_leaf(admin, tenant_id=tenant_id, root_type="Income") == UUID(
            chart["income"]
        )
        assert await service.first_leaf(admin, tenant_id=tenant_id, account_code="AS-4000") == UUID(
            chart["income"]
        )
        # None of the test accounts is a seeded system account.
        assert (
            await service.first_leaf(
                admin, tenant_id=tenant_id, account_code="AS-4000", system_only=True
            )
            is None
        )
        assert await service.first_leaf(admin, tenant_id=tenant_id, account_type="tax") is None
    finally:
        await admin.close()


async def test_party_posting_returns_the_vouchers_first_party_leg(
    accounting_tenants: dict[str, Any],
) -> None:
    app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    tenant_id = accounting_tenants["tenant_id"]
    chart = await _chart(app)
    voucher_id = uuid4()
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        async with admin.transaction():
            await PostingService().post_voucher(
                admin,
                tenant_id=tenant_id,
                voucher_type="invoicing.SalesInvoice",
                voucher_id=voucher_id,
                posting_date=date(2026, 2, 1),
                lines=[
                    {
                        "account": chart["receivable_any"],
                        "debit": "120",
                        "credit": "0",
                        "party_type": "crm.Customer",
                        "party": "C-1",
                    },
                    {"account": chart["income"], "debit": "0", "credit": "120"},
                ],
            )
        service = AccountsService()
        posted = await service.party_posting(
            admin,
            tenant_id=tenant_id,
            source_entity="invoicing.SalesInvoice",
            source_id=voucher_id,
        )
        assert posted is not None
        assert posted.account == UUID(chart["receivable_any"])
        assert (posted.debit, posted.credit) == (Decimal(120), Decimal(0))
        assert (
            await service.party_posting(
                admin,
                tenant_id=tenant_id,
                source_entity="invoicing.SalesInvoice",
                source_id=uuid4(),
            )
            is None
        )
    finally:
        await admin.close()


async def test_accounts_service_is_provided_under_its_feature_id(
    accounting_tenants: dict[str, Any],
) -> None:
    from erp_core.sdk import build_engine_registries

    registries = await build_engine_registries()
    assert isinstance(registries.services.optional(ACCOUNTS_SERVICE), AccountsService)
    assert ACCOUNTS_SERVICE == "accounting.accounts"


class _Counting:
    """Count the queries a service sends through one connection."""

    def __init__(self, connection: asyncpg.Connection) -> None:
        self.connection = connection
        self.queries = 0

    def __getattr__(self, name: str) -> Any:
        attribute = getattr(self.connection, name)
        if name not in {"fetch", "fetchrow", "fetchval", "execute"}:
            return attribute

        async def counted(*args: Any, **kwargs: Any) -> Any:
            self.queries += 1
            return await attribute(*args, **kwargs)

        return counted


async def test_another_tenant_sees_no_leaf_and_no_party_leg(
    accounting_tenants: dict[str, Any],
) -> None:
    """Tenant B, with its own chart, never reaches tenant A's accounts or ledger."""
    app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    tenant_id = accounting_tenants["tenant_id"]
    other = accounting_tenants["other"]
    other_app = app_for(other, ("Tenant Admin",))
    chart = await _chart(app)
    await create_doc(
        other_app,
        ACCOUNT,
        {"account_code": "BS-9000", "account_name": "B only", "root_type": "Expense"},
    )
    voucher_id = uuid4()
    service = AccountsService()
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        async with admin.transaction():
            await PostingService().post_voucher(
                admin,
                tenant_id=tenant_id,
                voucher_type="invoicing.SalesInvoice",
                voucher_id=voucher_id,
                posting_date=date(2026, 2, 1),
                lines=[
                    {
                        "account": chart["receivable_any"],
                        "debit": "5",
                        "credit": "0",
                        "party_type": "crm.Customer",
                        "party": "C-1",
                    },
                    {"account": chart["income"], "debit": "0", "credit": "5"},
                ],
            )
        other_id = other["tenant_id"]
        assert (
            await service.first_leaf(admin, tenant_id=other_id, account_type="receivable") is None
        )
        assert await service.first_leaf(admin, tenant_id=other_id, account_code="AS-4000") is None
        assert (
            await service.party_posting(
                admin,
                tenant_id=other_id,
                source_entity="invoicing.SalesInvoice",
                source_id=voucher_id,
            )
            is None
        )
    finally:
        await admin.close()


async def test_accounts_reads_many_ids_in_one_query(accounting_tenants: dict[str, Any]) -> None:
    app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    tenant_id = accounting_tenants["tenant_id"]
    chart = await _chart(app)
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        counting = _Counting(admin)
        connection: Any = counting
        found = await AccountsService().accounts(
            connection, tenant_id=tenant_id, ids=[UUID(value) for value in chart.values()]
        )
        assert len(found) == len(chart)
        assert counting.queries == 1
    finally:
        await admin.close()
