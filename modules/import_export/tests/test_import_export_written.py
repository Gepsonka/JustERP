# ruff: noqa: F811 - fixtures of other suites come in as arguments
"""Files keep their amounts and dates, however they are written (issue #546)."""

from __future__ import annotations

import csv
import io
import json
import re
import zipfile
from collections.abc import AsyncIterator, Callable
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

import asyncpg
import httpx
import pytest
import pytest_asyncio
from erp_core import errors
from erp_core.metadata.compiler import invalidate_all_cached
from erp_import_export import parse
from erp_import_export.cells import Doubtful, Percentage, Writing, as_written, workbook_cell
from erp_import_export.mapping import Reader, coerce_value, suggest_mapping
from openpyxl import Workbook  # type: ignore[import-untyped]
from openpyxl.utils.datetime import CALENDAR_MAC_1904  # type: ignore[import-untyped]
from test_import_export_access import _cells
from test_import_export_transfer import (
    ADMIN_DSN,
    EXPORT,
    IMPORT,
    WIDGET,
    _app_for,
    _close_engine_pool,  # noqa: F401 autouse fixture of the transfer suite
    _request,
    seed,  # noqa: F401 a fixture
)

#: Field, its type, and the type of its column.
FIELDS = {
    "price": ("currency", "numeric(18, 4)"),
    "discount": ("percent", "numeric(9, 4)"),
    "weight": ("quantity", "numeric(18, 3)"),
    "pieces": ("int", "bigint"),
    "day": ("date", "date"),
    "moment": ("datetime", "timestamptz"),
    "clock": ("time", "time"),
    "active": ("check", "boolean"),
    "tags": ("multi_select", "text[]"),
    "extra": ("json", "jsonb"),
}


@pytest_asyncio.fixture
async def shop(seed: dict[str, Any]) -> AsyncIterator[tuple[Any, asyncpg.Connection]]:
    """An app whose widgets have a field of every type a file can fill, and a connection."""
    db = await asyncpg.connect(ADMIN_DSN)
    try:
        for name, (kind, column) in FIELDS.items():
            await db.execute(f"ALTER TABLE t99.widget ADD COLUMN {name} {column}")
            await db.execute(
                "INSERT INTO meta.field (entity_key, fieldname, module, fieldtype, label, storage)"
                " VALUES ($1, $2, 't99', $3, $4, 'column')",
                WIDGET,
                name,
                kind,
                name.capitalize(),
            )
        invalidate_all_cached()
        yield _app_for(seed["tenant_a"]), db
    finally:
        await db.close()


def _setting(value: str | None, source: str) -> dict[str, Any]:
    """A way of writing in the preview that something in the file depends on."""
    return {"value": value, "source": source, "matters": True, "problem": None}


async def _preview(
    app: Any, data: str | bytes, *, name: str = "w.csv", language: str = "en"
) -> dict[str, Any]:
    payload = data.encode() if isinstance(data, str) else data
    answer = await _request(
        app,
        "POST",
        IMPORT,
        files={"file": (name, payload, "application/octet-stream")},
        headers={"accept-language": language},
    )
    assert answer.status_code == 201, answer.text
    body: dict[str, Any] = answer.json()
    return body


async def _run(
    app: Any, preview: dict[str, Any], *, language: str = "en", **options: Any
) -> httpx.Response:
    return await _request(
        app,
        "POST",
        f"{IMPORT}/{preview['job']['id']}/run",
        json={"column_mapping": preview["suggested_mapping"], **options},
        headers={"accept-language": language},
    )


async def _run_as_suggested(
    app: Any, preview: dict[str, Any], *, language: str = "en", **options: Any
) -> dict[str, Any]:
    """What the dialog does when the person confirms the preview."""
    reading = preview["reading"]
    ran = await _run(
        app,
        preview,
        language=language,
        decimal_sign=reading["decimal_sign"]["value"],
        date_order=reading["date_order"]["value"],
        **options,
    )
    assert ran.status_code == 200, ran.text
    summary: dict[str, Any] = ran.json()["summary"]
    return summary


async def _stored(db: asyncpg.Connection, *fields: str) -> dict[str, tuple[Any, ...]]:
    rows = await db.fetch(f"SELECT widget_name, {', '.join(fields)} FROM t99.widget")  # noqa: S608 test constants
    return {row["widget_name"]: tuple(row[field] for field in fields) for row in rows}


