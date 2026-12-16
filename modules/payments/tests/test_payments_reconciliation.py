"""Reconciliation summary degradation tests (issue #61)."""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

import pytest
from erp_payments.matching import reconciliation_summary


class _MissingServices:
    def optional(self, name: str) -> None:
        del name


class _CurrencyService:
    def __init__(self, places: int) -> None:
        self.places = places

    async def currency_info(
        self,
        connection: object,
        *,
        tenant_id: UUID,
        features: object,
        code: str,
        services: object = None,
    ) -> tuple[int, str]:
        """Mirror ``invoicing.invoices``: the caller passes its registry along."""
        del connection, tenant_id, features, code, services
        return self.places, "half_up"


class _CurrencyServices:
    def __init__(self, places: int) -> None:
        self.service = _CurrencyService(places)

    def optional(self, name: str) -> object | None:
        return self.service if name == "invoicing.invoices" else None


async def test_missing_gl_service_reports_unavailable_not_zero() -> None:
    context = {
        "bank_account": {
            "account": "00000000-0000-0000-0000-000000000001",
            "currency_code": "USD",
        },
        "statement": {"closing_balance": "10.00", "statement_date": "2026-02-28"},
        "unmatched_amount": "10.00",
    }
    summary = await reconciliation_summary(
        None,  # type: ignore[arg-type]
        tenant_id=UUID("11111111-1111-1111-1111-111111111111"),
        context=context,
        features=None,
        services=_MissingServices(),
    )
    assert summary["gl_available"] is False
    assert summary["gl_balance"] is None
    assert summary["difference"] is None
    assert summary["unavailable_reason"] == "accounting.posting is unavailable"


@pytest.mark.parametrize(
    ("currency", "places"),
    [("USD", 2), ("JPY", 0), ("KWD", 3)],
)
async def test_closing_balance_uses_bank_currency_places(currency: str, places: int) -> None:
    context = {
        "bank_account": {
            "account": "00000000-0000-0000-0000-000000000001",
            "currency_code": currency,
        },
        "statement": {"closing_balance": "10.00", "statement_date": "2026-02-28"},
        "unmatched_amount": "10.00",
    }
    summary = await reconciliation_summary(
        None,  # type: ignore[arg-type]
        tenant_id=UUID("11111111-1111-1111-1111-111111111111"),
        context=context,
        features=None,
        services=_CurrencyServices(places),
    )
    assert summary["places"] == places
    assert summary["statement_closing_balance"] == format(
        Decimal("10.00").quantize(Decimal(1).scaleb(-places)), "f"
    )
