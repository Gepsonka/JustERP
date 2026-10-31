"""Currency rounding table (issue #45, ARCHITECTURE.md §20).

Pure tests: no database needed. Rounding is exact Decimal arithmetic —
never float — with half-up default and per-currency decimal places.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from erp_masterdata.errors import MasterdataError
from erp_masterdata.money import round_currency


@pytest.mark.parametrize(
    ("amount", "places", "rounding", "expected"),
    [
        # Half-up default: the everyday ledger case.
        ("2.675", 2, "half_up", "2.68"),
        ("2.665", 2, "half_up", "2.67"),
        ("-2.675", 2, "half_up", "-2.68"),
        ("0.5", 0, "half_up", "1"),
        ("2.5", 0, "half_up", "3"),
        ("-2.5", 0, "half_up", "-3"),
        ("123.456", 0, "half_up", "123"),
        # Zero-decimal currencies (JPY) and three-decimal ones (BHD).
        ("199.9", 0, "half_up", "200"),
        ("1.2345", 3, "half_up", "1.235"),
        ("1.2344", 3, "half_up", "1.234"),
        # Banker's rounding on explicit request.
        ("2.5", 0, "half_even", "2"),
        ("3.5", 0, "half_even", "4"),
        ("2.675", 2, "half_even", "2.68"),
        # Directed rounding.
        ("2.1", 0, "up", "3"),
        ("-2.1", 0, "up", "-3"),
        ("2.9", 0, "down", "2"),
        ("-2.9", 0, "down", "-2"),
        # Exact passthrough and int/str inputs.
        ("2.50", 2, "half_up", "2.50"),
        (5, 2, "half_up", "5.00"),
        ("0", 2, "half_up", "0.00"),
    ],
)
def test_round_currency_table(
    amount: str | int, places: int, rounding: str, expected: str
) -> None:
    assert round_currency(Decimal(amount), decimal_places=places, rounding=rounding) == Decimal(
        expected
    )


def test_round_currency_rejects_float_and_bad_rules() -> None:
    with pytest.raises(MasterdataError):
        round_currency(2.675, decimal_places=2)  # type: ignore[arg-type]
    with pytest.raises(MasterdataError):
        round_currency(Decimal("1"), decimal_places=-1)
    with pytest.raises(MasterdataError):
        round_currency(Decimal("1"), decimal_places=7)
    with pytest.raises(MasterdataError):
        round_currency(Decimal("1"), decimal_places=2, rounding="nearest")
