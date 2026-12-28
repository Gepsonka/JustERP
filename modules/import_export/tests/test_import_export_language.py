# ruff: noqa: F811 - fixtures of other suites come in as arguments
"""An import tells its problems in the person's language, and reads their words (issue #524)."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
import pytest_asyncio
from erp_import_export import limits, parse
from erp_import_export.mapping import Reader, coerce_value
from test_import_export_access import _cells
from test_import_export_access import catalog as catalog  # noqa: PLC0414 a fixture
from test_import_export_transfer import (
    IMPORT,
    WIDGET,
    _app_for,
    _close_engine_pool,  # noqa: F401 autouse fixture of the transfer suite
    _request,
    seed,  # noqa: F401 a fixture
)

HU = {"accept-language": "hu"}
HUNGARIAN = Reader(
    "hu",
    labels={"status": "Állapot"},
    choices={"status": {"Lead": "Érdeklődő", "Active": "Aktív", "Aktív": "Más"}},
)
STATUS = {"name": "status", "type": "select", "options": {"choices": ["Lead", "Active", "Aktív"]}}


@pytest.mark.parametrize(
    ("kind", "text", "message"),
    [
        ("int", "sok", "egész szám kell, nem „sok”."),
        ("decimal", "sok", "szám kell, például 1234.56, nem „sok”."),
        ("currency", "sok", "szám kell, például 1234.56, nem „sok”."),
        ("percent", "sok", "százalék kell, például 27.5, nem „sok”."),
        ("decimal", "1,5 kg", "szám kell, például 1234.56, nem „1,5 kg”."),
        (
            "decimal",
            "1,5",
            "a(z) „1,5” többféle számnak is olvasható. Adja meg, hogyan írja a fájl a számokat.",
        ),
        ("multi_select", "x", "lista kell olyan formában, ahogy az export írja, nem „x”."),
        ("json", "5", "lista vagy objektum kell olyan formában, ahogy az export írja, nem „5”."),
        ("check", "talán", "igen vagy nem lehet, nem „talán”."),
        ("date", "tegnap", "dátum kell, például 2026-01-31, nem „tegnap”."),
        ("datetime", "x", "dátum és időpont kell, például 2026-01-31 14:30, nem „x”."),
        ("time", "x", "időpont kell, például 14:30, nem „x”."),
        ("link", "Acme", "egy rekord azonosítója kell, nem „Acme”."),
        ("table", "x", "nem importálható fájlból."),
    ],
)
def test_a_cell_that_cannot_be_read_is_told_in_the_language(
    kind: str, text: str, message: str
) -> None:
    with pytest.raises(ValueError, match=rf"^{re.escape(message)}$"):
        coerce_value({"name": "n", "type": kind}, text, HUNGARIAN)


def test_yes_and_no_are_read_in_the_language_and_in_english() -> None:
    column = {"name": "n", "type": "check"}
    for word, meant in (("Igen", True), ("i", True), ("nem", False), ("yes", True), ("0", False)):
        assert coerce_value(column, word, HUNGARIAN) is meant
    with pytest.raises(ValueError, match="igen"):
        coerce_value(column, "igen", Reader("en"))


def test_a_choice_is_read_by_its_label_and_by_its_stored_value() -> None:
    assert coerce_value(STATUS, "érdeklődő ", HUNGARIAN) == "Lead"
    assert coerce_value(STATUS, "lead", HUNGARIAN) == "Lead"
    # An export has stored values, so one of them wins over a label.
    assert coerce_value(STATUS, "Aktív", HUNGARIAN) == "Aktív"
    with pytest.raises(ValueError, match="Érdeklődő, Aktív, Más; nem „Bogus”"):
        coerce_value(STATUS, "Bogus", HUNGARIAN)


@pytest_asyncio.fixture
async def shop(seed: dict[str, Any], catalog: Any) -> AsyncIterator[Any]:
    """An app of a tenant that calls the fields and choices something in Hungarian."""
    app = _app_for(seed["tenant_a"])
    names = {
        "fields.widget_name.label": "Megnevezés",
        "fields.status.label": "Állapot",
        "fields.status.options.Lead": "Érdeklődő",
        "fields.status.options.Active": "Aktív",
    }
    try:
        for target, value in names.items():
            named = await _request(
                app,
                "POST",
                "/api/v1/meta/string-overrides",
                json={"target": f"{WIDGET}.{target}", "language": "hu", "value": value},
            )
            assert named.status_code == 201, named.text
        yield app
    finally:
        await catalog.execute(
            "DELETE FROM meta.customization WHERE tenant_id = $1 AND kind = 'string_override'",
            seed["tenant_a"]["tenant_id"],
        )


async def _preview(app: Any, text: str) -> dict[str, Any]:
    preview = await _request(
        app,
        "POST",
        IMPORT,
        files={"file": ("w.csv", text.encode(), "text/csv")},
        headers=HU,
    )
    assert preview.status_code == 201, preview.text
    body: dict[str, Any] = preview.json()
    return body


async def _import(app: Any, preview: dict[str, Any], **options: Any) -> httpx.Response:
    return await _request(
        app,
        "POST",
        f"{IMPORT}/{preview['job']['id']}/run",
        json={"column_mapping": preview["suggested_mapping"], **options},
        headers=HU,
    )


async def _report(app: Any, preview: dict[str, Any]) -> list[dict[str, str]]:
    return _cells(await _request(app, "GET", f"{IMPORT}/{preview['job']['id']}/errors"))


@pytest.mark.db
async def test_a_hungarian_file_is_imported_and_its_problems_are_hungarian(shop: Any) -> None:
    text = "Megnevezés,Állapot\nAlma,Érdeklődő\nBéta,Lead\nGamma,Elveszett\n,Aktív\n"
    preview = await _preview(shop, text)
    values = [row["values"] for row in preview["rows"]]
    assert values[:2] == [
        {"widget_name": "Alma", "status": "Lead"},
        {"widget_name": "Béta", "status": "Lead"},
    ]
    choice, missing = (row["errors"][0] for row in preview["validation"]["row_errors"])
    assert choice["field"] == "status"
    assert choice["message"].startswith("Állapot: ezek egyike lehet: Érdeklődő, Aktív")
    assert choice["message"].endswith("nem „Elveszett”.")
    # What the engine has against a row, too.
    assert missing["field"] == "widget_name"
    assert missing["message"].startswith("Megnevezés: ")
    assert "required" not in missing["message"]

    ran = await _import(shop, preview)
    assert ran.status_code == 200, ran.text
    assert ran.json()["summary"]["created"] == 2
    rows = await _report(shop, preview)
    assert [row["message"] for row in rows] == [choice["message"], missing["message"]]


@pytest.mark.db
async def test_an_import_that_stops_says_where_in_the_language(shop: Any) -> None:
    preview = await _preview(shop, "Megnevezés,Állapot\nAlma,Lead\nBéta,Bogus\n")
    stopped = await _import(shop, preview, on_error="fail")
    assert stopped.status_code == 400
    told = stopped.json()
    assert told["detail"].startswith("Az importálás a(z) 3. sornál leállt")
    assert "Állapot: ezek egyike lehet" in told["detail"]
    assert told["errors"][0]["field"] == "row_3"


@pytest.mark.db
async def test_an_update_without_a_match_is_told_in_the_language(shop: Any) -> None:
    preview = await _preview(shop, "Megnevezés,Állapot\nNincs ilyen,Lead\n,Lead\n")
    ran = await _import(shop, preview, mode="update", key_field="widget_name")
    assert ran.status_code == 200, ran.text
    unknown, keyless = await _report(shop, preview)
    assert unknown["message"] == (
        "Nincs olyan rekord, amelynél ez az érték: Megnevezés = „Nincs ilyen”."
    )
    assert keyless["message"] == "Megnevezés: Ez a mező kötelező."


@pytest.mark.db
async def test_a_report_that_grew_too_large_says_so_in_the_language(
    shop: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    preview = await _preview(shop, "Megnevezés,Állapot\nAlma,Bogus\n")
    monkeypatch.setattr(limits, "MAX_RESULT_BYTES", 10)
    assert (await _import(shop, preview)).status_code == 200
    [row] = await _report(shop, preview)
    assert row["Megnevezés"] == "(kimaradt, a jelentés túl nagy)"


def _workbook_of(rows: list[list[str]]) -> bytes:
    return parse.render_xlsx(rows[0], rows[1:])


WIDE = ",".join(f"c{number}" for number in range(101))
LONG = "Name\n" + "x\n" * 3


@pytest.mark.db
@pytest.mark.parametrize(
    ("name", "data", "said"),
    [
        (
            "w.csv",
            WIDE.encode(),
            ("has 101 columns, and 100 is", "101 oszlop van, és legfeljebb 100"),
        ),
        ("w.csv", b"", ("The file is empty", "A fájl üres")),
        ("w.csv", LONG.encode(), ("more than 2 rows", "több mint 2 sorból")),
        ("w.xlsx", _workbook_of([["Name"], *[["x"]] * 3]), ("more than 2 rows", "több mint 2 sor")),
        ("w.csv", b"Name,,B, \nx\n", ("have none: 2, 4.", "nincs: 2, 4.")),
        ("w.csv", b"B,A,B,A\nx\n", ("more than once: A, B.", "a fájlban: A, B.")),
        ("w.csv", "Név\n".encode("latin-1"), ("saved as UTF-8", "nem UTF-8")),
        ("w.csv", b'"' + b"x" * 200_000, ("read as a CSV file", "nem olvasható CSV-fájlként")),
        ("w.xlsx", b"Name\nx\n", ("as an Excel workbook", "Excel-munkafüzetként")),
        ("w.xlsx", b"PK\x03\x04 and more", ("as an Excel workbook", "Excel-munkafüzetként")),
        ("w.ods", b"PK\x03\x04", ("ends in .csv or .xlsx", ".csv vagy .xlsx végződésű")),
    ],
)
async def test_a_file_that_cannot_be_imported_is_told_in_the_language(
    seed: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    data: bytes,
    said: tuple[str, str],
) -> None:
    monkeypatch.setattr(limits, "MAX_IMPORT_ROWS", 2)
    app = _app_for(seed["tenant_a"])
    for language, text in zip(("en", "hu"), said, strict=True):
        refused = await _request(
            app,
            "POST",
            IMPORT,
            files={"file": (name, data, "application/octet-stream")},
            headers={"accept-language": language},
        )
        assert refused.status_code == 400, refused.text
        assert text in refused.json()["detail"]


@pytest.mark.db
async def test_a_workbook_that_is_too_large_unpacked_is_told_in_the_language(
    seed: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(limits, "MAX_XLSX_UNCOMPRESSED_BYTES", 100)
    app = _app_for(seed["tenant_a"])
    for language, text in (
        ("en", "too large when it is unpacked"),
        ("hu", "kicsomagolva túl nagy"),
    ):
        refused = await _request(
            app,
            "POST",
            IMPORT,
            files={"file": ("w.xlsx", _workbook_of([["Name"]]), "application/octet-stream")},
            headers={"accept-language": language},
        )
        assert refused.status_code == 400, refused.text
        assert text in refused.json()["detail"]
