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

from erp_invoicing.kinds import INVOICE_KINDS, SALES_INVOICE
from erp_invoicing.money import BASE_PLACES, round_money
from erp_invoicing.posting import PostingLeg, TaxPostingLine, _base_tax, _build_legs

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
    tax_lines = (
        (TaxPostingLine(row=uuid4(), account=uuid4(), amount=Decimal(tax)),)
        if Decimal(tax) > 0
        else ()
    )
    legs = _build_legs(
        kind=KIND,
        invoice_name="SINV-PARITY",
        party="ACME",
        currency=currency,
        base_currency="USD",
        rate=Decimal(rate),
        total=Decimal(total),
        base_tax=_base_tax(tax_lines, tax_total=Decimal(tax), rate=Decimal(rate)),
        groups={account: Decimal(amount) for account, amount in zip(accounts, groups, strict=True)},
        tax_lines=tax_lines,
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
async def test_the_simple_provider_taxes_like_the_shared_line_pricing(
    places: int, rule: str, rate: str
) -> None:
    """A manual line and an order's line get the same tax, fractional rates included."""
    from datetime import date
    from uuid import UUID

    from erp_core.tax import SimpleTaxProvider, TaxContext, TaxLineInput, calculate

    lines = [
        price_amounts(
            Decimal(qty), Decimal(price), tax_rate=Decimal(rate), places=places, rounding=rule
        )
        for qty, price in (("1", "1000"), ("3", "333.33"))
    ]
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
        [TaxLineInput(net_amount=line.net, tax_rate=Decimal(rate)) for line in lines],
        provider=SimpleTaxProvider(),
    )
    assert [str(line.tax_amount) for line in engine.lines] == [str(line.tax) for line in lines]
    assert str(engine.lines[0].rate) == rate


def test_reverse_charge_is_no_part_of_the_charged_base_tax() -> None:
    charged = [
        TaxPostingLine(row=uuid4(), account=uuid4(), amount=Decimal("0.10")) for _ in range(3)
    ]
    reverse = TaxPostingLine(row=uuid4(), account=uuid4(), amount=Decimal(27), self_assessed=True)
    exempt = TaxPostingLine(row=uuid4(), account=uuid4(), amount=Decimal(0))

    tax = _base_tax([*charged, reverse, exempt], tax_total=Decimal("0.30"), rate=Decimal("1.05"))

    # 0.30 at 1.05 is 0.315: 32 cents once, not three times 10 or 11.
    assert tax.charged == 32
    assert sum(tax.rows[line.row] for line in charged) == 32
    assert tax.rows[reverse.row] == 2835
    assert exempt.row not in tax.rows