# ---------------------------------------------------------------------------
# The way a file is written
# ---------------------------------------------------------------------------
@pytest.mark.db
async def test_a_hungarian_file_keeps_its_amounts(shop: Any) -> None:
    """The fault of the ticket: 1234,56 was stored as 123456."""
    app, db = shop
    text = (
        "Widget name;Price;Weight;Pieces;Day\n"
        "A;1234,56;1,234;1.000;2026. 04. 03.\n"
        "B;1 234 567,8 Ft;12,5;12;2026.12.31.\n"
    )
    preview = await _preview(app, "\ufeff" + text)
    reading = preview["reading"]
    # The caller's language is English: the file tells.
    assert reading["decimal_sign"] == _setting(",", "file")
    assert reading["date_order"] == _setting("ymd", "file")
    assert reading["contradictions"] == []
    assert preview["validation"]["invalid"] == 0
    by_column = {column["column"]: column["values"] for column in reading["columns"]}
    assert by_column["Price"] == [
        {"row": 2, "written": "1234,56", "read": "1,234.56"},
        {"row": 3, "written": "1 234 567,8 Ft", "read": "1,234,567.8"},
    ]
    assert by_column["Weight"][0] == {"row": 2, "written": "1,234", "read": "1.234"}
    assert by_column["Day"][0]["read"] == "April 3, 2026"

    assert (await _run_as_suggested(app, preview))["created"] == 2
    assert await _stored(db, "price", "weight", "pieces", "day") == {
        "A": (Decimal("1234.56"), Decimal("1.234"), 1000, date(2026, 4, 3)),
        "B": (Decimal("1234567.8"), Decimal("12.5"), 12, date(2026, 12, 31)),
    }


@pytest.mark.db
async def test_without_evidence_the_language_decides_and_the_person_can_change_it(
    shop: Any,
) -> None:
    app, db = shop
    text = "Widget name;Price;Day\nA;1,234;04/03/2026\n"
    hungarian = (await _preview(app, text, language="hu"))["reading"]
    assert hungarian["decimal_sign"] == _setting(",", "language")
    # Year first is usual there, but this file can't be meant that way.
    assert hungarian["date_order"] == _setting(None, "undecided")

    preview = await _preview(app, text)
    english = preview["reading"]
    assert english["decimal_sign"] == _setting(".", "language")
    assert english["date_order"] == _setting("mdy", "language")
    assert [column["values"][0]["read"] for column in english["columns"]] == [
        "1,234",
        "April 3, 2026",
    ]
    again = await _request(
        app,
        "POST",
        f"{IMPORT}/{preview['job']['id']}/preview",
        json={
            "column_mapping": preview["suggested_mapping"],
            "decimal_sign": ",",
            "date_order": "dmy",
        },
        headers={"accept-language": "hu"},
    )
    assert again.status_code == 200, again.text
    chosen = again.json()["reading"]
    assert chosen["decimal_sign"]["source"] == chosen["date_order"]["source"] == "chosen"
    assert [column["values"][0]["read"] for column in chosen["columns"]] == [
        "1,234",
        "2026. március 4.",
    ]
    ran = await _run(app, preview, decimal_sign=",", date_order="dmy")
    assert ran.status_code == 200, ran.text
    assert await _stored(db, "price", "day") == {"A": (Decimal("1.234"), date(2026, 3, 4))}


@pytest.mark.db
@pytest.mark.parametrize(
    ("rows", "message"),
    [
        (
            "A;1.234;\nB;1234,56;\nC;5;\nD;1,234.56;\n",
            "írva a számok: „1234,56” a(z) 3. sorban (oszlop: Price)|„1,234.56” a(z) 5. sorban",
        ),
        (
            "A;;31.12.2026\nB;;03.04.2026\nC;;2026. 04. 03.\n",
            "írva a dátumok: „31.12.2026” a(z) 2. sorban|„2026. 04. 03.” a(z) 4. sorban",
        ),
        (
            "A;100 USD;\nB;5;\nC;100 €;\n",
            "két pénznemben vannak: „100 USD” a(z) 2. sorban|„100 €” a(z) 4. sorban, oszlop: Price",
        ),
    ],
)
async def test_a_file_that_contradicts_itself_is_not_imported(
    shop: Any, rows: str, message: str
) -> None:
    app, db = shop
    preview = await _preview(app, f"Widget name;Price;Day\n{rows}", language="hu")
    [contradiction] = preview["reading"]["contradictions"]
    assert all(part in contradiction for part in message.split("|"))
    for way in ({}, {"decimal_sign": ",", "date_order": "ymd"}):
        refused = await _run(app, preview, language="hu", **way)
        assert refused.status_code == 400, refused.text
        assert refused.json()["detail"] == contradiction
    assert await _stored(db, "price") == {}
    # Without the column that contradicts, the rest can come.
    named = {**preview["suggested_mapping"], "Price": None, "Day": None}
    ran = await _run(app, preview, column_mapping=named)
    assert ran.status_code == 200, ran.text


