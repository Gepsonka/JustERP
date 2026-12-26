"""The four barcode types: known encodings, and read back with a scanner library."""

from __future__ import annotations

import pytest
from erp_labels.barcodes import BarcodeError, Symbol, ean13_check_digit, encode
from erp_labels.layout import DOTS_PER_MM, layout_label
from erp_labels.raster import preview_image
from labels_helpers import definition, scan, stock


def bits(symbol: Symbol) -> str:
    """The bars of a one-dimensional code as ones and zeros, quiet zones included."""
    row = ["0"] * symbol.width
    for x, _, width, _ in symbol.marks:
        row[x : x + width] = "1" * width
    return "".join(row)


def test_code128_known_encoding() -> None:
    # Start B, "A", checksum (104 + 33) % 103 = 34, stop; ISO/IEC 15417 table.
    expected = "11010010000" + "10100011000" + "10001011000" + "1100011101011"
    assert bits(encode("code128", "A")) == "0" * 10 + expected + "0" * 10


def test_ean13_known_encoding() -> None:
    # The example of the GS1 General Specifications tables: first digit 5
    # gives the parity LGGLLG for the left half.
    l9, l0, g0 = "0001011", "0001101", "0100111"
    symbol = encode("ean13", "5900000000008")
    expected = "101" + l9 + g0 + g0 + l0 + l0 + g0 + "01010" + "1110010" * 5 + "1001000" + "101"
    assert bits(symbol) == "0" * 11 + expected + "0" * 7


@pytest.mark.parametrize(
    "code", ["4006381333931", "5901234123457", "9780201379624", "0012345678905"]
)
def test_ean13_check_digit(code: str) -> None:
    assert ean13_check_digit(code[:12]) == int(code[12])
    assert encode("ean13", code).text == code


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        ("4006381333932", "ean13_check_digit"),
        ("400638133393", "ean13_digits"),
        ("400638133393A", "ean13_digits"),
        ("٤٠٠٦٣٨١٣٣٣٩٣١", "ean13_digits"),
    ],
)
def test_bad_ean13_is_refused(value: str, reason: str) -> None:
    with pytest.raises(BarcodeError) as caught:
        encode("ean13", value)
    assert caught.value.code == reason
    if reason == "ean13_check_digit":
        assert caught.value.params["expected"] == "1"


def test_code128_refuses_what_it_cannot_hold() -> None:
    for value, reason in (
        ("Tűző", "code128_characters"),
        ("A\x01", "code128_characters"),
        ("A" * 81, "barcode_too_long"),
    ):
        with pytest.raises(BarcodeError) as caught:
            encode("code128", value)
        assert caught.value.code == reason


@pytest.mark.parametrize("dpi", [203, 300])
@pytest.mark.parametrize(
    ("symbology", "value", "name"),
    [
        ("code128", "ITEM-00042", "Code128"),
        ("code128", "123456789012", "Code128"),
        ("ean13", "5901234123457", "EAN13"),
        ("qr", "https://example.com/i/42", "QRCode"),
        ("qr", "Árvíztűrő tükörfúrógép", "QRCode"),
        ("datamatrix", "ITEM-00042", "DataMatrix"),
        ("datamatrix", "Őszi űrhajó", "DataMatrix"),
        ("datamatrix", "x" * 200, "DataMatrix"),
    ],
)
def test_scanner_reads_the_code(symbology: str, value: str, name: str, dpi: int) -> None:
    template = definition(
        {
            "id": "code",
            "type": "barcode",
            "symbology": symbology,
            "value": "doc.name",
            "anchor_x": "stretch",
            "anchor_y": "stretch",
        }
    )
    scale = DOTS_PER_MM[dpi]
    label = layout_label(template, stock(50, 30), {"code": value}, dots_per_mm=scale)
    assert label.issues == ()
    assert scan(preview_image(label, scale)) == [(name, value)]
