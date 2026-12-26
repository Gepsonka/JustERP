"""Posting-contract tests (issue #59 review, tests item 5).

`PostingService.post_voucher` — the entry point invoices and payments
(issues #60/#61) will use — runs directly here: balanced and mapping
legs post, and every refusal (partial, unbalanced, group, disabled,
closed period, off-year, line cap, NaN) raises a 400 ValidationError,
never a raw database error. Callers pass plain mappings, so no
`erp_accounting` import is needed where the module is absent.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any
from uuid import uuid4

import asyncpg
import pytest
from erp_accounting import rules
from erp_accounting.service import PostingService
from erp_core import errors
from test_accounting_helpers import ADMIN_DSN, api_request, app_for, create_doc

pytestmark = pytest.mark.db

ACCOUNT = "accounting.Account"


async def _accounts(app: Any) -> tuple[str, str]:
    cash = await create_doc(
        app, ACCOUNT, {"account_code": "S-1000", "account_name": "Cash", "root_type": "Asset"}
    )
    income = await create_doc(
        app, ACCOUNT, {"account_code": "S-4000", "account_name": "Sales", "root_type": "Income"}
    )
    return cash["id"], income["id"]


def _legs(cash: str, income: str, debit: Any = "100", credit: Any = "100") -> list[dict[str, Any]]:
    return [
        {"account": cash, "debit": debit, "credit": "0"},
        {"account": income, "debit": "0", "credit": credit},
    ]


async def _posted_gl(admin: asyncpg.Connection, **kwargs: Any) -> Any:
    """One atomic post_gl_voucher call (same transaction rule)."""
    from erp_accounting.service import post_gl_voucher as _post

    async with admin.transaction():
        return await _post(admin, **kwargs)


async def _posted(admin: asyncpg.Connection, service: PostingService, **kwargs: Any) -> Any:
    """One atomic post_voucher call: the contract needs the caller's transaction."""
    async with admin.transaction():
        return await service.post_voucher(admin, **kwargs)


async def test_post_voucher_contract(
    accounting_tenants: dict[str, Any],
) -> None:
    admin_app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    tenant_id = accounting_tenants["tenant_id"]
    cash, income = await _accounts(admin_app)
    service = PostingService()
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        posted = await _posted(
            admin,
            service,
            tenant_id=tenant_id,
            voucher_type="sales.SalesInvoice",
            voucher_id=uuid4(),
            posting_date=date(2026, 2, 1),
            lines=_legs(cash, income),
        )
        assert len(posted) == 2
        count = await admin.fetchval(
            "SELECT count(*) FROM accounting.gl_entry WHERE tenant_id = $1", tenant_id
        )
        assert int(count) == 2

        # Partial and unbalanced vouchers refuse before anything posts.
        for bad in (
            [{"account": cash, "debit": "100", "credit": "0"}],
            _legs(cash, income, debit="100", credit="90"),
        ):
            with pytest.raises(errors.ValidationError):
                await _posted(
                    admin,
                    service,
                    tenant_id=tenant_id,
                    voucher_type="sales.SalesInvoice",
                    voucher_id=uuid4(),
                    posting_date=date(2026, 2, 1),
                    lines=bad,
                )
        assert int(await admin.fetchval("SELECT count(*) FROM accounting.gl_entry")) >= 2

        # NaN without any currency reaches the Python gate, not the DB CHECK.
        with pytest.raises(errors.ValidationError):
            await _posted_gl(
                admin,
                tenant_id=tenant_id,
                voucher_type="sales.SalesInvoice",
                voucher_id=uuid4(),
                posting_date=date(2026, 2, 1),
                lines=[
                    {"account": cash, "debit": Decimal("NaN"), "credit": Decimal(0)},
                    {"account": income, "debit": Decimal(0), "credit": Decimal(100)},
                ],
            )

        # The line cap refuses before any validation or write.
        many = [
            {"account": cash if index % 2 == 0 else income, "debit": "1", "credit": "0"}
            if index % 2 == 0
            else {"account": income, "debit": "0", "credit": "1"}
            for index in range(1001)
        ]
        with pytest.raises(errors.ValidationError, match="1000"):
            await _posted(
                admin,
                service,
                tenant_id=tenant_id,
                voucher_type="sales.SalesInvoice",
                voucher_id=uuid4(),
                posting_date=date(2026, 2, 1),
                lines=many,
            )
    finally:
        await admin.close()


