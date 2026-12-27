"""Amounts in several currencies are never added up (issue #539)."""

from __future__ import annotations

import csv
import io
from collections.abc import AsyncIterator, Iterable
from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

import asyncpg
import money_world as money
import pytest
from erp_core.metadata.compiler import invalidate_all_cached
from erp_reporting import builder, currencies
from money_world import BILL, LINE, SLIP, bill
from openpyxl import load_workbook
from reporting_helpers import ADMIN_DSN, app_for
from test_reporting_runs import RUNS, _request, _run_handler

pytestmark = pytest.mark.db

_SUM = {"measure": "sum", "field": "total"}
_COUNT = {"measure": "count"}
_RUN = builder.run_builder


class Books:
    """The bills of one tenant, and the reports on them."""

    def __init__(self, seed: dict[str, Any], db: asyncpg.Connection) -> None:
        self.member = seed["tenant_a"]
        self.seller = seed["seller"]
        self.tenant_id: UUID = self.member["tenant_id"]
        self.db = db

    async def bill(
        self, shop: str | None, total: str | None, code: str | None, **more: Any
    ) -> UUID:
        return await bill(self.db, self.tenant_id, shop, total, code, **more)

    async def answer(
        self, *, entity: str = BILL, by: str = "Tenant Admin", **definition: Any
    ) -> tuple[int, dict[str, Any]]:
        app = app_for(self.member, roles=("Tenant Admin",))
        if by != "Tenant Admin":
            app = app_for(self.seller, roles=(by,))
        order = {"entity": entity, "definition": {"fields": ["id"], **definition}}
        response = await _request(app, "POST", "/api/v1/reporting/run/builder", order)
        return response.status_code, response.json()

    async def report(self, **more: Any) -> dict[str, Any]:
        status, payload = await self.answer(**more)
        assert status == 200, payload
        return payload

    async def grouped(self, *measures: dict[str, Any], **more: Any) -> dict[str, Any]:
        return await self.report(**{"group_by": "shop", "measures": list(measures), **more})

    async def file(
        self, monkeypatch: pytest.MonkeyPatch, kind: str = "csv", **definition: Any
    ) -> list[list[Any]]:
        """The cells of the file that the worker writes."""
        from erp_reporting import jobs

        written: list[bytes] = []
        monkeypatch.setattr(
            jobs, "upload_result_bytes", lambda _s, _k, data, **_: written.append(data)
        )
        order = {
            "kind": "export",
            "format": kind,
            "entity_key": BILL,
            "definition": {"fields": ["id"], **definition},
        }
        created = await _request(app_for(self.member), "POST", RUNS, order)
        assert created.status_code == 202, created.text
        outcome, _ = await _run_handler(self.db, self.tenant_id, UUID(created.json()["run_id"]))
        assert outcome["status"] == "done", outcome
        if kind == "csv":
            return list(csv.reader(io.StringIO(written[0].decode("utf-8-sig"))))
        sheet = load_workbook(io.BytesIO(written[0])).active
        assert sheet is not None
        return [list(row) for row in sheet.iter_rows(values_only=True)]


@pytest.fixture
async def books(seed: dict[str, Any]) -> AsyncIterator[Books]:
    db = await asyncpg.connect(ADMIN_DSN)
    try:
        await money.create_world(db)
        yield Books(seed, db)
    finally:
        await db.execute(
            "DELETE FROM meta.customization WHERE tenant_id = $1", seed["tenant_a"]["tenant_id"]
        )
        await money.drop_world(db)
        await db.close()


@pytest.fixture
async def filled(books: Books) -> Books:
    await money.fill(books.db, books.tenant_id)
    return books


def _lines(payload: dict[str, Any]) -> list[list[Any]]:
    return [[item["label"], item["currency"], *item["values"]] for item in payload["groups"]]