@pytest.mark.db
async def test_an_iso_date_stands_beside_any_order(shop: Any) -> None:
    app, db = shop
    preview = await _preview(app, "Widget name;Day\nA;31.12.2026\nB;2026-04-03\n")
    assert preview["reading"]["date_order"]["value"] == "dmy"
    assert (await _run_as_suggested(app, preview))["failed"] == 0
    assert await _stored(db, "day") == {"A": (date(2026, 12, 31),), "B": (date(2026, 4, 3),)}
    only_iso = await _preview(app, "Widget name;Day\nA;2026-04-03\n")
    assert only_iso["reading"]["date_order"] == _setting("ymd", "file")


@pytest.mark.db
async def test_a_value_that_does_not_fit_fails_its_row_with_its_name(shop: Any) -> None:
    app, db = shop
    text = "Widget name;Price;Pieces\nA;1,23,4;1\nB;1234,56;1,5\nC;1e5;\nD;5,5;3\n"
    preview = await _preview(app, text)
    assert (await _run_as_suggested(app, preview))["failed"] == 3
    report = _cells(await _request(app, "GET", f"{IMPORT}/{preview['job']['id']}/errors"))
    assert [(row["row"], row["message"]) for row in report] == [
        ("2", "Price: must be a number such as 1234,56, not “1,23,4”."),
        ("3", "Pieces: must be a whole number, not “1,5”."),
        ("4", "Price: must be a number such as 1234,56, not “1e5”."),
    ]
    assert await _stored(db, "price", "pieces") == {"D": (Decimal("5.5"), 3)}


@pytest.mark.db
async def test_a_client_that_says_nothing_gets_only_what_is_unmistakable(shop: Any) -> None:
    app, db = shop
    text = (
        "Widget name,Price,Day\n"
        'A,1234.56,2026-04-03\nB,"1,234.56",\nC,12.500,\nD,,04/03/2026\nE,12.5,\n'
    )
    preview = await _preview(app, text)
    ran = await _run(app, preview)
    assert ran.status_code == 200, ran.text
    assert (ran.json()["summary"]["created"], ran.json()["summary"]["failed"]) == (2, 3)
    report = _cells(await _request(app, "GET", f"{IMPORT}/{preview['job']['id']}/errors"))
    assert [row["message"].removesuffix(" the file writes them.") for row in report] == [
        "Price: “1,234.56” can be read as more than one number. Say how",
        "Price: “12.500” can be read as more than one number. Say how",
        "Day: “04/03/2026” can be read as more than one date. Say in which order",
    ]
    assert await _stored(db, "price", "day") == {
        "A": (Decimal("1234.56"), date(2026, 4, 3)),
        "E": (Decimal("12.5"), None),
    }


@pytest.mark.db
async def test_another_mapping_is_read_again(shop: Any) -> None:
    app, _ = shop
    preview = await _preview(app, "Widget name;Netto\nA;1234,56\n")
    assert preview["reading"]["columns"] == []
    path = f"{IMPORT}/{preview['job']['id']}/preview"
    mapping = {"Widget name": "widget_name", "Netto": "price"}
    again = await _request(app, "POST", path, json={"column_mapping": mapping})
    assert again.status_code == 200, again.text
    assert again.json()["reading"]["columns"] == [
        {
            "column": "Netto",
            "field": "price",
            "values": [{"row": 2, "written": "1234,56", "read": "1,234.56"}],
        }
    ]
    assert again.json()["rows"][0]["values"]["price"] == "1234.56"
    for body, field in (
        ({"column_mapping": mapping, "decimal_sign": ";"}, "decimal_sign"),
        ({"column_mapping": mapping, "date_order": "ydm"}, "date_order"),
        ({"column_mapping": mapping, "date_order": ["ymd"]}, "date_order"),
        ({"column_mapping": {"Netto": "owner"}}, "owner"),
        ({}, "column_mapping"),
    ):
        for step in ("preview", "run"):
            refused = await _request(app, "POST", path.replace("preview", step), json=body)
            assert refused.status_code == 400, refused.text
            assert refused.json()["errors"][0]["field"] == field
    assert (await _run(app, preview)).status_code == 200
    late = await _request(app, "POST", path, json={"column_mapping": mapping})
    assert late.status_code == 400
    assert "already ran" in late.text


