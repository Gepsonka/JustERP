"""PDF output: one page per row of a roll, or label sheets.

Everything is drawn as vectors with the embedded label font. A label that
prints many times is stored once and referenced, so a thousand copies stay
a small file.
"""

from __future__ import annotations

import io
from collections.abc import Callable, Iterator, Sequence

from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfgen.canvas import Canvas

from erp_labels.fonts import metrics_font
from erp_labels.layout import Label, Rect
from erp_labels.model import PAGE_SIZES, Stock

__all__ = ["render_pdf"]


def _draw(canvas: Canvas, label: Label) -> None:
    """Draw a label with its lower left corner at the origin."""
    for group in label.groups:
        for item in group:
            if isinstance(item, Rect):
                canvas.rect(
                    item.x * mm,
                    (label.height - item.y - item.height) * mm,
                    item.width * mm,
                    item.height * mm,
                    stroke=0,
                    fill=1,
                )
            else:
                canvas.setFont(metrics_font(bold=item.bold).fontName, item.size)
                canvas.drawString(item.x * mm, (label.height - item.baseline) * mm, item.text)


def _slots(stock: Stock, start: int) -> Iterator[tuple[bool, float, float]]:
    """Places for labels: whether a new page starts, and the top left corner."""
    if stock.kind == "roll":
        while True:
            for column in range(stock.columns):
                yield column == 0, column * (stock.width_mm + stock.gap_mm), 0.0
    index = start - 1
    first = True
    while True:
        row, column = divmod(index % stock.per_sheet, stock.columns)
        yield (
            first or (row == 0 and column == 0),
            stock.margin_left_mm + column * stock.pitch_x_mm,
            stock.margin_top_mm + row * stock.pitch_y_mm,
        )
        first = False
        index += 1


def render_pdf(
    labels: Sequence[tuple[Label, int]],
    stock: Stock,
    *,
    title: str,
    start: int = 1,
    check: Callable[[int], None] = lambda _size: None,
) -> bytes:
    """The labels with their number of copies as one PDF.

    ``start`` is the first free label of a partly used sheet, counted from
    the top left, row by row. ``check`` is called after every different label
    and once with the size of the file; it may raise to stop.
    """
    page = (
        (stock.roll_width, stock.height_mm) if stock.kind == "roll" else PAGE_SIZES[stock.page_size]
    )
    for bold in (False, True):
        pdfmetrics.registerFont(metrics_font(bold=bold))
    buffer = io.BytesIO()
    # `invariant` leaves out the time stamp: equal input gives equal bytes.
    canvas = Canvas(buffer, pagesize=(page[0] * mm, page[1] * mm), invariant=1, pageCompression=1)
    canvas.setTitle(title)
    canvas.setCreator("JustERP")
    canvas.setAuthor("")
    # The dialog of a PDF reader would otherwise shrink the page to its margins.
    canvas.setViewerPreference("PrintScaling", "None")

    slots = _slots(stock, start)
    started = False
    for number, (label, copies) in enumerate(labels):
        form = f"label{number}"
        canvas.beginForm(form, 0, 0, label.width * mm, label.height * mm)
        _draw(canvas, label)
        canvas.endForm()
        check(0)
        for _ in range(copies):
            new_page, left, top = next(slots)
            if new_page and started:
                canvas.showPage()
            started = True
            canvas.saveState()
            canvas.translate(left * mm, (page[1] - top - stock.height_mm) * mm)
            if stock.orientation == "landscape":
                # Clockwise by 90 degrees, like the ZPL.
                canvas.translate(0, stock.height_mm * mm)
                canvas.rotate(-90)
            canvas.doForm(form)
            canvas.restoreState()
    canvas.save()
    check(buffer.tell())
    return buffer.getvalue()
