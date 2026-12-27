"""What a report shows when it is long, and how exact it is (issue #524).

More groups than fit, tables longer than their limit, amounts that no floating
point number holds, and the words the module adds itself.
"""

from __future__ import annotations

import csv
import io
import json
from collections.abc import AsyncIterator
from datetime import date, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import asyncpg
import pytest
from erp_core.metadata.compiler import invalidate_all_cached
from erp_reporting import builder, exports, query_reports, service
from openpyxl import load_workbook
from reporting_helpers import ADMIN_DSN, WIDGET, app_for, write_query_repo
from test_reporting_query import run_report_direct
from test_reporting_runs import RUNS, _definition, _file_of, _request, _run_handler, _screen

pytestmark = pytest.mark.db

_COUNT = {"measure": "count"}
_SUM = {"measure": "sum", "field": "score"}
_AVG = {"measure": "avg", "field": "score"}


class Shelf:
    """Widgets of one tenant, with a custom group, amount and date."""

    def __init__(self, member: dict[str, Any], db: asyncpg.Connection) -> None:
        self.member = member
        self.db = db

    async def put(
        self, name: str, shade: str | None, score: str | None = None, due: date | None = None
    ) -> None:
        await self.db.execute(
            "INSERT INTO t99.widget (tenant_id, name, widget_name, status, custom)"
            " VALUES ($1, 'WDG-' || gen_random_uuid(), $2, 'Lead', jsonb_strip_nulls("
            " jsonb_build_object('shade', $3::text, 'score', $4::text, 'due', $5::text)))",
            self.member["tenant_id"],
            name,
            shade,
            score,
            due.isoformat() if due else None,
        )

    async def speak(self, language: str) -> None:
        await self.db.execute(
            "UPDATE core.tenant SET default_language = $2 WHERE id = $1",
            self.member["tenant_id"],
            language,
        )


@pytest.fixture
async def shelf(seed: dict[str, Any]) -> AsyncIterator[Shelf]:
    db = await asyncpg.connect(ADMIN_DSN)
    member = seed["tenant_a"]
    try:
        for name, fieldtype in (("shade", "select"), ("score", "decimal"), ("due", "date")):
            await db.execute(
                "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
                " VALUES ($1, $2, 'custom_field',"
                " jsonb_build_object('name', $3::text, 'type', $4::text, 'label', $3::text,"
                " 'options', CASE WHEN $4 = 'select' THEN '{\"choices\": [\"Active\"]}'::jsonb"
                " ELSE '{}'::jsonb END))",
                member["tenant_id"],
                WIDGET,
                name,
                fieldtype,
            )
        invalidate_all_cached()
        yield Shelf(member, db)
    finally:
        await db.execute("DELETE FROM meta.customization WHERE tenant_id = $1", member["tenant_id"])
        invalidate_all_cached()
        await db.close()


def _lines(payload: dict[str, Any]) -> list[list[Any]]:
    return [[group["label"], *group["values"]] for group in payload["groups"]]