@pytest.mark.db
@pytest.mark.parametrize(
    ("rows", "way", "message"),
    [
        (
            "A;1,234;\nB;1234,56;\n",
            {"decimal_sign": "."},
            "“1234,56” in row 3 (column Price) is not written in this way, so other numbers",
        ),
        (
            "A;;03/04/2026\nB;;13/04/2026\n",
            {"date_order": "mdy"},
            "“13/04/2026” in row 3 (column Day) is not written in this way, so other dates",
        ),
    ],
)
async def test_a_way_that_the_file_disproves_is_refused(
    shop: Any, rows: str, way: dict[str, str], message: str
) -> None:
    """The second value was an error of its row, and the first was stored as 1234."""
    app, db = shop
    preview = await _preview(app, f"Widget name;Price;Day\n{rows}")
    path = f"{IMPORT}/{preview['job']['id']}/preview"
    body = {"column_mapping": preview["suggested_mapping"], **way}
    reading = (await _request(app, "POST", path, json=body)).json()["reading"]
    setting = reading[next(iter(way))]
    assert setting["source"] == "chosen"
    assert setting["problem"].startswith(message)
    # It is no contradiction of the file: another way helps.
    assert reading["contradictions"] == []
    refused = await _run(app, preview, **way)
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"] == setting["problem"]
    assert await _stored(db, "price") == {}
    assert (await _run_as_suggested(app, preview))["created"] == 2


@pytest.mark.db
async def test_a_whole_number_with_zeros_for_decimals_follows_the_file(shop: Any) -> None:
    app, db = shop
    preview = await _preview(app, "Widget name;Pieces;Price\nA;1.000;12.50\n", language="hu")
    assert preview["reading"]["contradictions"] == []
    assert preview["reading"]["decimal_sign"]["value"] == "."
    assert (await _run_as_suggested(app, preview, language="hu"))["failed"] == 0
    assert await _stored(db, "pieces", "price") == {"A": (1, Decimal("12.5"))}
    # Alone it shows nothing, so the person is told to look.
    for language, sign, read in (("hu", ",", "1 000"), ("en", ".", "1")):
        alone = await _preview(app, "Widget name;Pieces\nA;1.000\n", language=language)
        setting = alone["reading"]["decimal_sign"]
        assert (setting["value"], setting["source"]) == (sign, "language")
        [value] = alone["reading"]["columns"][0]["values"]
        assert value["read"].replace("\u00a0", " ") == read


@pytest.mark.db
async def test_a_very_long_number_is_shown_in_full(shop: Any) -> None:
    """Thirty digits were an answer 500, and twenty-nine were rounded."""
    app, _ = shop
    whole, cents = "1" * 30, "2" * 28 + ",5"
    preview = await _preview(app, f"Widget name;Price\nA;{whole}\nB;{cents}\n")
    read = [value["read"] for value in preview["reading"]["columns"][0]["values"]]
    assert read == [",".join(["111"] * 10), "2," + ",".join(["222"] * 9) + ".5"]


@pytest.mark.db
async def test_samples_show_what_cannot_be_read_wherever_it_is(shop: Any) -> None:
    app, _ = shop
    rows = "".join(f"W{number};{number},5\n" for number in range(40))
    preview = await _preview(app, f"Widget name;Price\n{rows}X;lots\n")
    values = preview["reading"]["columns"][0]["values"]
    assert values[0]["read"] == "0.5"
    assert values[-1] == {"row": 42, "written": "lots", "read": None}
    assert len(values) == 4


@pytest.mark.db
async def test_the_new_preview_needs_the_right_to_create(shop: Any, seed: dict[str, Any]) -> None:
    """It answers with the fields and the checks of the record type."""
    app, db = shop
    preview = await _preview(app, "Widget name;Price\nA;5,5\n")
    path = f"{IMPORT}/{preview['job']['id']}/preview"
    body = {"column_mapping": preview["suggested_mapping"]}
    assert (await _request(app, "POST", path, json=body)).status_code == 200
    await db.execute("UPDATE meta.permission SET can_create = false WHERE entity_key = $1", WIDGET)
    invalidate_all_cached()
    refused = await _request(app, "POST", path, json=body)
    assert refused.status_code == 403, refused.text


# ---------------------------------------------------------------------------
# Cells that would be read as something else
# ---------------------------------------------------------------------------
@pytest.mark.db
async def test_a_decimal_comma_without_quotes_makes_a_row_too_long(shop: Any) -> None:
    """In a file with commas between the cells, 1234,56 is two of them."""
    app, db = shop
    preview = await _preview(app, "Widget name,Price\nA,1234,56\nB,7\n")
    assert (await _run_as_suggested(app, preview))["failed"] == 1
    [row] = _cells(await _request(app, "GET", f"{IMPORT}/{preview['job']['id']}/errors"))
    assert row["message"].startswith("This row has 3 cells, but there are 2 column headings.")
    assert await _stored(db, "price") == {"B": (Decimal(7),)}


