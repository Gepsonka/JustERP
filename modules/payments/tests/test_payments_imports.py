"""CSV statement parser tests (issue #61).

Pure tests for the explicit rules for numbers and dates, the
row/size caps and the stable idempotency inputs. They run without a
database.
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import erp_payments
import pytest
from erp_core import errors
from erp_core.sdk.written import DecimalSign
from erp_payments.imports import (
    MAX_IMPORT_ROWS,
    _parse_amount,
    normalize_csv_text,
    parse_statement_csv,
)

HEADER = "Date,Description,Amount,Reference\n"


def _parse(raw: str, *, decimal: DecimalSign | None = ".", places: int = 2) -> Decimal:
    return _parse_amount(raw, row=2, sign=decimal, max_places=places)


@pytest.mark.parametrize(
    ("raw", "decimal", "places", "expected"),
    [
        ("1,234.56", ".", 2, Decimal("1234.56")),
        ("1.234,56", ",", 2, Decimal("1234.56")),
        ("1 234,56", ",", 2, Decimal("1234.56")),
        ("1\u00a0234,56", ",", 2, Decimal("1234.56")),
        ("12'345.60", ".", 2, Decimal("12345.60")),
        ("(1,234.56)", ".", 2, Decimal("-1234.56")),
        ("1234,56-", ",", 2, Decimal("-1234.56")),
        ("-1.50", ".", 2, Decimal("-1.50")),
        ("-1.50", None, 2, Decimal("-1.50")),
        ("+7", ".", 2, Decimal(7)),
        ("0.005", ".", 3, Decimal("0.005")),
    ],
)
def test_money_formats_parse_explicitly(
    raw: str, decimal: DecimalSign | None, places: int, expected: Decimal
) -> None:
    assert _parse(raw, decimal=decimal, places=places) == expected


@pytest.mark.parametrize(
    ("raw", "decimal", "places"),
    [
        ("12abc", ".", 2),
        ("1e30", ".", 2),
        ("NaN", ".", 2),
        ("Infinity", ".", 2),
        ("", ".", 2),
        ("0", ".", 2),
        ("1.234", ".", 2),
        ("1.2.3", ".", 2),
        ("1,2,3.4", ".", 2),
        ("12.3,4", ".", 2),
        ("1234,56", ".", 2),
        ("1234.56", ",", 2),
        ("1,234", None, 3),
        ("1.234", None, 3),
        ("1,234.56", None, 2),
        ("1234 USD", ".", 2),
    ],
)
def test_bad_money_cells_are_refused_with_the_row(
    raw: str, decimal: DecimalSign | None, places: int
) -> None:
    with pytest.raises(errors.ValidationError) as caught:
        _parse(raw, decimal=decimal, places=places)
    assert "row 2" in str(caught.value).lower()


def test_european_ambiguous_cell_needs_an_explicit_sign() -> None:
    # A decimal point reads "1.234" as 1.234, not 1234: three places are
    # invalid for a two-place currency, so the importer refuses instead of
    # silently choosing a different meaning.
    with pytest.raises(errors.ValidationError):
        _parse("1.234")
    assert _parse("1.234", decimal=".", places=3) == Decimal("1.234")
    assert _parse("1.234", decimal=",", places=3) == Decimal(1234)


def test_a_hungarian_statement_is_read_as_it_is_written() -> None:
    parsed = parse_statement_csv(
        csv_text="Dátum;Leírás;Összeg\n2026. 04. 03.;Bérleti díj, április;-1\u00a0234,5\n",
        mapping={"date": "Dátum", "description": "Leírás", "amount": "Összeg"},
        date_order="ymd",
        decimal_sign=",",
    )
    [line] = parsed.lines
    assert (line.line_date, line.amount) == (date(2026, 4, 3), Decimal("-1234.5"))
    assert line.description == "Bérleti díj, április"


def test_dates_are_never_guessed() -> None:
    mapping = {"date": "Date", "description": "Description", "amount": "Amount"}
    text = HEADER + "04/03/2026,One,1.00\n"
    read = {
        order: parse_statement_csv(csv_text=text, mapping=mapping, date_order=order)
        .lines[0]
        .line_date
        for order in ("dmy", "mdy")
    }
    assert read == {"dmy": date(2026, 3, 4), "mdy": date(2026, 4, 3)}
    for order in ("ymd", None):
        with pytest.raises(errors.ValidationError, match="row 2"):
            parse_statement_csv(csv_text=text, mapping=mapping, date_order=order)


MAPPING = {"date": "Date", "description": "Description", "amount": "Amount"}


def _lines(rows: str, **settings: Any) -> list[tuple[date, Decimal]]:
    text = f"Date;Description;Amount\n{rows}"
    parsed = parse_statement_csv(csv_text=text, mapping=MAPPING, **settings)
    return [(line.line_date, line.amount) for line in parsed.lines]


def _refusal(rows: str, **settings: Any) -> tuple[str | None, dict[str, str]]:
    with pytest.raises(errors.ValidationError) as caught:
        _lines(rows, **settings)
    return caught.value.code, dict(caught.value.params)


def test_the_file_proves_how_it_is_written() -> None:
    """One value that can be read in one way only counts for all of them."""
    assert _lines("03.04.2026;A;1.234\n13.04.2026;B;5,00\n") == [
        (date(2026, 4, 3), Decimal(1234)),
        (date(2026, 4, 13), Decimal("5.00")),
    ]
    assert _lines("04/13/2026;A;1,234.5\n") == [(date(2026, 4, 13), Decimal("1234.5"))]
    # Every way gives the same here, so there is nothing to ask.
    assert _lines("04.04.2026;A;+100\n2026-04-05;B;-7\n") == [
        (date(2026, 4, 4), Decimal(100)),
        (date(2026, 4, 5), Decimal(-7)),
    ]


def test_a_file_that_leaves_it_open_is_refused() -> None:
    """``03.04.2026`` became 4 March in English, without a word."""
    assert _refusal("04.04.2026;A;5,00\n03.04.2026;B;7,00\n") == (
        "payments.import.date_undecided",
        {"row": "3", "value": "03.04.2026"},
    )
    assert _refusal("2026-04-03;A;1.234\n") == (
        "payments.import.amount_undecided",
        {"row": "2", "value": "1.234"},
    )
    assert _lines("03.04.2026;A;1.234\n", date_order="dmy", decimal_sign=",") == [
        (date(2026, 4, 3), Decimal(1234))
    ]


def test_a_file_that_is_written_in_two_ways_is_refused() -> None:
    assert _refusal("2026-04-03;A;1\n2026-04-03;B;5,00\n2026-04-03;C;7.00\n") == (
        "payments.import.amount_two_ways",
        {"row": "3", "value": "5,00", "other": "7.00", "other_row": "4"},
    )
    assert _refusal("13.04.2026;A;1\n04/14/2026;B;2\n")[0] == "payments.import.date_two_ways"


def test_a_currency_has_its_own_sentence() -> None:
    for sign in (",", ".", None):
        code, params = _refusal("2026-04-03;A;1 234,56 EUR\n", decimal_sign=sign)
        assert (code, params["value"]) == ("payments.import.amount_currency", "1 234,56 EUR")


@pytest.mark.parametrize("language", ["en", "hu"])
def test_every_refusal_says_that_nothing_was_imported(language: str) -> None:
    catalog = json.loads(
        (Path(erp_payments.__file__).parent / "i18n" / f"{language}.json").read_text()
    )
    said = {key: text for key, text in catalog.items() if key.startswith("payments.import.")}
    assert len(said) == 21
    start = {"en": "Nothing was imported. ", "hu": "Semmi sem került be. "}[language]
    assert [key for key, text in said.items() if not text.startswith(start)] == []


def test_a_decimal_comma_without_quotes_is_no_shorter_amount() -> None:
    """``1234,56`` is two cells in a file with commas, and the first one is 1234."""
    with pytest.raises(errors.ValidationError, match="more cells than the header"):
        parse_statement_csv(
            csv_text="Date,Description,Amount\n2026-02-15,One,1234,56\n",
            mapping={"date": "Date", "description": "Description", "amount": "Amount"},
            decimal_sign=",",
        )


def _cut(rows: str, heading: str = "Date,Description,Amount,Note", **settings: Any) -> Any:
    text = f"{heading}\n{rows}"
    return parse_statement_csv(csv_text=text, mapping=MAPPING, **settings).lines


def test_an_amount_that_a_comma_cut_is_asked_about() -> None:
    """With a spare heading nothing is too long, and 1234,56 was stored as 1234."""
    rows = "2026-02-14,Zero,500\n2026-02-15,One,1234,56\n2026-02-16,Two,-7,5\n"
    for sign in (None, ","):
        with pytest.raises(errors.ValidationError) as caught:
            _cut(rows, decimal_sign=sign)
        assert (caught.value.code, dict(caught.value.params)) == (
            "payments.import.amount_cut",
            {"row": "3", "value": "1234", "next": "56"},
        )
    # The person says that the comma is no decimal sign, so these are two values.
    assert [line.amount for line in _cut(rows, decimal_sign=".")] == [500, 1234, -7]
    # One row shows that the next column has something else.
    for other in ("2026-02-17,Three,8,rent\n", "2026-02-17,Three,8.25,10\n"):
        assert len(_cut(rows + other)) == 4
    assert len(_cut(rows.replace(",", ";"), heading="Date;Description;Amount;Note")) == 3


def test_an_error_of_the_file_has_a_code_for_its_sentence() -> None:
    def refused(text: str, **mapping: str) -> tuple[str | None, dict[str, Any]]:
        with pytest.raises(errors.ValidationError) as caught:
            parse_statement_csv(csv_text=text, mapping={**MAPPING, **mapping})
        # Field errors would stand in English behind the translated sentence.
        assert caught.value.field_errors == []
        return str(caught.value.code).removeprefix("payments.import."), dict(caught.value.params)

    row = "2026-02-15,One,1.00\n"
    assert refused("") == ("no_heading", {})
    assert refused("\n \n") == ("no_heading", {})
    assert refused("Date,Description,Amount\n") == ("no_rows", {})
    assert refused(HEADER + row * 1001) == ("too_many_rows", {"count": 1000})
    assert refused(HEADER + "x" * 2_000_001) == ("too_large", {"megabytes": 2})
    assert refused(HEADER + row, amount="Sum") == ("column_missing", {"column": "Sum"})
    assert refused(HEADER + row, reference="Ref") == ("column_missing", {"column": "Ref"})
    assert refused("Date,Description,Amount,Amount\n" + row) == (
        "column_twice",
        {"column": "Amount"},
    )
    assert refused(HEADER + row, date="") == ("column_not_named", {})
    assert refused(HEADER + '2026-02-15,"' + "x" * 200_000) == ("no_csv", {})


def test_a_row_number_is_the_one_of_the_file() -> None:
    """Empty rows count: the person looks for the row in the file."""
    assert _refusal("\n;;\n2026-02-15;One;x\n")[1] == {"row": "4", "value": "x"}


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
        decimal_sign=".",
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
            decimal_sign=".",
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
            csv_text=HEADER + "31/02/2026,Wrong date,1.00\n",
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
