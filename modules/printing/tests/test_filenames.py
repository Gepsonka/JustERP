"""What a finished print is saved as (issue #526)."""

from __future__ import annotations

import pytest
from erp_printing.filenames import (
    batch_file_name,
    document_file_name,
    list_file_name,
    without_doubles,
)

INVOICE = {"entity_key": "invoicing.SalesInvoice", "entity_label": "Sales Invoice"}


@pytest.mark.parametrize(
    ("language", "expected"),
    [
        (None, "Sales Invoice INV-2026-00012"),
        ("en", "Sales Invoice INV-2026-00012"),
        ("hu", "Értékesítési számla INV-2026-00012"),
        ("hu-HU", "Értékesítési számla INV-2026-00012"),
    ],
)
def test_the_type_in_the_language_of_the_document_and_the_name(
    language: str | None, expected: str
) -> None:
    assert document_file_name(INVOICE, {"name": "INV-2026-00012"}, language) == expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("INV/2026/1", "INV 2026 1"),
        ("../../etc/passwd", ".. .. etc passwd"),
        ('a\\b:c*d?e"f<g>h|i', "a b c d e f g h i"),
        ("a\r\nX-Header: 1\x00", "a X-Header 1"),
        ("\u202egnp.exe", "gnp.exe"),
        ("a\u061cb\ufeffc\u00add\u2060e", "a b c d e"),
        ("ends with dots...", "ends with dots"),
        ("O\u0301zd", "Ózd"),
    ],
)
def test_names_are_safe_on_every_system(name: str, expected: str) -> None:
    assert document_file_name(INVOICE, {"name": name}, None) == f"Sales Invoice {expected}"


def test_a_long_name_fits_into_a_file_system() -> None:
    name = f"{document_file_name(INVOICE, {'name': 'ő' * 400}, 'hu')} (200).pdf"
    assert 200 < len(name.encode()) <= 255
    assert "\ufffd" not in name


def test_a_type_without_a_label_or_a_record_without_a_name() -> None:
    assert document_file_name({"entity_key": "x.Thing"}, {"name": "T-1"}, None) == "Thing T-1"
    assert document_file_name(INVOICE, {}, None) == "Sales Invoice"


def test_several_records_are_counted_one_is_named() -> None:
    rows = [{"name": "INV-1"}, {"name": "INV-2"}]
    assert batch_file_name(INVOICE, rows[:1], None) == "Sales Invoice INV-1"
    assert batch_file_name(INVOICE, rows, None) == "Sales Invoice - 2 documents"
    assert batch_file_name(INVOICE, rows, "hu") == "Értékesítési számla - 2 dokumentum"
    assert list_file_name(INVOICE, "hu") == "Értékesítési számla lista"


def test_no_name_is_there_twice() -> None:
    assert without_doubles(["A 1", "a 1", "B", "A 1", "A 1 (2)"]) == [
        "A 1",
        "a 1 (2)",
        "B",
        "A 1 (3)",
        "A 1 (2) (2)",
    ]