@pytest.mark.db
async def test_the_preview_asks_about_a_number_that_a_comma_cut(shop: Any) -> None:
    """With one more heading than columns, 1234 and 56 are both in their place."""
    app, _ = shop
    preview = await _preview(app, "Widget name,Price,Notes\nA,7,\nB,-1234,56\n")
    assert preview["reading"]["hint"].startswith("In row 3, “-1234” and “56” are in two columns.")
    assert "quotes" in preview["reading"]["hint"]
    assert [row["values"].get("notes") for row in preview["rows"]] == [None, "56"]
    for harmless in (
        "Widget name;Price;Notes\nA;1234;56\n",  # no comma could have cut it
        "Widget name,Price,Pieces\nA,1234,56\n",  # both are numbers of their own
        "Widget name,Price,Notes\nA,1234,567\n",
        'Widget name,Price,Notes\nA,"1234,56",\n',
        "Widget name,Price,Notes\nA,100,42\nB,30,blue\n",  # one row shows other values
    ):
        assert (await _preview(app, harmless))["reading"]["hint"] is None


@pytest.mark.db
async def test_quotes_are_no_advice_for_a_file_without_commas(shop: Any) -> None:
    app, _ = shop
    preview = await _preview(app, "Widget name;Price\nA;5;6\n")
    [problem] = preview["rows"][0]["errors"]
    assert problem["message"] == "This row has 3 cells, but there are 2 column headings."


@pytest.mark.db
@pytest.mark.parametrize("language", ["en", "hu"])
async def test_a_heading_that_cannot_be_stored_is_named(shop: Any, language: str) -> None:
    app, _ = shop
    answer = await _request(
        app,
        "POST",
        IMPORT,
        files={"file": ("w.csv", b"Widget name,Pri\x00ce\nA,5\n", "text/csv")},
        headers={"accept-language": language},
    )
    assert answer.status_code == 400, answer.text
    assert answer.json()["errors"][0]["field"] == "column_2"
    expected = "The heading of column 2 (“Price”)" if language == "en" else "A(z) 2. oszlop fejl"
    assert answer.json()["detail"].startswith(expected)


@pytest.mark.db
async def test_a_cell_that_cannot_be_stored_fails_its_row_only(shop: Any) -> None:
    app, _ = shop
    preview = await _preview(app, "Widget name,Price\nA\x00,5\nB,6\n")
    summary = await _run_as_suggested(app, preview)
    assert (summary["created"], summary["failed"]) == (1, 1)


def test_rows_are_counted_as_a_spreadsheet_shows_them() -> None:
    parsed = parse.parse_file("w.csv", b'a;b\n\n"x\ny";1,5\nz;2\n')
    assert parsed.rows == [(3, ["x\ny", "1,5"]), (4, ["z", "2"])]


def test_an_exported_name_wins_over_the_label_of_another_field() -> None:
    fields = [{"name": "title", "label": "Notes"}, {"name": "notes", "label": "Title"}]
    assert suggest_mapping(["title", "notes"], fields) == {"title": "title", "notes": "notes"}
    assert suggest_mapping(["Title"], fields) == {"Title": "notes"}
    assert suggest_mapping(["title", "Notes"], fields) == {"title": "title", "Notes": None}


# ---------------------------------------------------------------------------
# Workbooks
# ---------------------------------------------------------------------------
def _workbook(rows: list[list[Any]], *, formats: dict[str, str] | None = None) -> bytes:
    workbook = Workbook()
    for row in rows:
        workbook.active.append(row)
    for cell, number_format in (formats or {}).items():
        workbook.active[cell].number_format = number_format
    return _saved(workbook)


def _saved(workbook: Workbook) -> bytes:
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


@pytest.mark.db
@pytest.mark.parametrize("sign", [",", ".", None])
async def test_real_numbers_and_dates_do_not_depend_on_the_setting(
    shop: Any, sign: str | None
) -> None:
    app, db = shop
    data = _workbook(
        [
            ["Widget name", "Price", "Discount", "Pieces", "Day", "Moment", "Clock", "Active"],
            [
                12.345,
                1234.567,
                0.27,
                3.0,
                date(2026, 4, 3),
                datetime(2026, 4, 3, 14, 30),  # noqa: DTZ001 a workbook has no zones
                time(9, 5),
                True,
            ],
            ["B", 0.1 + 0.2, 0.27, 1000, datetime(2026, 4, 3), "2026-04-03 14:30", "9:05", None],  # noqa: DTZ001
        ],
        formats={"C2": "0.00%", "C3": '0.00" %"'},
    )
    preview = await _preview(app, data, name="w.xlsx")
    assert preview["reading"]["decimal_sign"]["matters"] is False
    ran = await _run(app, preview, decimal_sign=sign)
    assert ran.json()["summary"]["failed"] == 0, ran.text
    moment = datetime(2026, 4, 3, 14, 30, tzinfo=UTC)
    stored = await _stored(
        db, *(name for name in FIELDS if name not in ("weight", "tags", "extra"))
    )
    assert stored == {
        # A cell that shows 27 % means 27 percent, a text behind a number means nothing.
        "12.345": (Decimal("1234.567"), 27, 3, date(2026, 4, 3), moment, time(9, 5), True),
        "B": (Decimal("0.3"), Decimal("0.27"), 1000, date(2026, 4, 3), moment, time(9, 5), None),
    }


