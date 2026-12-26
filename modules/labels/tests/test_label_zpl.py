"""ZPL: read back as a printer would, no data in the command stream, copies."""

from __future__ import annotations

import re
from typing import Any

import pytest
from erp_labels.layout import DOTS_PER_MM, Label, layout_label
from erp_labels.model import Stock
from erp_labels.raster import preview_image
from erp_labels.zpl import _compress_row, render_zpl
from labels_helpers import _unpack_rows, definition, read_zpl, scan, stock
from PIL import Image, ImageChops

TEMPLATE = definition(
    {
        "id": "name",
        "type": "field",
        "value": "doc.name",
        "anchor_x": "stretch",
        "x": 2,
        "y": 2,
        "height": 8,
        "font_size": 12,
    },
    {
        "id": "code",
        "type": "barcode",
        "symbology": "code128",
        "value": "doc.code",
        "anchor_x": "stretch",
        "anchor_y": "bottom",
        "y": 2,
        "height": 12,
    },
    {
        "id": "frame",
        "type": "box",
        "anchor_x": "stretch",
        "anchor_y": "stretch",
    },
)


def make(roll: Stock, name: str, code: str = "ITEM-1", dpi: int = 203) -> Label:
    return layout_label(TEMPLATE, roll, {"name": name, "code": code}, dots_per_mm=DOTS_PER_MM[dpi])


def same(a: Image.Image, b: Image.Image) -> bool:
    return (
        a.size == b.size and ImageChops.difference(a.convert("L"), b.convert("L")).getbbox() is None
    )


@pytest.mark.parametrize("dpi", [203, 300])
def test_printed_label_equals_the_preview(dpi: int) -> None:
    roll = stock(50, 30)
    label = make(roll, "Tűzőgép", dpi=dpi)
    [(printed, copies)] = read_zpl(render_zpl([(label, 4)], roll, dpi))
    assert copies == 4
    assert same(printed, preview_image(label, DOTS_PER_MM[dpi]))
    assert ("Code128", "ITEM-1") in scan(printed)


@pytest.mark.parametrize("dpi", [203, 300])
def test_landscape_is_the_preview_turned_clockwise(dpi: int) -> None:
    roll = stock(30, 50, orientation="landscape")
    label = make(roll, "Tűzőgép", dpi=dpi)
    [(printed, _)] = read_zpl(render_zpl([(label, 1)], roll, dpi))
    upright = preview_image(label, DOTS_PER_MM[dpi])
    assert same(printed, upright.transpose(Image.Transpose.ROTATE_270))


HOSTILE = "^XZ^XA^FO1,1^FDhacked^FS~JA\n~DGR:X,1,1,FF${^JUF}"


def test_values_cannot_become_commands() -> None:
    roll = stock(100, 30)
    label = make(roll, HOSTILE, code="^XZ~JR^XA")
    data = render_zpl([(label, 1)], roll, 203).decode("ascii")
    assert data.count("^XA") == data.count("^XZ") == 1
    assert "~" not in data
    # Every command is one of the few this module writes.
    assert set(re.findall(r"[\^~]..", data)) == {
        "^XA", "^PW", "^LL", "^LH", "^FO", "^GF", "^GB", "^FS", "^PQ", "^XZ",
    }  # fmt: skip
    # And the values still print.
    [(printed, _)] = read_zpl(data.encode())
    assert ("Code128", "^XZ~JR^XA") in scan(printed)


def test_hungarian_letters_print_as_themselves() -> None:
    roll = stock(50, 30)

    def picture(text: str) -> bytes:
        [(printed, _)] = read_zpl(render_zpl([(make(roll, text), 1)], roll, 203))
        return printed.crop((16, 16, 80, 80)).tobytes()

    # ő and ű are the letters printer fonts and code pages lose.
    pictures = {letter: picture(letter) for letter in "oóöőõuúüűûOÓÖŐUÚÜŰ\ufffd"}
    assert len(set(pictures.values())) == len(pictures)


def test_labels_side_by_side_are_filled_row_by_row() -> None:
    roll = stock(32, 25, columns=3, gap_mm=2)
    first, second = make(roll, "A"), make(roll, "B")
    formats = read_zpl(render_zpl([(first, 7), (second, 3)], roll, 203))
    # AAA AAA (one format, twice), ABB, B..
    assert [copies for _, copies in formats] == [2, 1, 1]
    assert all(image.size == (100 * 8, 25 * 8) for image, _ in formats)
    a, b = (preview_image(label, 8.0) for label in (first, second))
    blank = Image.new("1", a.size, 1)

    def columns(image: Image.Image) -> list[Image.Image]:
        return [image.crop((c * 34 * 8, 0, c * 34 * 8 + 256, 200)) for c in range(3)]

    for (image, _), wanted in zip(formats, ([a, a, a], [a, b, b], [b, blank, blank]), strict=True):
        assert all(same(got, want) for got, want in zip(columns(image), wanted, strict=True))


def test_number_of_labels_is_exact() -> None:
    roll = stock(32, 25, columns=3, gap_mm=2)
    label = make(roll, "A")
    empty = Image.new("1", (256, 200), 1)
    for copies in range(1, 12):
        printed = 0
        for image, times in read_zpl(render_zpl([(label, copies)], roll, 203)):
            for column in range(3):
                part = image.crop((column * 272, 0, column * 272 + 256, 200))
                printed += 0 if same(part, empty) else times
        assert printed == copies


CODE = {"id": "l", "type": "barcode", "symbology": "qr", "value": "doc.x", "width": 20}


@pytest.mark.parametrize(
    "element",
    [
        {"id": "l", "type": "box", "x": -2, "y": -2, "width": 80, "height": 10, "thickness": 5},
        {**CODE, "height": 20, "x": -6, "y": -7},
        {**CODE, "height": 20, "x": 38, "y": 17},
    ],
    ids=["box", "code, top left", "code, bottom right"],
)
def test_part_beyond_the_label_is_cut_off(element: dict[str, Any]) -> None:
    roll = stock(50, 30)
    label = layout_label(definition(element), roll, {"l": "ITEM-1"}, dots_per_mm=8.0)
    [(printed, _)] = read_zpl(render_zpl([(label, 1)], roll, 203))
    assert same(printed, preview_image(label, 8.0))


@pytest.mark.parametrize("run", [1, 2, 19, 20, 21, 399, 400, 401, 820])
def test_runs_of_any_length_are_unpacked_again(run: int) -> None:
    """Rows on the widest labels hold more than 400 equal digits."""
    row = f"8{'0' * run}1{'F' * run}3"
    assert _unpack_rows(_compress_row(row), len(row)) == [row]
