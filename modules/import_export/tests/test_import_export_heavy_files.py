"""Small files that would take far more time or memory than their size (issue #631)."""

from __future__ import annotations

import io
import signal
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal

import pytest
from erp_core import errors
from erp_import_export import limits, parse
from erp_import_export.cells import Percentage
from openpyxl import Workbook  # type: ignore[import-untyped]

NS = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PACKAGE = "http://schemas.openxmlformats.org/package/2006"
KIND = "application/vnd.openxmlformats-officedocument.spreadsheetml"
FIRST_ROW = '<row r="1"><c r="A1" t="str"><v>name</v></c><c r="B1" t="str"><v>n</v></c></row>'


@contextmanager
def at_most(seconds: int) -> Iterator[None]:
    """Break off what blocks the whole process; a time limit of asyncio could not."""

    def broken_off(_signal: int, _frame: object) -> None:
        raise TimeoutError(f"still busy after {seconds} seconds")

    before = signal.signal(signal.SIGALRM, broken_off)
    signal.alarm(seconds)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, before)


def workbook(
    rows: str,
    *,
    heading: str = FIRST_ROW,
    before: str = "",
    after: str = "",
    styles: str = "",
    strings: str = "",
    targets: tuple[str, ...] = ("worksheets/sheet1.xml",),
    names: str = "",
) -> bytes:
    """A workbook with these pieces of XML, which openpyxl would not write."""
    sheets = "".join(
        f'<sheet name="S{n}" sheetId="{n}" r:id="rId{n}"/>' for n in range(1, len(targets) + 1)
    )
    links = "".join(
        f'<Relationship Id="rId{n}" Type="{REL}/worksheet" Target="{target}"/>'
        for n, target in enumerate(targets, start=1)
    )
    files = {
        "[Content_Types].xml": f'<Types xmlns="{PACKAGE}/content-types">'
        '<Default Extension="xml" ContentType="application/xml"/>'
        f'<Override PartName="/xl/workbook.xml" ContentType="{KIND}.sheet.main+xml"/>'
        f'<Override PartName="/xl/sharedStrings.xml" ContentType="{KIND}.sharedStrings+xml"/>'
        "</Types>",
        "xl/workbook.xml": f'<workbook {NS} xmlns:r="{REL}"><sheets>{sheets}</sheets>'
        f"{names}</workbook>",
        "xl/_rels/workbook.xml.rels": f'<Relationships xmlns="{PACKAGE}/relationships">'
        f"{links}</Relationships>",
        "xl/styles.xml": f"<styleSheet {NS}>{styles}</styleSheet>",
        "xl/sharedStrings.xml": f"<sst {NS}>{strings}</sst>",
        "xl/worksheets/sheet1.xml": f"<worksheet {NS}>{before}<sheetData>{heading}{rows}"
        f"</sheetData>{after}</worksheet>",
    }
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, text in files.items():
            archive.writestr(name, text)
    return out.getvalue()


def numbers(count: int, style: int = 0) -> str:
    return "".join(
        f'<row r="{row}"><c r="B{row}" s="{style}"><v>{row}</v></c></row>'
        for row in range(2, count + 2)
    )


def style_one(code: str) -> str:
    """Styles of which the second one shows numbers like this."""
    return (
        f'<numFmts><numFmt numFmtId="200" formatCode="{code}"/></numFmts>'
        '<cellXfs><xf/><xf numFmtId="200"/></cellXfs>'
    )


def read(data: bytes) -> parse.ParsedFile:
    assert len(data) < 500_000
    with at_most(10):
        return parse.parse_file("w.xlsx", data)


@pytest.mark.parametrize(
    "code", ["[" * 40_000, "%" + "0" * limits.MAX_IMPORT_ROWS], ids=["brackets", "percent"]
)
def test_a_format_longer_than_any_program_writes_is_not_read(code: str) -> None:
    [(_, [_, cell])] = read(workbook(numbers(1, style=1), styles=style_one(code))).rows
    assert cell == Decimal(2)


@pytest.mark.parametrize(
    ("code", "cell"),
    [
        ("0" * 254 + "%", Percentage(Decimal(200))),
        ("0" * 255 + "%", Decimal(2)),
    ],
)
def test_a_format_has_at_most_255_characters(code: str, cell: object) -> None:
    [(_, cells)] = read(workbook(numbers(1, style=1), styles=style_one(code))).rows
    assert cells == [None, cell]


def test_a_format_makes_a_number_a_day_or_a_length_of_time() -> None:
    rows = '<row r="2"><c r="B2" s="1"><v>50000.5</v></c></row>'
    [(_, [_, moment])] = read(workbook(rows, styles=style_one("yyyy-mm-dd hh:mm"))).rows
    assert moment == datetime(2036, 11, 21, 12)
    [(_, [_, hours])] = read(
        workbook(rows.replace("50000.5", "1.5"), styles=style_one("[h]:mm"))
    ).rows
    assert hours == "1 day, 12:00:00"