@pytest.mark.db
async def test_texts_in_a_workbook_follow_the_setting(shop: Any) -> None:
    app, db = shop
    rows: list[list[Any]] = [
        ["Widget name", "Price", "Day"],
        ["A", "1234,56", "2026. 04. 03."],
        ["B", 1234.56, None],
    ]
    preview = await _preview(app, _workbook(rows), name="w.xlsx")
    assert (await _run_as_suggested(app, preview))["failed"] == 0
    assert await _stored(db, "price", "day") == {
        "A": (Decimal("1234.56"), date(2026, 4, 3)),
        "B": (Decimal("1234.56"), None),
    }


@pytest.mark.parametrize("day", [date(1904, 1, 2), date(1907, 5, 6), date(2026, 4, 3)])
@pytest.mark.parametrize("mac", [False, True])
def test_both_date_systems_of_workbooks_are_right(day: date, mac: bool) -> None:
    workbook = Workbook()
    if mac:
        workbook.epoch = CALENDAR_MAC_1904
    workbook.active.append(["Day"])
    workbook.active.append([day])
    [(_, [cell])] = parse.parse_file("w.xlsx", _saved(workbook)).rows
    assert coerce_value({"name": "day", "type": "date"}, cell, Reader()) == day


@pytest.mark.parametrize("serial", [-400, 1, 59, 60])
def test_days_that_programs_count_differently_are_refused(serial: int) -> None:
    """Excel has a 29 February 1900. Before it, other programs are a day off."""
    data = _workbook([["Day"], [serial]], formats={"A2": "yyyy-mm-dd"})
    [(_, [cell])] = parse.parse_file("w.xlsx", data).rows
    assert isinstance(cell, Doubtful)
    for kind in ("date", "datetime", "data"):
        with pytest.raises(ValueError, match="different days"):
            coerce_value({"name": "day", "type": kind}, cell, Reader())
    # Older dates are texts in a workbook, and those are clear.
    old = coerce_value({"name": "day", "type": "date"}, "1848-03-15", Reader())
    assert old == date(1848, 3, 15)


def test_a_cell_of_another_kind_is_refused() -> None:
    moment = datetime(2026, 4, 3)  # noqa: DTZ001 a workbook has no zones
    for kind, cell in (
        ("decimal", moment),
        ("decimal", True),
        ("decimal", Percentage(Decimal(27))),
        ("int", Decimal("1.5")),
        ("int", Decimal(2**63)),
        ("date", Decimal(46115)),
        ("date", time(9, 5)),
        ("datetime", Decimal(46115)),
        ("time", Decimal("0.5")),
        ("time", moment),
    ):
        with pytest.raises(ValueError, match="must be"):
            coerce_value({"name": "n", "type": kind}, cell, Reader())


def test_workbook_cells_in_a_text_field_read_as_they_look() -> None:
    data = _workbook(
        [["a", "b", "c", "d", "e"], [1000.0, 0.27, date(2026, 4, 3), timedelta(hours=9), 1e-7]],
        formats={"B2": "0%"},
    )
    [(_, cells)] = parse.parse_file("w.xlsx", data).rows
    texts = [coerce_value({"name": "n", "type": "data"}, cell, Reader()) for cell in cells]
    assert texts == ["1000", "27%", "2026-04-03", "09:00:00", "0.0000001"]


def test_a_computed_number_of_a_workbook_is_the_one_that_it_shows() -> None:
    """Excel stores 0.1 + 0.2 as 0.30000000000000004, which has too many decimals.

    ``openpyxl`` rounds when it writes, so a file made here could not show this.
    """
    assert workbook_cell(0.1 + 0.2, percent=False) == Decimal("0.3")
    assert workbook_cell(1.1 * 1.1, percent=True) == Percentage(Decimal(121))
    for written, read in (
        ("0.30000000000000004", "0.3"),
        ("1234.5600000000002", "1234.56"),
        ("99.999999999999986", "100"),
    ):
        assert _number_in_a_workbook(written) == Decimal(read)


