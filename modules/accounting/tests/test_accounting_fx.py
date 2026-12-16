"""Masterdata currency-path tests (issue #59 review, tests item 6).

With masterdata enabled, transaction amounts validate against their
currency's own places (JPY 0, KWD 3, USD 2): a 1000 JPY leg at 0.0067
posts against a 6.70 base leg, and a 3-place KWD leg balances against
2-place counter-legs. Unknown codes are refused; the suite also covers
`_currency_places` and the code check directly.
"""

from __future__ import annotations

from typing import Any

import asyncpg
import pytest
from erp_accounting.rules import currency_places
from test_accounting_helpers import app_for, create_doc, submit_entry

pytestmark = pytest.mark.db

ACCOUNT = "accounting.Account"
ENTRY = "accounting.JournalEntry"


async def _submit(app: Any, entry: dict[str, Any]) -> Any:
    return await submit_entry(app, ENTRY, entry)


async def test_jpy_and_kwd_legs_post_against_base_scale(
    fx_tenant: dict[str, Any],
) -> None:
    app = app_for(fx_tenant["users"]["admin"], ("Tenant Admin",))
    jpy_cash = await create_doc(
        app,
        ACCOUNT,
        {
            "account_code": "J-1010",
            "account_name": "Yen cash",
            "root_type": "Asset",
            "currency": "JPY",
        },
    )
    income = await create_doc(
        app, ACCOUNT, {"account_code": "J-4000", "account_name": "Sales", "root_type": "Income"}
    )
    entry = await create_doc(
        app,
        ENTRY,
        {
            "posting_date": "2026-02-01",
            "lines": [
                {
                    "account": jpy_cash["id"],
                    "debit": "6.70",
                    "credit": "0",
                    "transaction_currency": "JPY",
                    "transaction_amount": "1000",
                    "exchange_rate": "0.0067",
                },
                {"account": income["id"], "debit": "0", "credit": "6.70"},
            ],
        },
    )
    submit = await _submit(app, entry)
    assert submit.status_code == 200, submit.text

    kwd_cash = await create_doc(
        app,
        ACCOUNT,
        {
            "account_code": "J-1020",
            "account_name": "Dinar cash",
            "root_type": "Asset",
            "currency": "KWD",
        },
    )
    entry2 = await create_doc(
        app,
        ENTRY,
        {
            "posting_date": "2026-02-01",
            "lines": [
                {
                    "account": kwd_cash["id"],
                    "debit": "3.06",
                    "credit": "0",
                    "transaction_currency": "KWD",
                    "transaction_amount": "1.234",
                    "exchange_rate": "2.48",
                },
                {"account": income["id"], "debit": "0", "credit": "3.06"},
            ],
        },
    )
    submit2 = await _submit(app, entry2)
    assert submit2.status_code == 200, submit2.text

    # Unknown codes are refused once the feature is on.
    entry3 = await create_doc(
        app,
        ENTRY,
        {
            "posting_date": "2026-02-01",
            "lines": [
                {
                    "account": income["id"],
                    "debit": "10",
                    "credit": "0",
                    "transaction_currency": "XXQ",
                    "transaction_amount": "10",
                    "exchange_rate": "1",
                },
                {"account": jpy_cash["id"], "debit": "0", "credit": "10"},
            ],
        },
    )
    submit3 = await _submit(app, entry3)
    assert submit3.status_code == 400, submit3.text


async def test_currency_places_lookup(fx_tenant: dict[str, Any]) -> None:
    import os

    from erp_core.db import engine_transaction_for_job
    from erp_core.sdk import build_engine_registries

    registries = await build_engine_registries()

    tenant_id = fx_tenant["tenant_id"]
    engine_dsn = os.environ.get(
        "ENGINE_DATABASE_URL",
        "postgresql://erp_engine:postgres@127.0.0.1:55433/justerp",
    )
    pool = await asyncpg.create_pool(engine_dsn, min_size=1, max_size=2, statement_cache_size=0)
    try:
        async with engine_transaction_for_job(tenant_id=tenant_id, pool=pool) as tx:
            # One masterdata.currency call for every code; unknown codes are absent.
            places = await currency_places(
                tx.connection,
                tenant_id=tenant_id,
                codes=["JPY", "kwd", "XXQ"],
                services=registries.services,
            )
            assert places == {"JPY": 0, "KWD": 3}
    finally:
        await pool.close()


async def test_currency_places_without_the_masterdata_provider_skips() -> None:
    """No ``masterdata.currency`` in the caller's registry: ``None``, no query (§9.12)."""
    from uuid import uuid4

    from erp_accounting.rules import txn_places
    from erp_core.services import ServiceRegistry

    class _NoQueries:
        def __getattr__(self, name: str) -> object:
            raise AssertionError(f"unexpected database call: {name}")

    empty = ServiceRegistry()
    empty.freeze()
    connection: Any = _NoQueries()
    known = await currency_places(connection, tenant_id=uuid4(), codes=["JPY"], services=empty)
    assert known is None
    assert txn_places(txn_currency="JPY", validate_currency=True, known=known) == 2
