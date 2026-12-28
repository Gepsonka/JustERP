"""Small files that would take far more time or memory than their size (issue #631)."""

from __future__ import annotations

import io
import signal
import sys
import tomllib
import warnings
import zipfile
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest
from erp_core import errors
from erp_import_export import limits, parse
from erp_import_export import workbook as workbook_module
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
    doctype: Mapping[str, str] = MappingProxyType({}),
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
        "xl/sharedStrings.xml": f"{doctype.get('texts', '')}<sst {NS}>{strings}</sst>",
        "xl/worksheets/sheet1.xml": f"{doctype.get('sheet', '')}<worksheet {NS}>{before}"
        f"<sheetData>{heading}{rows}</sheetData>{after}</worksheet>",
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
    assert str(moment) == "2036-11-21 12:00:00"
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


ENTITIES = "".join(
    f'<!ENTITY {name} "{f"&{inner};" * 100 if inner else "x" * 100}">'
    for name, inner in (("a", ""), ("b", "a"), ("c", "b"), ("d", "c"))
)


@pytest.mark.parametrize("part", ["sheet", "texts"])
def test_entities_that_grow_are_refused(part: str) -> None:
    """They would be ten billion characters."""
    data = workbook(
        '<row r="2"><c t="s"><v>0</v></c></row>',
        strings="<si><t>&d;</t></si>",
        doctype={part: f"<!DOCTYPE x [{ENTITIES}]>"},
    )
    with pytest.raises(errors.ValidationError, match="not a readable XLSX workbook"):
        read(data)


def test_the_module_brings_what_refuses_entities() -> None:
    """The tools for development bring it as well, so here it is always installed."""
    [module] = Path(parse.__file__).parents[2].glob("pyproject.toml")
    wanted = tomllib.loads(module.read_text())["project"]["dependencies"]
    assert any(name.startswith("defusedxml") for name in wanted)


def test_no_workbook_is_read_without_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("openpyxl.DEFUSEDXML", False)
    monkeypatch.delitem(sys.modules, "erp_import_export.workbook", raising=False)
    with pytest.raises(ImportError, match="defusedxml"):
        parse.parse_file("w.xlsx", workbook(numbers(1)))


@pytest.mark.parametrize(
    "pieces",
    [
        {"rows": f"<row>{'<c/>' * 300_000}</row>"},
        {"rows": "", "before": f"<cols>{'<col/>' * 300_000}</cols>"},
        {"rows": "", "strings": f"<si>{'<r/>' * 300_000}</si>"},
        {"rows": f"<row>{'<c/>' * 1_000}</row>" * 5_000},
        {"rows": "", "strings": "<si/>" * 5_000_000},
        {"rows": "", "styles": f"<cellXfs>{'<xf/>' * 4_000_000}</cellXfs>"},
    ],
    ids=["one row", "before the rows", "one text", "empty cells", "empty texts", "styles"],
)
def test_too_many_elements_are_refused(
    monkeypatch: pytest.MonkeyPatch, pieces: dict[str, Any]
) -> None:
    monkeypatch.setattr(workbook_module, "_ELEMENTS", 400_000)
    with pytest.raises(errors.ValidationError) as refusal:
        read(workbook(**pieces))
    assert refusal.value.code == "import_export.error.unpacked_too_large"


def test_the_largest_import_has_room() -> None:
    row, cell = limits.MAX_IMPORT_ROWS, limits.MAX_IMPORT_COLUMNS
    each_with_its_own_text = row * (1 + 2 * cell) + 2 * row * cell
    assert each_with_its_own_text < workbook_module._ELEMENTS


def test_as_many_formats_as_excel_allows_have_room() -> None:
    style = (
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"'
        ' applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1" applyProtection="1">'
        '<alignment horizontal="center"/></xf>'
    )
    styles = f"<cellXfs>{style * 65_000}</cellXfs>"
    assert len(styles) > 12 * 1024 * 1024
    assert read(workbook(numbers(1), styles=styles))


def test_formatted_texts_are_read_whole() -> None:
    strings = (
        "<si><r><rPr><b/></rPr><t>Kovács </t></r><r><t>Anna</t></r></si>"
        "<si><t>plain</t><rPh><t>how it sounds</t></rPh></si><si/>"
    )
    cells = "".join(f'<c t="s"><v>{n}</v></c>' for n in range(3))
    rows = f'<row r="2">{cells}</row>'
    assert read(workbook(rows, strings=strings)).rows == [(2, ["Kovács Anna", "plain"])]


def test_impossible_dates_do_not_fill_the_log() -> None:
    cell = '<row r="2"><c s="1"><v>-9999999</v></c></row>'
    with warnings.catch_warnings(record=True) as told:
        warnings.simplefilter("always")
        read(workbook(cell, styles=style_one("yyyy-mm-dd")))
    assert not told


@pytest.mark.parametrize(
    ("old", "new"), [(b"PK\x01\x02\x14\x03\x14", b"PK\x01\x02\x14\x03\xff")], ids=["version"]
)
def test_an_archive_of_an_unknown_version_is_refused(old: bytes, new: bytes) -> None:
    data = workbook("")
    assert old in data
    with pytest.raises(errors.ValidationError, match="not a readable XLSX archive"):
        read(data.replace(old, new))


def test_an_archive_with_a_broken_name_is_refused() -> None:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("é", "")
    data = out.getvalue().replace("é".encode(), b"\xff\xff")
    with pytest.raises(errors.ValidationError, match="not a readable XLSX archive"):
        read(data)


def test_a_sheet_with_a_chart_only_is_no_sheet_to_import() -> None:
    book = Workbook()
    book.active.append(["name"])
    book.create_chartsheet("Chart")
    book.active = 1
    out = io.BytesIO()
    book.save(out)
    with pytest.raises(errors.ValidationError, match="is a chart") as refusal:
        read(out.getvalue())
    assert refusal.value.code == "import_export.error.chart_sheet"


def test_the_log_says_what_kind_of_error_it_was(caplog: pytest.LogCaptureFixture) -> None:
    with pytest.raises(errors.ValidationError):
        read(workbook("<row"))
    assert "a workbook can't be read: ParseError" in caplog.text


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