@pytest.mark.parametrize(
    ("written", "meant"),
    [
        ("53653292411.669998", "53653292411.67"),
        ("382898055636.85999", "382898055636.86"),
        ("-1234567890.1229999", "-1234567890.123"),
    ],
)
def test_the_seventeen_digits_of_excel_are_the_number_that_was_typed(
    written: str, meant: str
) -> None:
    assert _number_in_a_workbook(written) == Decimal(meant)
    percent = _number_in_a_workbook(written, number_format="0.00%")
    assert percent == Percentage(Decimal(meant) * 100)


@pytest.mark.parametrize(
    "written",
    [
        "12345678901234.56",
        "1234567890123.401",
        "-1234567890123456.78",
        "0.12345678901234567890123456789012",
        "33.333333333333336",
        "12345678901234567890",
    ],
)
def test_a_long_number_of_a_workbook_is_not_rounded(written: str) -> None:
    """A float has fifteen sure digits, and 12345678901234.56 lost its last one."""
    assert _number_in_a_workbook(written) == Decimal(written)
    percent = _number_in_a_workbook(written, number_format="0%")
    assert isinstance(percent, Percentage)
    assert percent.value.as_tuple().digits == Decimal(written).as_tuple().digits


def _number_in_a_workbook(written: str, *, number_format: str = "General") -> Any:
    """What we read of a cell with this number, which openpyxl would round when it writes."""
    made = _workbook([["n"], [7.25]], formats={"A2": number_format})
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(made)) as source, zipfile.ZipFile(out, "w") as target:
        for name in source.namelist():
            target.writestr(name, source.read(name).replace(b"<v>7.25<", f"<v>{written}<".encode()))
    [(_, [cell])] = parse.parse_file("w.xlsx", out.getvalue()).rows
    return cell


# ---------------------------------------------------------------------------
# Our own files
# ---------------------------------------------------------------------------
VALUES: list[dict[str, Any]] = [
    {
        "price": "1.234",
        "discount": "12.5",
        "weight": "12.500",
        "pieces": 1234567,
        "day": "2026-04-03",
        "moment": "2026-04-03T10:20:30.123456+00:00",
        "clock": "09:05:00",
        "active": True,
        "tags": ["a", "b, c"],
        "extra": {"=1": [1, "é;"]},
        "notes": '=1+1; "x"\nnext, line\t',
        "phone": "+36 30 123",
    },
    {
        "price": "-1234567.8900",
        "discount": "-0.125",
        "weight": "0.001",
        "pieces": -5,
        "day": "1848-03-15",
        "moment": "1999-12-31T23:59:59+00:00",
        "clock": "23:59:59",
        "active": False,
        "tags": [],
        "extra": [],
        "notes": "'=1",
        "phone": "1.234",
    },
    {"price": "1234.00", "weight": "999.999", "pieces": 0, "notes": "  1,5  "},
]
ALL_FIELDS = ("notes", "phone", *FIELDS)


def _as_excel_saves_it(data: bytes, *, amounts: Callable[[str, str], str]) -> bytes:
    """The export after Excel in Hungarian opened it, understood it, and saved it."""
    rows = list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline="")))
    for row in rows:
        for name, (kind, _) in FIELDS.items():
            if not row[name]:
                continue
            if kind in ("currency", "percent", "quantity"):
                row[name] = amounts(row[name], kind)
            elif kind == "date" and row[name] > "1900":
                row[name] = row[name].replace("-", ". ") + "."
            elif kind == "time":
                row[name] = row[name].removeprefix("0")
            elif kind == "check":
                row[name] = {"true": "IGAZ", "false": "HAMIS"}[row[name]]
    out = io.StringIO()
    writer = csv.DictWriter(out, list(rows[0]), delimiter=";", lineterminator="\r\n")
    writer.writeheader()
    writer.writerows(rows)
    return ("\ufeff" + out.getvalue()).encode()


def _comma(text: str, _: str) -> str:
    return re.sub(r"0+$", "", text).rstrip(".").replace(".", ",") if "." in text else text


def _grouped(text: str, kind: str) -> str:
    whole, _, part = text.partition(".")
    whole = whole if whole == "-0" else f"{int(whole):,}"
    grouped = whole.replace(",", "\u00a0") + (f",{part}" if part else "")
    return f"{grouped} Ft" if kind == "currency" else grouped


