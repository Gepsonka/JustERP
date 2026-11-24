"""CSV statement parser tests (issue #61).

Pure tests for the explicit decimal/thousands separator rules, the
row/size caps and the stable idempotency inputs. They run without a
database.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from erp_core import errors
from erp_payments.imports import (
    MAX_IMPORT_ROWS,
    _parse_amount,
    normalize_csv_text,
    parse_statement_csv,
)

HEADER = "Date,Description,Amount,Reference\n"


def _parse(raw: str, *, decimal: str = ".", thousands: str = ",", places: int = 2) -> Decimal:
    return _parse_amount(
        raw,
        row=2,
        decimal_separator=decimal,
        thousands_separator=thousands,
        max_places=places,
    )


@pytest.mark.parametrize(
    ("raw", "decimal", "thousands", "places", "expected"),
    [
        ("1,234.56", ".", ",", 2, Decimal("1234.56")),
        ("1.234,56", ",", ".", 2, Decimal("1234.56")),
        ("1 234,56", ",", " ", 2, Decimal("1234.56")),
        ("(1,234.56)", ".", ",", 2, Decimal("-1234.56")),
        ("-1.50", ".", ",", 2, Decimal("-1.50")),
        ("+7", ".", ",", 2, Decimal("7")),
        ("0.005", ".", ",", 3, Decimal("0.005")),
    ],
)
def test_money_formats_parse_explicitly(
    raw: str, decimal: str, thousands: str, places: int, expected: Decimal
) -> None:
    assert _parse(raw, decimal=decimal, thousands=thousands, places=places) == expected


@pytest.mark.parametrize(
    ("raw", "decimal", "thousands", "places"),
    [
        ("12abc", ".", ",", 2),
        ("1e30", ".", ",", 2),
        ("NaN", ".", ",", 2),
        ("Infinity", ".", ",", 2),
        ("", ".", ",", 2),
        ("0", ".", ",", 2),
        ("1.234", ".", ",", 2),
        ("1.2.3", ".", ",", 2),
        ("1,2,3.4", ".", ",", 2),
        ("12.3,4", ".", ",", 2),
    ],
)
def test_bad_money_cells_are_refused_with_the_row(
    raw: str, decimal: str, thousands: str, places: int
) -> None:
    with pytest.raises(errors.ValidationError) as caught:
        _parse(raw, decimal=decimal, thousands=thousands, places=places)
    assert "row 2" in str(caught.value).lower()


def test_european_ambiguous_cell_needs_explicit_separators() -> None:
    # Default locale reads "1.234" as 1.234, not 1234: three places are
    # invalid for a two-place currency, so the importer refuses instead of
    # silently choosing a different meaning.
    with pytest.raises(errors.ValidationError):
        _parse("1.234")
    assert _parse("1.234", decimal=".", thousands=",", places=3) == Decimal("1.234")


def test_same_separators_are_refused() -> None:
    with pytest.raises(errors.ValidationError, match="separators"):
        parse_statement_csv(
            csv_text=HEADER + '2026-02-15,One,"1.234,56"\n',
            mapping={"date": "Date", "description": "Description", "amount": "Amount"},
            decimal_separator=",",
            thousands_separator=",",
        )


def test_parser_maps_columns_and_normalizes_line_endings() -> None:
    csv_text = HEADER + '2026-02-15,ACME transfer,"1,234.56",TRX-1\r\n'
    parsed = parse_statement_csv(
        csv_text=csv_text,
        mapping={
            "date": "Date",
            "description": "Description",
            "amount": "Amount",
            "reference": "Reference",
        },
    )
    assert parsed.lines[0].amount == Decimal("1234.56")
    assert (
        parsed.source_hash
        == parse_statement_csv(
            csv_text=csv_text.replace("\r\n", "\n"),
            mapping={
                "date": "Date",
                "description": "Description",
                "amount": "Amount",
                "reference": "Reference",
            },
        ).source_hash
    )
    assert normalize_csv_text("\ufeffa\r\nb\rc") == "a\nb\nc"


def test_parser_caps_rows_and_bad_dates() -> None:
    rows = "".join(f"2026-02-15,Row {index},1.00\n" for index in range(MAX_IMPORT_ROWS + 1))
    with pytest.raises(errors.ValidationError, match=f"at most {MAX_IMPORT_ROWS}"):
        parse_statement_csv(
            csv_text=HEADER + rows,
            mapping={"date": "Date", "description": "Description", "amount": "Amount"},
        )
    with pytest.raises(errors.ValidationError, match="row 2"):
        parse_statement_csv(
            csv_text=HEADER + "15/02/2026,Wrong date,1.00\n",
            mapping={"date": "Date", "description": "Description", "amount": "Amount"},
        )
    with pytest.raises(errors.ValidationError, match="row 2"):
        parse_statement_csv(
            csv_text=HEADER + "2026-02-15,,1.00\n",
            mapping={"date": "Date", "description": "Description", "amount": "Amount"},
        )
    with pytest.raises(errors.ValidationError, match="no rows"):
        parse_statement_csv(
            csv_text=HEADER,
            mapping={"date": "Date", "description": "Description", "amount": "Amount"},
        )


def test_parser_refuses_oversized_files() -> None:
    huge = HEADER + "2026-02-15,Big,1.00\n" + "x" * 2_000_001
    with pytest.raises(errors.ValidationError, match="larger than"):
        parse_statement_csv(
            csv_text=huge,
            mapping={"date": "Date", "description": "Description", "amount": "Amount"},
        )


def test_statement_fingerprint_covers_every_business_field() -> None:
    from uuid import uuid4

    from erp_payments.documents import statement_fingerprint

    base = {
        "bank_account": uuid4(),
        "line_date": __import__("datetime").date(2026, 2, 15),
        "description": "Transfer",
        "amount": Decimal("10.00"),
        "reference": "REF-1",
        "occurrence": 0,
    }
    fingerprint = statement_fingerprint(**base)
    for field, value in (
        ("bank_account", uuid4()),
        ("line_date", __import__("datetime").date(2026, 2, 16)),
        ("description", "Other transfer"),
        ("amount", Decimal("11.00")),
        ("reference", "REF-2"),
        ("occurrence", 1),
    ):
        assert statement_fingerprint(**{**base, field: value}) != fingerprint