async def test_post_voucher_account_and_period_rules(
    accounting_tenants: dict[str, Any],
) -> None:
    admin_app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    manager_app = app_for(accounting_tenants["users"]["manager"], ("Accounts Manager",))
    tenant_id = accounting_tenants["tenant_id"]
    group = await create_doc(
        admin_app,
        ACCOUNT,
        {
            "account_code": "G-1000",
            "account_name": "Group",
            "root_type": "Asset",
            "is_group": True,
        },
    )
    cash, income = await _accounts(admin_app)
    service = PostingService()
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        for account_id in (group["id"], "00000000-0000-0000-0000-000000000000"):
            with pytest.raises(errors.ValidationError):
                await _posted(
                    admin,
                    service,
                    tenant_id=tenant_id,
                    voucher_type="sales.SalesInvoice",
                    voucher_id=uuid4(),
                    posting_date=date(2026, 2, 1),
                    lines=[
                        {"account": account_id, "debit": "10", "credit": "0"},
                        {"account": income, "debit": "0", "credit": "10"},
                    ],
                )
        patched = await api_request(
            admin_app,
            "PATCH",
            f"/api/v1/resource/{ACCOUNT}/{cash}",
            json={"version": 1, "disabled": True},
        )
        assert patched.status_code == 200, patched.text
        with pytest.raises(errors.ValidationError):
            await _posted(
                admin,
                service,
                tenant_id=tenant_id,
                voucher_type="sales.SalesInvoice",
                voucher_id=uuid4(),
                posting_date=date(2026, 2, 1),
                lines=_legs(cash, income, debit="10", credit="10"),
            )

        cash2 = await create_doc(
            admin_app,
            ACCOUNT,
            {"account_code": "G-1100", "account_name": "Cash 2", "root_type": "Asset"},
        )
        year = await create_doc(
            admin_app,
            "accounting.FiscalYear",
            {"year_name": "FY26", "start_date": "2026-01-01", "end_date": "2026-12-31"},
        )
        await api_request(
            manager_app, "POST", f"/api/v1/accounting/periods/generate?fiscal_year={year['id']}"
        )
        periods = await api_request(
            admin_app, "GET", "/api/v1/resource/accounting.FiscalPeriod?limit=100"
        )
        january = next(row for row in periods.json()["items"] if row["period_name"] == "2026-01")
        shut = await api_request(
            manager_app, "POST", f"/api/v1/accounting/periods/{january['id']}/close"
        )
        assert shut.status_code == 200, shut.text
        with pytest.raises(errors.ValidationError, match="closed") as closed:
            await _posted(
                admin,
                service,
                tenant_id=tenant_id,
                voucher_type="sales.SalesInvoice",
                voucher_id=uuid4(),
                posting_date=date(2026, 1, 10),
                lines=_legs(cash2["id"], income, debit="10", credit="10"),
            )
        assert closed.value.code == "accounting.error.closed_period"
        assert closed.value.params == {"date": "2026-01-10"}
        with pytest.raises(errors.ValidationError, match="fiscal year"):
            await _posted(
                admin,
                service,
                tenant_id=tenant_id,
                voucher_type="sales.SalesInvoice",
                voucher_id=uuid4(),
                posting_date=date(2025, 6, 1),
                lines=_legs(cash2["id"], income, debit="10", credit="10"),
            )
    finally:
        await admin.close()


async def test_an_account_deleted_while_posting_is_a_400(
    accounting_tenants: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The account passes the check and is gone at the insert: its foreign key refuses it."""
    admin_app = app_for(accounting_tenants["users"]["admin"], ("Tenant Admin",))
    tenant_id = accounting_tenants["tenant_id"]
    _, income = await _accounts(admin_app)

    async def passes(*_: Any, **__: Any) -> None:
        return None

    monkeypatch.setattr(rules, "check_postable_account", passes)
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        with pytest.raises(errors.ValidationError) as refused:
            await _posted(
                admin,
                PostingService(),
                tenant_id=tenant_id,
                voucher_type="sales.SalesInvoice",
                voucher_id=uuid4(),
                posting_date=date(2026, 2, 1),
                lines=_legs(str(uuid4()), income),
            )
    finally:
        await admin.close()
    message = "Invalid GL voucher: a linked account or fiscal year no longer exists"
    assert str(refused.value) == message
    assert refused.value.field_errors == [{"field": "lines", "message": message}]