def test_each_format_is_looked_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    from erp_import_export import workbook as module

    seen: list[str] = []

    def shows_percent(code: str) -> bool:
        seen.append(code)
        return code == "0%"

    monkeypatch.setattr(module, "shows_percent", shows_percent)
    styles = style_one("0%").replace("</cellXfs>", '<xf numFmtId="200"/>' * 50 + "</cellXfs>")
    parsed = read(workbook(numbers(100, style=30), styles=styles))
    assert parsed.rows[-1] == (101, [None, Percentage(Decimal(10_100))])
    assert sorted(seen) == ["0%", "General"]


@pytest.mark.parametrize(
    "data",
    [
        workbook(numbers(5), before='<dimension ref="A1:XFD1048576"/>'),
        workbook(numbers(5), targets=("worksheets/sheet1.xml",) * 5_000),
        workbook(
            numbers(5),
            names='<definedNames><definedName name="_xlnm.Print_Titles" localSheetId="0">'
            f"S1!{'$1' * 30_000}</definedName></definedNames>",
        ),
    ],
    ids=["size", "sheets", "names"],
)
def test_what_an_import_does_not_need_takes_no_time(data: bytes) -> None:
    assert read(data).rows == [(row, [None, Decimal(row)]) for row in range(2, 7)]


def test_cells_far_apart_take_no_time_and_keep_their_place() -> None:
    wide = "".join(f'<row r="{row}"><c r="XFD{row}"><v>1</v></c></row>' for row in range(2, 9_000))
    last = '<row r="1048576"><c r="B1048576"><v>7</v></c></row>'
    parsed = read(workbook(wide + last))
    assert parsed.rows[-1] == (1_048_576, [None, Decimal(7)])
    assert len(parsed.rows) == 8_999
    # Wider than the heading, so the import tells that these rows don't fit it.
    assert all(len(cells) == limits.MAX_IMPORT_COLUMNS + 1 for _, cells in parsed.rows[:-1])


def test_a_heading_far_to_the_right_is_counted() -> None:
    heading = '<row r="1"><c r="XFD1" t="str"><v>name</v></c></row>'
    with pytest.raises(errors.ValidationError, match="16384 columns, at most 100"):
        read(workbook("", heading=heading))


def test_the_sheet_that_was_open_is_read() -> None:
    data = workbook(numbers(1), targets=("worksheets/none.xml", "worksheets/sheet1.xml"))
    assert read(data).rows == [(2, [None, Decimal(2)])]
    two = Workbook()
    two.create_sheet("open").append(["here"])
    two.active = 1
    out = io.BytesIO()
    two.save(out)
    assert read(out.getvalue()).columns == ["here"]


@pytest.mark.parametrize("text", ["x", " ", "'="], ids=["text", "blank", "quoted"])
def test_one_text_in_many_cells_counts_for_each(text: str) -> None:
    cells = '<c t="s"><v>0</v></c>' * 100
    rows = "".join(f'<row r="{row}">{cells}</row>' for row in range(2, 9_000))
    strings = f"<si><t>{text}{text[-1] * 3_000_000}</t></si>"
    with pytest.raises(errors.ValidationError, match="texts of all cells together"):
        read(workbook(rows, strings=strings))


@pytest.mark.parametrize(
    "rows",
    [
        '<row r="99999999999"><c r="B2"><v>1</v></c></row>',
        '<row r="3"><c r="B3"><v>1</v></c></row><row r="2"><c r="B2"><v>1</v></c></row>',
        '<row r="2"><c r="B2" t="s"><v>5</v></c></row>',
        "<row",
    ],
    ids=["beyond", "backwards", "no such text", "broken"],
)
def test_a_sheet_that_no_program_writes_is_refused(rows: str) -> None:
    with pytest.raises(errors.ValidationError, match="not a readable XLSX workbook"):
        read(workbook(rows))


def test_a_csv_is_not_read_beyond_what_an_import_takes() -> None:
    """The broken cell at the end shows how far it got."""
    rows = "a\n" + "1\n" * limits.MAX_IMPORT_ROWS
    assert len(parse.parse_file("w.csv", rows.encode()).rows) == limits.MAX_IMPORT_ROWS
    broken = f"{rows}1\n{'x' * 200_000}\n"
    with pytest.raises(errors.ValidationError, match="more than 10000 rows"):
        parse.parse_file("w.csv", broken.encode())


def test_a_csv_with_far_too_many_columns_is_refused_for_that() -> None:
    with pytest.raises(errors.ValidationError, match="1001 columns, at most 100"):
        parse.parse_file("w.csv", b"," * 1_000)
