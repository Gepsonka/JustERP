"""The invoicing money copies agree with the platform's rules (issue #60 review).

The module cannot import ``erp_accounting`` (strict
absence), so it carries its own rounding and base-scale helpers. These
tests import the providers in the test process only and prove the
copies agree: the same rounding grid as orders, the same base scale as
Accounting, and voucher legs the accounting posting validator accepts
unchanged.

Requires the workspace install (``uv run --all-packages``); when a
provider package is absent the module skips cleanly so the non-db CI job
still collects the directory.
"""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

import pytest
from erp_core.line_amounts import price_amounts

try:
    from erp_accounting import rules as accounting_rules
except ImportError:  # pragma: no cover - provider modules not installed
    pytest.skip(
        "needs the workspace install (uv run --all-packages): provider absent",
        allow_module_level=True,
    )

from erp_invoicing.documents import INVOICE_KINDS, SALES_INVOICE
from erp_invoicing.money import BASE_PLACES, compute_totals, round_money
from erp_invoicing.posting import PostingLeg, TaxPostingLine, _build_legs

KIND = INVOICE_KINDS[SALES_INVOICE]

AMOUNTS = ("0.005", "0.015", "2.345", "2.355", "1000", "3.085", "0.0004")
ROUNDING_RULES = ("half_up", "half_even", "up", "down")


@pytest.mark.parametrize("amount", AMOUNTS)
@pytest.mark.parametrize("rule", ROUNDING_RULES)
@pytest.mark.parametrize("places", [0, 2, 3])
def test_rounding_matches_the_shared_line_pricing(amount: str, rule: str, places: int) -> None:
    value = Decimal(amount)
    assert (
        round_money(value, places=places, rounding=rule)
        == price_amounts(Decimal(1), value, places=places, rounding=rule).gross
    )


def test_base_scale_matches_accounting() -> None:
    assert BASE_PLACES == accounting_rules.BASE_PLACES


def _legs(total: str, tax: str, rate: str, groups: list[str], currency: str) -> list[PostingLeg]:
    accounts = [uuid4() for _ in groups]
    legs = _build_legs(
        kind=KIND,
        invoice_name="SINV-PARITY",
        party="ACME",
        currency=currency,
        base_currency="USD",
        rate=Decimal(rate),
        total=Decimal(total),
        tax_total=Decimal(tax),
        groups={account: Decimal(amount) for account, amount in zip(accounts, groups, strict=True)},
        tax_lines=(TaxPostingLine(account=uuid4(), amount=Decimal(tax)),)
        if Decimal(tax) > 0
        else (),
        party_account=uuid4(),
        receivable=True,
    )
    return list(legs)


@pytest.mark.parametrize(
    ("total", "tax", "rate", "groups", "currency", "places"),
    [
        ("3", "0", "0.0067", ["1", "1", "1"], "JPY", 0),
        ("1100", "100", "0.0067", ["500", "500"], "JPY", 0),
        ("3.085", "0", "2.48", ["3.085"], "KWD", 3),
        ("100", "10", "0.9", ["90"], "USD", 2),
    ],
)
def test_voucher_legs_pass_the_accounting_validator(
    total: str, tax: str, rate: str, groups: list[str], currency: str, places: int
) -> None:
    """Every generated leg satisfies the same rule the posting service applies."""
    legs = _legs(total, tax, rate, groups, currency)
    for index, leg in enumerate(legs):
        accounting_rules.check_line_amounts(
            debit=leg.debit,
            credit=leg.credit,
            txn_currency=leg.transaction_currency,
            txn_amount=leg.transaction_amount,
            rate=leg.exchange_rate,
            account_currency=None,
            places=places,
            where=f"lines[{index}]",
            voucher="GL voucher",
        )
    assert sum(leg.debit for leg in legs) == sum(leg.credit for leg in legs)


@pytest.mark.asyncio
@pytest.mark.parametrize("places", [0, 2, 3])
@pytest.mark.parametrize("rule", ROUNDING_RULES)
@pytest.mark.parametrize("rate", ["7.5", "12.5", "7.545"])
async def test_fractional_rates_match_the_legacy_totals_exactly(
    places: int, rule: str, rate: str
) -> None:
    """The dormant engine and the old helper agree on fractional percentages."""
    from datetime import date
    from uuid import UUID

    from erp_core.tax import SimpleTaxProvider, TaxContext, TaxLineInput, calculate

    lines = [
        {"qty": "1", "rate": "1000", "tax_rate": rate},
        {"qty": "3", "rate": "333.33", "tax_rate": rate},
    ]
    legacy = compute_totals(lines, places=places, rounding=rule)
    context = TaxContext(
        tenant_id=UUID(int=0),
        transaction_kind="sale",
        document_date=date(2026, 1, 1),
        currency="EUR",
        places=places,
        rounding=rule,
    )
    engine = await calculate(
        context,
        [TaxLineInput(net_amount=amount, tax_rate=Decimal(rate)) for amount in legacy.line_amounts],
        provider=SimpleTaxProvider(),
    )
    assert str(engine.tax_total) == str(legacy.tax_total)
    assert str(engine.lines[0].rate) == rate
    assert str(engine.tax_total) == str(legacy.tax_total)