@pytest.mark.db
@pytest.mark.parametrize(
    ("how", "language"),
    [
        *((how, language) for how in ("csv", "xlsx") for language in ("en", "hu", "de")),
        # Excel writes yes and no in the language of the person.
        ("excel", "hu"),
        ("excel_formatted", "hu"),
    ],
)
async def test_an_export_can_be_imported_again_without_loss(
    shop: Any, how: str, language: str
) -> None:
    app, db = shop
    for number, values in enumerate(VALUES):
        body = {"widget_name": f"W{number}", **values}
        made = await _request(app, "POST", f"/api/v1/resource/{WIDGET}", json=body)
        assert made.status_code == 201, made.text
    before = await _stored(db, *ALL_FIELDS)
    exported = await _request(
        app,
        "POST",
        EXPORT,
        json={
            "format": "xlsx" if how == "xlsx" else "csv",
            "columns": ["widget_name", *ALL_FIELDS],
        },
    )
    assert exported.status_code == 201, exported.text
    data = (await _request(app, "GET", f"{EXPORT}/{exported.json()['job_id']}/download")).content
    if how == "excel":
        data = _as_excel_saves_it(data, amounts=_comma)
    elif how == "excel_formatted":
        data = _as_excel_saves_it(data, amounts=_grouped)
    await db.execute("DELETE FROM t99.widget")

    name = "w.xlsx" if how == "xlsx" else "w.csv"
    preview = await _preview(app, data, name=name, language=language)
    assert preview["reading"]["contradictions"] == []
    summary = await _run_as_suggested(app, preview, language=language)
    assert summary["failed"] == 0, (
        await _request(app, "GET", f"{IMPORT}/{preview['job']['id']}/errors")
    ).text
    assert await _stored(db, *ALL_FIELDS) == before


@pytest.mark.db
async def test_amounts_of_an_export_alone_are_never_ambiguous(shop: Any) -> None:
    """A Hungarian reader of a file whose only amount is 1.234 would get 1234."""
    app, db = shop
    for amount in ("1.234", "12.500", "-999.999"):
        await db.execute("DELETE FROM t99.widget")
        body = {"widget_name": "W", "price": amount, "weight": amount}
        assert (
            await _request(app, "POST", f"/api/v1/resource/{WIDGET}", json=body)
        ).status_code == 201
        done = await _request(app, "POST", EXPORT, json={"columns": ["widget_name", "weight"]})
        file = await _request(app, "GET", f"{EXPORT}/{done.json()['job_id']}/download")
        await db.execute("DELETE FROM t99.widget")
        preview = await _preview(app, file.content, language="hu")
        assert preview["reading"]["decimal_sign"]["source"] == "file"
        await _run_as_suggested(app, preview, language="hu")
        assert await _stored(db, "weight") == {"W": (Decimal(amount),)}


@pytest.mark.db
async def test_a_corrected_error_report_is_read_the_same_way(shop: Any) -> None:
    """The report has the numbers of a workbook as the person writes them."""
    app, db = shop
    rows: list[list[Any]] = [
        ["Widget name", "Price", "Status", "Discount"],
        ["A", 1.234, "Bogus", 0.27125],
        ["B", "5,25", "Bogus", None],
        ["=C", 1234.5, "Bogus", 0.275],
    ]
    data = _workbook(
        [rows[0], *rows[1:3], ["'=C", *rows[3][1:]]], formats={"D2": "0.000%", "D4": "0.0%"}
    )
    preview = await _preview(app, data, name="w.xlsx", language="hu")
    assert (await _run_as_suggested(app, preview, language="hu"))["failed"] == 3
    report = await _request(app, "GET", f"{IMPORT}/{preview['job']['id']}/errors")
    corrected = report.text.replace("Bogus", "Lead")
    assert '"1,2340"' in corrected
    assert '"27,1250%"' in corrected
    again = await _preview(app, corrected, language="en")
    assert (await _run_as_suggested(app, again))["created"] == 3
    assert await _stored(db, "price", "discount") == {
        "A": (Decimal("1.234"), Decimal("27.125")),
        "B": (Decimal("5.25"), None),
        "=C": (Decimal("1234.5"), Decimal("27.5")),
    }


def test_the_report_writes_numbers_that_have_one_meaning() -> None:
    assert as_written(Decimal("1.2340"), Writing(",")) == "1,2340"
    assert as_written(Decimal("1234.50"), Writing()) == "1234.5"
    assert as_written(Percentage(Decimal("27.125")), Writing(",")) == "27,1250%"
    assert as_written(Percentage(Decimal("27.5")), Writing()) == "27.5%"
    assert as_written(None, Writing()) == ""


def test_a_json_cell_must_be_a_container() -> None:
    for kind, text in (("multi_select", '["a", 1]'), ("multi_select", '{"a": 1}'), ("json", "1")):
        with pytest.raises(ValueError, match="as an export writes it"):
            coerce_value({"name": "n", "type": kind}, text, Reader())
    assert coerce_value({"name": "n", "type": "json"}, json.dumps({"a": 1}), Reader()) == {"a": 1}


def test_a_csv_cell_beyond_the_limit_is_a_refusal() -> None:
    with pytest.raises(errors.ValidationError, match="field larger"):
        parse.parse_file("w.csv", b"a;b\n" + b"x" * 200_000 + b";1\n")
