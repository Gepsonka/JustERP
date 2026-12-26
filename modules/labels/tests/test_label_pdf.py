"""PDF: page sizes, places on the sheet, readable text and codes, small files."""

from __future__ import annotations

import io

import pytest
from erp_labels.layout import Label, Text, layout_label
from erp_labels.model import Stock
from erp_labels.pdf import render_pdf
from labels_helpers import (
    PrintedText,
    a4_grid,
    definition,
    draw_rects,
    pdf_rects,
    pdf_text,
    pdf_texts,
    scan,
    stock,
)
from pypdf import PdfReader

#: A mark in the top left corner shows where a label was placed.
CORNER = {"id": "mark", "type": "line", "width": 4, "thickness": 1}
FULL = definition(
    CORNER,
    {
        "id": "name",
        "type": "field",
        "value": "doc.name",
        "x": 1,
        "y": 2,
        "width": 48,
        "height": 8,
    },
    {
        "id": "code",
        "type": "barcode",
        "symbology": "qr",
        "value": "doc.code",
        "anchor_y": "bottom",
        "width": 15,
        "height": 15,
    },
)


def make(paper: Stock, name: str = "Csavar", code: str = "ITEM-1") -> Label:
    return layout_label(FULL, paper, {"name": name, "code": code})


def places(data: bytes, page: int = 0) -> list[tuple[float, float]]:
    """Top left corners of the labels on a page, in mm."""
    marks = [r for r in pdf_rects(data, page) if r[2:] == pytest.approx((4, 1), abs=0.01)]
    return [(round(x, 2), round(y, 2)) for x, y, _, _ in marks]


def pages(data: bytes) -> list[tuple[float, float]]:
    return [
        (
            round(float(p.mediabox.width) / 72 * 25.4, 1),
            round(float(p.mediabox.height) / 72 * 25.4, 1),
        )
        for p in PdfReader(io.BytesIO(data)).pages
    ]


def test_roll_gives_one_page_per_row() -> None:
    paper = stock(50, 30)
    data = render_pdf([(make(paper), 2), (make(paper), 1)], paper, title="t")
    assert pages(data) == [(50, 30)] * 3
    wide = stock(32, 25, columns=3, gap_mm=2)
    data = render_pdf([(make(wide), 4)], wide, title="t")
    assert pages(data) == [(100, 25)] * 2
    assert places(data) == [(0, 0), (34, 0), (68, 0)]
    assert places(data, 1) == [(0, 0)]


def test_sheet_fills_row_by_row() -> None:
    paper = a4_grid()
    data = render_pdf([(make(paper), 22)], paper, title="t")
    assert pages(data) == [(210, 297)] * 2
    assert places(data)[:4] == [(7, 15), (73, 15), (139, 15), (7, 53)]
    assert len(places(data)) == 21
    assert places(data, 1) == [(7, 15)]


@pytest.mark.parametrize(
    ("start", "first", "count"), [(1, (7, 15), 1), (6, (139, 53), 1), (21, (139, 243), 2)]
)
def test_partly_used_sheet_starts_at_the_free_label(
    start: int, first: tuple[float, float], count: int
) -> None:
    paper = a4_grid()
    data = render_pdf([(make(paper), 2)], paper, title="t", start=start)
    assert places(data)[0] == first
    assert len(pages(data)) == count
    if count == 2:
        # The next sheet is a new one and starts at its first label.
        assert places(data, 1) == [(7, 15)]


TEXTS = definition(
    {"id": "a", "type": "text", "text": "Light", "x": 3, "y": 2, "width": 40, "height": 6},
    {
        "id": "b",
        "type": "text",
        "text": "Strong",
        "anchor_x": "right",
        "anchor_y": "bottom",
        "width": 30,
        "height": 9,
        "font_size": 17,
        "bold": True,
    },
)


def laid_out(paper: Stock) -> tuple[Label, list[Text]]:
    label = layout_label(TEXTS, paper, {"a": "Light", "b": "Strong"})
    texts = [item for group in label.groups for item in group if isinstance(item, Text)]
    assert [(text.size, text.bold) for text in texts] == [(10, False), (17, True)]
    return label, texts


def near(x: float, y: float, text: Text, degrees: float) -> PrintedText:
    return PrintedText(
        x=pytest.approx(x, abs=0.01),
        y=pytest.approx(y, abs=0.01),
        size=pytest.approx(text.size, abs=0.01),
        bold=text.bold,
        degrees=pytest.approx(degrees, abs=0.1),
    )


def test_text_stands_where_the_layout_put_it() -> None:
    roll = stock(50, 30)
    label, texts = laid_out(roll)
    data = render_pdf([(label, 1)], roll, title="t")
    assert pdf_texts(data) == [near(text.x, text.baseline, text, 0) for text in texts]
    # The same on the fifth label of a sheet.
    sheet = a4_grid()
    label, texts = laid_out(sheet)
    data = render_pdf([(label, 1)], sheet, title="t", start=5)
    assert pdf_texts(data) == [near(73 + text.x, 53 + text.baseline, text, 0) for text in texts]


def test_text_turns_with_a_landscape_label() -> None:
    paper = stock(30, 50, orientation="landscape")
    label, texts = laid_out(paper)
    data = render_pdf([(label, 1)], paper, title="t")
    # The top left corner of the label is the top right one of the paper.
    assert pdf_texts(data) == [near(30 - text.baseline, text.x, text, 90) for text in texts]


def test_text_can_be_copied_with_hungarian_letters() -> None:
    paper = stock(50, 30)
    data = render_pdf([(make(paper, "Tűző ŐŰ árvíz"), 1)], paper, title="t")
    assert "Tűző ŐŰ árvíz" in pdf_text(data)
    assert b"FontFile2" in data  # the font travels with the file


@pytest.mark.parametrize("orientation", ["portrait", "landscape"])
def test_scanner_reads_the_code_from_the_page(orientation: str) -> None:
    paper = stock(50, 50, orientation=orientation)
    data = render_pdf([(make(paper), 1)], paper, title="t")
    assert scan(draw_rects(pdf_rects(data), (50, 50))) == [("QRCode", "ITEM-1")]


def test_landscape_turns_clockwise() -> None:
    paper = stock(30, 50, orientation="landscape")
    data = render_pdf([(make(paper), 1)], paper, title="t")
    assert pages(data) == [(30, 50)]
    # The mark from the top left corner now runs down from the top right one.
    assert any(r == pytest.approx((29, 0, 1, 4), abs=0.01) for r in pdf_rects(data))


def test_copies_do_not_grow_the_file() -> None:
    paper = a4_grid()
    one = render_pdf([(make(paper), 21)], paper, title="t")
    many = render_pdf([(make(paper), 2100)], paper, title="t")
    assert len(many) - len(one) < 100_000


def test_same_input_gives_the_same_bytes() -> None:
    paper = stock(50, 30)
    assert render_pdf([(make(paper), 1)], paper, title="t") == render_pdf(
        [(make(paper), 1)], paper, title="t"
    )


def test_page_is_not_scaled_by_the_print_dialog() -> None:
    paper = a4_grid()
    root = PdfReader(io.BytesIO(render_pdf([(make(paper), 1)], paper, title="t"))).trailer["/Root"]
    assert root["/ViewerPreferences"]["/PrintScaling"] == "/None"  # type: ignore[index]