async def test_the_newest_days_have_a_line_and_the_older_ones_are_added_up(
    shelf: Shelf, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = date(2026, 1, 1)
    days = [first + timedelta(days=number) for number in range(60)]
    for number, day in enumerate(days, start=1):
        await shelf.put(f"W{number}", "Lead", f"{number}.25", day)
    await shelf.put("Someday", "Lead", "1000")
    definition = _definition(group_by="due", bucket="day", measures=[_COUNT, _SUM, _AVG])

    screen = await _screen(shelf.member, definition)
    lines = _lines(screen)
    assert [line[0] for line in lines] == [
        *(day.isoformat() for day in days[10:]),
        "Not set",
        "Other",
    ]
    assert lines[0] == [days[10].isoformat(), 1, "11.25", "11.25"]
    assert lines[-2] == ["Not set", 1, "1000", "1000"]
    # 1.25 + 2.25 + ... + 10.25, and the average of the ten, not of a sum of averages.
    assert lines[-1] == ["Other", 10, "57.5", "5.75"]
    assert screen["bucket"] == "day"
    # The line of a chart has no point for them, so it says how many they are.
    assert (screen["groups"][-1]["other"], screen["groups"][-1]["records"]) == (True, 10)
    assert screen["truncated"] is True
    assert sum(line[1] for line in lines) == screen["total_rows"] == 61

    file = await _file_of(monkeypatch, shelf.member, definition, "csv")
    assert [row[0] for row in file.cells[1:]] == [*(day.isoformat() for day in days), "Not set"]
    assert (file.total, file.found) == (61, 61)


async def test_the_largest_groups_have_a_line_and_the_others_are_added_up(
    shelf: Shelf, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The largest by the first measure, in the order of their names."""
    for number in range(53):
        await shelf.put(f"W{number}", f"s{number:02d}", str(100 - number))
    await shelf.put("A", "none")  # Without an amount: a sum of 0, and no average.
    definition = _definition(group_by="shade", measures=[_SUM, _COUNT, _AVG])

    screen = await _screen(shelf.member, definition)
    lines = _lines(screen)
    assert [line[0] for line in lines] == [*(f"s{number:02d}" for number in range(50)), "Other"]
    assert lines[-1] == ["Other", "147", 4, "49"]  # 50 + 49 + 48, and one without an amount.

    file = await _file_of(monkeypatch, shelf.member, definition, "csv")
    assert len(file.cells) == 1 + 54
    assert file.cells[1] == ["none", "0", "1", ""]
    assert file.cells[-1] == ["s52", "48", "1", "48"]
    assert "Other" not in [row[0] for row in file.cells]

    # What even a file has no line for is not lost either.
    monkeypatch.setattr(builder, "FILE", builder.Bounds(usual_rows=9, rows=9, groups=2))
    file = await _file_of(monkeypatch, shelf.member, definition, "csv")
    assert [row[0] for row in file.cells[1:]] == ["s00", "s01", "Other"]
    assert sum(int(row[2]) for row in file.cells[1:]) == 54


async def test_a_value_that_does_not_fit_its_field_counts_as_empty(
    shelf: Shelf, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In a line of its own, in "Other", in the total and in the file (#482)."""
    await shelf.put("New", "a", "5.50", date(2026, 3, 1))
    await shelf.put("Newer", "a", "gold", date(2026, 3, 1))
    await shelf.put("Old", "b", "2.25", date(2026, 1, 1))
    await shelf.put("Older", "b", "gold", date(2026, 1, 1))
    await shelf.put("Someday", "c", "1")
    await shelf.db.execute(
        'UPDATE t99.widget SET custom = custom || \'{"due": "soon"}\''
        " WHERE tenant_id = $1 AND widget_name = 'Someday'",
        shelf.member["tenant_id"],
    )
    twin = uuid4()
    for name, payload, value in (
        ("kept", {"type": "check"}, "true"),
        ("twin", {"type": "link", "target": WIDGET}, str(twin)),
    ):
        await shelf.db.execute(
            "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
            " VALUES ($1, $2, 'custom_field', $3::jsonb)",
            shelf.member["tenant_id"],
            WIDGET,
            json.dumps({"name": name, "label": name, **payload}),
        )
        await shelf.db.execute(
            "UPDATE t99.widget SET custom = custom || jsonb_build_object($2::text,"
            " CASE widget_name WHEN 'New' THEN $3::text ELSE 'perhaps' END) WHERE tenant_id = $1",
            shelf.member["tenant_id"],
            name,
            value,
        )
    invalidate_all_cached()
    measures = [_COUNT, _SUM, _AVG]

    by_day = _definition(group_by="due", bucket="day", measures=measures)
    screen = await _screen(shelf.member, by_day)
    assert _lines(screen) == [
        ["2026-01-01", 2, "2.25", "2.25"],
        ["2026-03-01", 2, "5.5", "5.5"],
        ["Not set", 1, "1", "1"],
    ]
    assert screen["total_rows"] == 5

    async def cells(definition: dict[str, Any]) -> list[list[str]]:
        return (await _file_of(monkeypatch, shelf.member, definition, "csv")).cells[1:]

    # With one line only, the rest is in "Other".
    monkeypatch.setattr(builder, "FILE", builder.Bounds(usual_rows=9, rows=9, groups=1))
    assert await cells(by_day) == [
        ["2026-03-01", "2", "5.5", "5.5"],
        ["Not set", "1", "1", "1"],
        ["Other", "2", "2.25", "2.25"],
    ]
    # A flag that is none, and a link that is no id.
    for group_by, line in (("kept", "Yes"), ("twin", str(twin))):
        flagged = _definition(group_by=group_by, measures=[_SUM, _COUNT])
        lines = _lines(await _screen(shelf.member, flagged))
        assert lines == [[line, "5.5", 1], ["Not set", "3.25", 4]]
        assert await cells(flagged) == [[line, "5.5", "1"], ["Other", "3.25", "4"]]

    # A filter on the field, in the lines, in "Other" and in the count.
    filters = {"field": "score", "op": ">", "value": 0}
    filtered = _definition(group_by="shade", measures=[_SUM, _COUNT], filters=filters)
    assert await cells(filtered) == [["a", "5.5", "1"], ["Other", "3.25", "2"]]
    assert (await _screen(shelf.member, filtered))["total_rows"] == 3
    table = {"fields": ["score", "due"]}
    screen = await _screen(shelf.member, {**table, "limit": 2, "filters": filters})
    assert (len(screen["rows"]), screen["total_rows"]) == (2, 3)
    assert sorted(await cells(table)) == [
        ["", "2026-01-01"],
        ["", "2026-03-01"],
        ["1", ""],
        ["2.25", "2026-01-01"],
        ["5.50", "2026-03-01"],
    ]


@pytest.mark.parametrize(("amount", "last"), [("9", ["Not set", "9"]), ("-9", ["Other", "-9"])])
async def test_records_without_a_value_are_counted_in_either_place(
    shelf: Shelf, amount: str, last: list[str]
) -> None:
    """Their group is one like the others: large enough for a line, or a part of "Other"."""
    for number in range(50):
        await shelf.put(f"W{number}", f"s{number:02d}", "5")
    await shelf.put("Nowhere", None, amount)
    await shelf.put("More", "s50", "0")
    definition = _definition(group_by="shade", measures=[_SUM])
    lines = _lines(await _screen(shelf.member, definition))
    assert len(lines) == 51
    assert last in lines
    assert sum(Decimal(line[1]) for line in lines) == 250 + Decimal(amount)


async def test_an_average_keeps_the_groups_without_an_amount(
    shelf: Shelf, monkeypatch: pytest.MonkeyPatch
) -> None:
    await shelf.put("A", "Active", "1")
    await shelf.put("B", "Active", "2")
    await shelf.put("C", "Lead")
    await shelf.put("D", "Lead")
    definition = _definition(group_by="shade", measures=[_COUNT, _AVG])
    screen = await _screen(shelf.member, definition)
    assert _lines(screen) == [["Active", 2, "1.5"], ["Lead", 2, None]]
    file = await _file_of(monkeypatch, shelf.member, definition, "csv")
    assert file.cells[1:] == [["Active", "2", "1.5"], ["Lead", "2", ""]]


async def test_an_average_is_a_number_in_a_spreadsheet_too(
    shelf: Shelf, monkeypatch: pytest.MonkeyPatch
) -> None:
    for amount in ("10", "0", "0"):
        await shelf.put("A", "Active", amount)
    for amount in ("12345678901", "12345678902", "12345678901"):
        await shelf.put("B", "Large", amount)
    definition = _definition(group_by="shade", measures=[_AVG])
    lines = _lines(await _screen(shelf.member, definition))
    assert lines == [["Active", "3.33333333333333"], ["Large", "12345678901.3333"]]
    file = await _file_of(monkeypatch, shelf.member, definition, "xlsx")
    assert [row[1] for row in file.cells[1:]] == [3.33333333333333, 12345678901.3333]


_EXACT = ("99999999999999.99", "0.000001", "0.0000001", "-12.50", "1234567890123456789.12")


@pytest.mark.parametrize("amount", _EXACT)
async def test_amounts_keep_every_digit(
    shelf: Shelf, monkeypatch: pytest.MonkeyPatch, amount: str
) -> None:
    await shelf.put("A", "Active", amount)
    short = amount.rstrip("0") if "." in amount else amount
    grouped = _definition(group_by="shade", measures=[_SUM])
    plain = _definition(fields=["widget_name", "score"])
    assert _lines(await _screen(shelf.member, grouped)) == [["Active", short]]
    if len(amount) > 12:  # Nor does an average lose its cents.
        average = _definition(group_by="shade", measures=[_AVG])
        assert _lines(await _screen(shelf.member, average)) == [["Active", short]]
    assert (await _screen(shelf.member, plain))["rows"][0]["score"] == amount
    for definition, expected in ((grouped, short), (plain, amount)):
        file = await _file_of(monkeypatch, shelf.member, definition, "csv")
        assert file.cells[1][1] == expected


async def test_xlsx_has_numbers_with_their_decimals(
    shelf: Shelf, monkeypatch: pytest.MonkeyPatch
) -> None:
    await shelf.put("A", "Active", "12.50")
    for definition in (
        _definition(fields=["widget_name", "score"]),
        _definition(group_by="shade", measures=[_SUM]),
    ):
        file = await _file_of(monkeypatch, shelf.member, definition, "xlsx")
        assert isinstance(file.cells[1][1], float)
        assert file.cells[1][1] == 12.5

    # The last one has more digits than a spreadsheet keeps of a number.
    amounts = ("12.50", "-9999999999999.99", "7", "99999999999999.99")
    rows = [{"n": Decimal(amount)} for amount in amounts]
    sheet = load_workbook(io.BytesIO(exports.render_xlsx(["n"], rows).data)).active
    assert sheet is not None
    cells = [sheet.cell(row=row, column=1) for row in range(2, 6)]
    assert [(cell.value, cell.data_type, cell.number_format) for cell in cells] == [
        (12.5, "n", "0.00"),
        (-9999999999999.99, "n", "0.00"),
        (7, "n", "General"),
        ("99999999999999.99", "s", "General"),
    ]


async def test_a_table_that_ends_at_its_limit_says_so(
    shelf: Shelf, monkeypatch: pytest.MonkeyPatch
) -> None:
    await shelf.db.execute(
        "INSERT INTO t99.widget (tenant_id, name, widget_name, status)"
        " SELECT $1, 'WDG-' || n, 'W' || n, CASE WHEN n > 200 THEN 'Lead' ELSE 'Active' END"
        " FROM generate_series(1, 260) n",
        shelf.member["tenant_id"],
    )
    # Without a limit of its own the screen has the usual rows, and the file all.
    free = {"fields": ["widget_name"]}
    screen = await _screen(shelf.member, free)
    assert (len(screen["rows"]), screen["total_rows"], screen["truncated"]) == (200, 260, True)
    file = await _file_of(monkeypatch, shelf.member, free, "csv")
    assert (len(file.cells) - 1, file.total, file.found) == (260, 260, 260)

    # Only what the filter lets through is counted.
    few = {**free, "limit": 10, "filters": {"field": "status", "op": "=", "value": "Lead"}}
    screen = await _screen(shelf.member, few)
    assert (len(screen["rows"]), screen["total_rows"]) == (10, 60)
    file = await _file_of(monkeypatch, shelf.member, few, "csv")
    assert (len(file.cells) - 1, file.total, file.found) == (10, 10, 60)

    # A limit above what the screen shows is for the file.
    monkeypatch.setattr(builder, "SCREEN", builder.Bounds(usual_rows=5, rows=20, groups=2))
    many = {**free, "limit": 230}
    assert builder.validate_builder_definition(many, builder.SCREEN)["limit"] == 20
    file = await _file_of(monkeypatch, shelf.member, many, "csv")
    assert (file.total, file.found) == (230, 260)


async def test_a_query_report_says_how_many_rows_it_has(
    shelf: Shelf, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    for number in range(4):
        await shelf.put(f"W{number}", "Lead")
    sql = "SELECT id, widget_name, status FROM t99.widget WHERE tenant_id = :tenant_id"
    write_query_repo(tmp_path, sql, parameters=[])
    monkeypatch.setattr(query_reports, "_repo_root", lambda: tmp_path)
    monkeypatch.setattr(query_reports, "QUERY_MAX_ROWS", 3)
    report = query_reports.load_query_report("t99.widgets_by_status")
    async with shelf.db.transaction():
        payload = await run_report_direct(
            shelf.db,
            report,
            {},
            tenant_id=shelf.member["tenant_id"],
            user_id=shelf.member["user_id"],
        )
    assert (len(payload["rows"]), payload["total_rows"], payload["truncated"]) == (3, 4, True)


@pytest.mark.parametrize(
    ("language", "bucket", "labels"),
    [
        ("en", "month", ["Jan 2026", "Not set", "Other"]),
        ("hu", "month", ["2026. jan.", "Nincs megadva", "Egyéb"]),
        ("hu", "week", ["2026-01-05 hete", "Nincs megadva", "Egyéb"]),
        ("en", "week", ["Week of 2026-01-05", "Not set", "Other"]),
        ("hu", "year", ["2026", "Nincs megadva", "Egyéb"]),
    ],
)
async def test_the_words_of_a_report_are_in_the_persons_language(
    shelf: Shelf,
    monkeypatch: pytest.MonkeyPatch,
    language: str,
    bucket: str,
    labels: list[str],
) -> None:
    await shelf.speak(language)
    await shelf.put("A", "Active", "1", date(2026, 1, 7))
    await shelf.put("B", "Active", "1", date(2025, 6, 7))
    await shelf.put("C", "Active", "1")
    small = builder.Bounds(usual_rows=9, rows=9, groups=1)
    definition = _definition(group_by="due", bucket=bucket, measures=[_COUNT])
    monkeypatch.setattr(builder, "FILE", small)
    file = await _file_of(monkeypatch, shelf.member, definition, "csv")
    assert [row[0] for row in file.cells[1:]] == labels
    # On the screen there is room for the older one.
    screen = await _screen(shelf.member, definition)
    assert [group["label"] for group in screen["groups"]][1:] == labels[:-1]


async def test_a_group_has_the_name_of_its_choice(
    shelf: Shelf, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As on the person's screens; the key stays the stored value."""
    await shelf.speak("hu")
    await shelf.db.execute(
        "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
        " VALUES ($1, $2, 'string_override', $3)",
        shelf.member["tenant_id"],
        f"{WIDGET}.fields.shade.options.Active",
        '{"language": "hu", "value": "Tevékeny"}',
    )
    await shelf.put("A", "Active", "1")
    await shelf.put("B", "Retired", "1")  # A choice that no longer exists.
    definition = _definition(group_by="shade", measures=[_COUNT])
    screen = await _screen(shelf.member, definition)
    assert [(group["key"], group["label"]) for group in screen["groups"]] == [
        ("Retired", "Retired"),
        ("Active", "Tevékeny"),
    ]
    file = await _file_of(monkeypatch, shelf.member, definition, "csv")
    assert [row[0] for row in file.cells[1:]] == ["Retired", "Tevékeny"]


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        ({"series": [1, 2, 3]}, "nincs táblázata"),
        (RuntimeError("SELECT secret FROM t99.widget"), "A jelentés nem készült el."),
    ],
)
async def test_a_file_that_cannot_be_written_says_why_in_the_persons_language(
    shelf: Shelf, monkeypatch: pytest.MonkeyPatch, answer: Any, reason: str
) -> None:
    async def _payload(*_args: Any, **_kwargs: Any) -> Any:
        if isinstance(answer, Exception):
            raise answer
        return answer

    await shelf.speak("hu")
    app = app_for(shelf.member)
    order = {"kind": "export", "format": "csv", "entity_key": WIDGET, "definition": _definition()}
    run_id = (await _request(app, "POST", RUNS, order)).json()["run_id"]
    monkeypatch.setattr(service, "_payload_for", _payload)
    await _run_handler(shelf.db, shelf.member["tenant_id"], UUID(run_id))
    status = (await _request(app, "GET", f"{RUNS}/{run_id}")).json()
    assert status["status"] == "failed"
    assert reason in status["error"]
    assert "Error" not in status["error"]
    assert "SELECT" not in status["error"]


def test_csv_writes_amounts_without_an_exponent() -> None:
    rows = [{"n": Decimal("1E-7")}, {"n": Decimal("1E+3")}, {"n": Decimal("-0.50")}]
    text = exports.render_csv(["n"], rows).data.decode("utf-8-sig")
    assert [row[0] for row in csv.reader(io.StringIO(text))] == ["n", "0.0000001", "1000", "-0.50"]