def _bounds(monkeypatch: pytest.MonkeyPatch, **limits: int) -> None:
    """Run every report with smaller limits than the screen's."""
    small = replace(builder.SCREEN, **limits)

    async def run(engine: Any, entity: str, definition: Any, **more: Any) -> dict[str, Any]:
        return await _RUN(engine, entity, definition, **{**more, "bounds": small})

    monkeypatch.setattr(builder, "run_builder", run)


def _added_up(lines: Iterable[list[Any]]) -> dict[str | None, Decimal]:
    sums: dict[str | None, Decimal] = {}
    for line in lines:
        sums[line[1]] = sums.get(line[1], Decimal(0)) + Decimal(str(line[2]))
    return sums


async def test_a_group_has_a_line_for_each_currency(filled: Books) -> None:
    payload = await filled.grouped(_SUM, _COUNT)
    assert _lines(payload) == [
        ["A", "HUF", "1500.5", 2],
        ["A", "EUR", "7", 1],
        ["B", "HUF", "90000", 1],
        ["B", None, "3", 1],
        ["C", "HUF", "300", 1],
        ["C", "EUR", "20.25", 1],
    ]
    # The most used currency first, and the records are still counted once.
    assert payload["currencies"] == [
        {"currency": "HUF", "records": 4},
        {"currency": "EUR", "records": 2},
        {"currency": None, "records": 1},
    ]
    assert payload["total_rows"] == 7
    assert payload["truncated"] is False
    assert [item.get("currency") for item in payload["measures"]] == ["field", None]


async def test_averages_and_extremes_are_made_per_currency_too(filled: Books) -> None:
    asked = [{"measure": measure, "field": "total"} for measure in ("avg", "min", "max")]
    lines = _lines(await filled.grouped(*asked))
    assert lines[:2] == [["A", "HUF", "750.25", "500.5", "1000"], ["A", "EUR", "7", "7", "7"]]


async def test_a_decimal_field_that_names_its_currency_is_an_amount(books: Books) -> None:
    for code, fee in (("HUF", "300"), ("EUR", "2.5")):
        await books.bill("A", None, code, fee=fee)
    lines = _lines(await books.grouped({"measure": "sum", "field": "fee"}))
    assert lines == [["A", "EUR", "2.5"], ["A", "HUF", "300"]]


async def test_one_currency_gives_the_lines_of_before_and_says_which(books: Books) -> None:
    for shop, total in (("A", "5"), ("B", "7"), ("A", "1")):
        await books.bill(shop, total, "HUF")
    payload = await books.grouped(_SUM)
    assert _lines(payload) == [["A", "HUF", "6"], ["B", "HUF", "7"]]
    assert payload["currencies"] == [{"currency": "HUF", "records": 3}]


async def test_the_spelling_of_a_code_makes_no_second_currency(books: Books) -> None:
    for code in ("HUF", "huf", " HUF ", "", "  "):
        await books.bill("A", "10", code)
    assert _lines(await books.grouped(_SUM)) == [["A", "HUF", "30"], ["A", None, "20"]]


async def test_a_report_without_amounts_knows_nothing_of_currencies(filled: Books) -> None:
    payload = await filled.grouped(_COUNT, {"measure": "sum", "field": "weight"})
    assert [group["values"][0] for group in payload["groups"]] == [3, 2, 2]
    assert "currencies" not in payload
    assert all("currency" not in item for item in [*payload["groups"], *payload["measures"]])
    # Counting the amounts adds none up.
    counted = await filled.grouped({"measure": "count", "field": "total"})
    assert [group["value"] for group in counted["groups"]] == [3, 2, 2]


