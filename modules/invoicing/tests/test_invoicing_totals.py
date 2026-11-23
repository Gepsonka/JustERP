"""Pure invoice-money tests (issue #60).

The line/tax/total math and the base-currency allocation are pure
functions, so they are tested without a database: rounding follows the
invoice currency's own places (JPY 0, KWD 3, USD 2), the totals are the
sums of the rounded lines, and the ledger allocation always adds up to
the voucher total in whole cents.
"""

from __future__ import annotations

from decimal import Decimal

from erp_invoicing.money import allocate_cents, compute_totals, round_money


def test_totals_price_lines_and_tax_in_currency_places() -> None:
    totals = compute_totals(
        [
            {"qty": "2", "rate": "100", "tax_rate": "10"},
            {"qty": "1", "rate": Decimal("49.5"), "tax_rate": "0"},
        ],
        places=2,
    )
    assert totals.line_amounts == (Decimal("200.00"), Decimal("49.50"))
    assert totals.subtotal == Decimal("249.50")
    assert totals.tax_total == Decimal("20.00")
    assert totals.grand_total == Decimal("269.50")


def test_jpy_rounds_to_whole_yen_and_kwd_keeps_three_places() -> None:
    jpy = compute_totals(
        [{"qty": "3", "rate": "333.33", "tax_rate": "10"}], places=0, rounding="half_up"
    )
    assert jpy.line_amounts == (Decimal("1000"),)
    assert jpy.tax_total == Decimal("100")
    assert jpy.grand_total == Decimal("1100")

    kwd = compute_totals(
        [{"qty": "1.234", "rate": "2.5", "tax_rate": "5"}], places=3, rounding="half_up"
    )
    assert kwd.line_amounts == (Decimal("3.085"),)
    assert kwd.tax_total == Decimal("0.154")
    assert kwd.grand_total == Decimal("3.239")


def test_rounding_rules_are_honored() -> None:
    assert round_money(Decimal("2.345"), places=2, rounding="half_up") == Decimal("2.35")
    assert round_money(Decimal("2.345"), places=2, rounding="half_even") == Decimal("2.34")
    assert round_money(Decimal("2.341"), places=2, rounding="up") == Decimal("2.35")
    assert round_money(Decimal("2.349"), places=2, rounding="down") == Decimal("2.34")
    # Unknown rules fall back to half-up instead of guessing a mode.
    assert round_money(Decimal("2.345"), places=2, rounding="nonsense") == Decimal("2.35")


def test_allocation_sums_to_the_total_without_negative_legs() -> None:
    shares = allocate_cents([Decimal("1"), Decimal("1"), Decimal("1")], 10)
    assert sum(shares) == 10
    assert all(share >= 0 for share in shares)
    assert allocate_cents([Decimal("1"), Decimal("1"), Decimal("1")], 1) == [1, 0, 0]
    # Rounding residue lands on the largest remainder, not a fixed slot.
    shares = allocate_cents([Decimal("100"), Decimal("1"), Decimal("1")], 7)
    assert sum(shares) == 7
    assert shares[0] >= shares[1]