async def test_a_limit_counts_groups_and_the_best_place_in_a_currency_counts(
    books: Books, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The largest euro group is small in forints, and still one of the largest."""
    for shop, total, code in (
        ("A", "9000", "HUF"),
        ("A", "1", "EUR"),
        ("B", "8000", "HUF"),
        ("C", "50", "EUR"),
        ("D", "20", "EUR"),
        ("D", "700", "HUF"),
    ):
        await books.bill(shop, total, code)
    _bounds(monkeypatch, groups=2)
    payload = await books.grouped(_SUM)
    assert _lines(payload) == [
        ["A", "EUR", "1"],
        ["A", "HUF", "9000"],
        ["C", "EUR", "50"],
        ["Other", "EUR", "20"],
        ["Other", "HUF", "8700"],
    ]
    assert payload["truncated"] is True
    assert _added_up(_lines(payload)) == {"EUR": Decimal(71), "HUF": Decimal(17700)}
    assert [group.get("other", False) for group in payload["groups"]] == [False] * 3 + [True] * 2


async def test_counted_groups_are_as_large_as_all_their_records(
    books: Books, monkeypatch: pytest.MonkeyPatch
) -> None:
    for shop, codes in (("A", "HUF HUF"), ("B", "HUF EUR USD"), ("C", "EUR")):
        for code in codes.split():
            await books.bill(shop, "1", code)
    _bounds(monkeypatch, groups=1)
    lines = _lines(await books.grouped(_COUNT, _SUM))
    assert [line[0] for line in lines] == ["B", "B", "B", "Other", "Other"]


async def test_too_many_lines_leave_groups_out_whole(
    books: Books, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No group is shown with some of its currencies missing."""
    for shop, base in (("A", 100), ("B", 50), ("C", 10)):
        for code in ("HUF", "EUR"):
            await books.bill(shop, str(base), code)
    for rows, shown in ((6, "AABBCC"), (5, "AABB"), (4, "AABB"), (3, "AA")):
        _bounds(monkeypatch, rows=rows, usual_rows=rows)
        payload = await books.grouped(_SUM)
        labels = [line[0] for line in _lines(payload)]
        assert "".join(label for label in labels if label != "Other") == shown
        assert labels.count("Other") == (0 if rows == 6 else 2)
        assert _added_up(_lines(payload)) == {"HUF": Decimal(160), "EUR": Decimal(160)}


async def test_months_keep_the_newest_with_all_their_currencies(
    filled: Books, monkeypatch: pytest.MonkeyPatch
) -> None:
    by_month = {"group_by": "day", "bucket": "month", "measures": [_SUM]}
    assert _lines(await filled.report(**by_month)) == [
        ["Jan 2026", "HUF", "1500.5"],
        ["Feb 2026", "HUF", "90000"],
        ["Feb 2026", "EUR", "7"],
        ["Feb 2026", None, "3"],
        ["Mar 2026", "EUR", "20.25"],
        ["Not set", "HUF", "300"],
    ]
    _bounds(monkeypatch, groups=1)
    assert _lines(await filled.report(**by_month)) == [
        ["Mar 2026", "EUR", "20.25"],
        ["Not set", "HUF", "300"],
        ["Other", "HUF", "91500.5"],
        ["Other", "EUR", "7"],
        ["Other", None, "3"],
    ]


async def test_older_periods_and_undated_records_keep_their_currencies(
    books: Books, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On the screen and in the file: a line per currency, and how many records it has."""
    for total, code, day in (
        ("1", "HUF", date(2026, 1, 1)),
        ("2", "HUF", date(2026, 2, 1)),
        ("3", "EUR", date(2026, 2, 1)),
        ("40", "HUF", date(2026, 3, 1)),
        ("50", "EUR", date(2026, 3, 1)),
        ("600", "HUF", None),
        ("700", "EUR", None),
    ):
        await books.bill("A", total, code, day=day)
    by_month: dict[str, Any] = {"group_by": "day", "bucket": "month", "measures": [_SUM]}
    expected = [
        ["Mar 2026", "HUF", "40"],
        ["Mar 2026", "EUR", "50"],
        ["Not set", "HUF", "600"],
        ["Not set", "EUR", "700"],
        ["Other", "HUF", "3"],
        ["Other", "EUR", "3"],
    ]
    _bounds(monkeypatch, groups=1)
    payload = await books.report(**by_month)
    assert _lines(payload) == expected
    # What a line chart says under itself, in the currency that it shows.
    assert [group.get("records") for group in payload["groups"]] == [None] * 4 + [2, 1]
    assert (payload["total_rows"], payload["truncated"]) == (7, True)

    monkeypatch.setattr(builder, "run_builder", _RUN)
    monkeypatch.setattr(builder, "FILE", replace(builder.FILE, groups=1))
    assert (await books.file(monkeypatch, **by_month))[1:] == expected


async def test_the_file_has_a_column_for_the_currency(
    filled: Books, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: dict[str, Any] = {"group_by": "shop", "measures": [_SUM, _COUNT]}
    header = ["shop", "currency_code", "sum(total)", "count"]
    cells = await filled.file(monkeypatch, **asked)
    assert cells[:5] == [
        header,
        ["A", "HUF", "1500.5", "2"],
        ["A", "EUR", "7", "1"],
        ["B", "HUF", "90000", "1"],
        ["B", "Not set", "3", "1"],
    ]
    sheet = await filled.file(monkeypatch, "xlsx", **asked)
    assert sheet[:2] == [header, ["A", "HUF", 1500.5, 2]]


async def test_a_row_has_the_currency_of_its_document(books: Books) -> None:
    """Whichever type of document holds it."""
    db, tenant_id = books.db, books.tenant_id
    forints = await books.bill("A", None, "HUF")
    euros = await money.insert(db, SLIP, tenant_id, currency_code="EUR")
    blank = await books.bill("A", None, None)
    for document, kind, price in (
        (forints, "Work", "1000"),
        (forints, "Parts", "250"),
        (euros, "Work", "3.5"),
        (euros, "Work", "1"),
        (blank, "Parts", "9"),
    ):
        await money.row(db, tenant_id, document, kind, price)
    payload = await books.report(
        entity=LINE, group_by="kind", measures=[{"measure": "sum", "field": "price"}]
    )
    assert _lines(payload) == [
        ["Parts", "HUF", "250"],
        ["Parts", None, "9"],
        ["Work", "EUR", "4.5"],
        ["Work", "HUF", "1000"],
    ]
    assert payload["columns"][1]["name"] == "currency_code"


@pytest.mark.parametrize(
    ("field", "kind", "heading"),
    [
        ("loose", "unknown", "sum(loose) (currency not known)"),
        ("lost", "unknown", "sum(lost) (currency not known)"),
        ("base_total", "company", "sum(base_total) (company currency)"),
    ],
)
async def test_an_amount_that_no_row_names_the_currency_of_is_added_up_and_says_so(
    books: Books, field: str, kind: str, heading: str
) -> None:
    for code in ("HUF", "EUR"):
        await books.bill("A", "1", code, **{field: "10.5"})
    payload = await books.grouped({"measure": "sum", "field": field})
    assert [group["values"] for group in payload["groups"]] == [["21"]]
    assert payload["measures"][0]["currency"] == kind
    assert [column["name"] for column in payload["columns"]] == ["shop", heading]
    assert "currency" not in payload["groups"][0]


async def test_who_may_not_read_the_currency_gets_no_sum(books: Books) -> None:
    document = await books.bill("A", "1", "HUF", guarded="5", hidden_code="EUR")
    await money.row(books.db, books.tenant_id, document, "Work", "1", guarded=Decimal(5))
    asked: dict[str, Any] = {"measures": [{"measure": "sum", "field": "guarded"}]}
    for entity, group_by in ((BILL, "shop"), (LINE, "kind")):
        report = {**asked, "entity": entity, "group_by": group_by}
        assert _lines(await books.report(**report))[0][1:] == ["EUR", "5"]
        status, problem = await books.answer(**report, by="Sales User")
        assert status == 400
        assert "not readable for your roles" in problem["detail"]
    # Sorting by the amount would need the currency as well.
    assert (await books.answer(sort="guarded", by="Sales User"))[0] == 400
    assert (await books.answer(sort="total", by="Sales User"))[0] == 200


async def test_a_report_has_one_currency_to_split_by(books: Books) -> None:
    await books.bill("A", "1", "HUF", paid="2", paid_in="EUR", base_total="3", loose="4")
    status, problem = await books.answer(
        group_by="shop", measures=[_SUM, {"measure": "sum", "field": "paid"}]
    )
    assert status == 400
    assert "'currency_code' and 'paid_in'" in problem["detail"]
    # The others go along with it.
    others = [{"measure": "sum", "field": name} for name in ("fee", "base_total", "loose")]
    assert _lines(await books.grouped(_SUM, *others)) == [["A", "HUF", "1", "0", "3", "4"]]


async def test_hundreds_of_currencies_are_refused(
    filled: Books, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(currencies, "MAX_CURRENCIES", 2)
    status, problem = await filled.answer(group_by="shop", measures=[_SUM])
    assert status == 400
    assert "more than 2 currencies" in problem["detail"]


async def test_a_table_is_sorted_within_a_currency(filled: Books) -> None:
    payload = await filled.report(fields=["shop", "total", "day"], sort="-total")
    assert [column["name"] for column in payload["columns"]] == [
        "shop",
        "total",
        "currency_code",
        "day",
    ]
    assert [(row["currency_code"], row["total"]) for row in payload["rows"]] == [
        ("EUR", "20.25"),
        ("EUR", "7.00"),
        ("HUF", "90000.00"),
        ("HUF", "1000.00"),
        ("HUF", "500.50"),
        ("HUF", "300.00"),
        (None, "3.00"),
    ]
    # Without the amount the currency still explains the order; it is there once.
    for fields in (["shop"], ["currency_code", "shop"]):
        names = [
            column["name"]
            for column in (await filled.report(fields=fields, sort="total"))["columns"]
        ]
        assert sorted(names) == ["currency_code", "shop"]
    # Any other order is as before.
    by_shop = await filled.report(fields=["shop", "total"], sort="shop")
    assert [column["name"] for column in by_shop["columns"]] == ["shop", "total"]


async def test_the_amount_of_a_linked_document_is_sorted_within_its_currency(books: Books) -> None:
    for label, total, code in (("a", "9000", "HUF"), ("b", "10", "EUR"), ("c", "20", "EUR")):
        linked = await books.bill("A", total, code)
        await books.bill("B", "1", "USD", label=label, previous=linked)
    payload = await books.report(
        fields=["label", "previous.total"],
        sort="-previous.total",
        filters={"field": "shop", "op": "=", "value": "B"},
    )
    assert [row["label"] for row in payload["rows"]] == ["c", "b", "a"]
    assert [column["name"] for column in payload["columns"]] == ["label", "previous.total"]


async def test_the_tenant_may_have_its_currency_in_a_field_of_its_own(books: Books) -> None:
    for payload in (
        '{"name": "tip_in", "type": "data", "label": "Tip in"}',
        '{"name": "tip", "type": "decimal", "label": "T", "options": {"currency_field": "tip_in"}}',
    ):
        await books.db.execute(
            "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
            " VALUES ($1, $2, 'custom_field', $3::jsonb)",
            books.tenant_id,
            BILL,
            payload,
        )
    invalidate_all_cached()
    for tip, code in (("2", "EUR"), ("500", "HUF"), ("3", "eur")):
        await books.bill("A", None, "USD", custom=f'{{"tip": "{tip}", "tip_in": "{code}"}}')
    lines = _lines(await books.grouped({"measure": "sum", "field": "tip"}))
    assert lines == [["A", "EUR", "5"], ["A", "HUF", "500"]]


async def test_months_are_what_they_were_without_a_date(books: Books) -> None:
    await books.bill("A", "4", "HUF", day=date(2026, 5, 1))
    lines = _lines(await books.report(group_by="day", bucket="year", measures=[_SUM]))
    assert lines == [["2026", "HUF", "4"]]
