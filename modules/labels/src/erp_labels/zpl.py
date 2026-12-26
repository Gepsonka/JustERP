"""ZPL II for Zebra label printers and the many printers that emulate them.

Text and barcodes go out as pictures (``^GFA``), not as ZPL text fields:

- the label looks the same on every printer, ő and ű included, because no
  printer font or code page is involved;
- no value from a document ever appears in the command stream, so a value
  such as ``^XZ`` cannot become a command. Only numbers and hexadecimal
  digits this module computed are written.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from itertools import groupby
from typing import Final

from PIL import Image

from erp_labels.layout import DOTS_PER_MM, Label
from erp_labels.model import Stock
from erp_labels.raster import Block, blocks, rotate

__all__ = ["render_zpl"]

#: Highest quantity one ``^PQ`` takes.
_MAX_COPIES: Final = 99_999_999


def _repeat(count: int, char: str) -> str:
    """ZPL run-length code: ``g`` = 20 ... ``z`` = 400, ``G`` = 1 ... ``Y`` = 19."""
    full, count = divmod(count, 400)
    twenties, ones = divmod(count, 20)
    out = f"z{char}" * full
    if twenties:
        out += chr(ord("g") + twenties - 1)
    if ones:
        out += chr(ord("G") + ones - 1)
    return out + char if twenties or ones else out


def _compress_runs(row: str) -> str:
    out = ""
    for char, run in groupby(row):
        plain = "".join(run)
        coded = _repeat(len(plain), char)
        out += coded if len(coded) < len(plain) else plain
    return out


def _compress_row(row: str) -> str:
    """One row of hexadecimal digits; ``,`` and ``!`` fill it with 0 or F."""
    for filler, sign in (("0", ","), ("F", "!")):
        kept = row.rstrip(filler)
        if len(kept) + len(sign) < len(row):
            return _compress_runs(kept) + sign
    return _compress_runs(row)


def _graphic(image: Image.Image) -> str:
    """``^GFA`` with the picture as run-length coded hexadecimal rows."""
    row_bytes = (image.width + 7) // 8
    data = image.tobytes()
    total = row_bytes * image.height
    rows, previous = [], None
    for start in range(0, total, row_bytes):
        row = data[start : start + row_bytes].hex().upper()
        rows.append(":" if row == previous else _compress_row(row))
        previous = row
    return f"^GFA,{total},{total},{row_bytes},{''.join(rows)}"


def _clip(block: Block, width: int, height: int) -> Block | None:
    """The part of a block that lies on the label (``^FO`` has no minus)."""
    left, top = max(block.x, 0), max(block.y, 0)
    right = min(block.x + block.width, width)
    bottom = min(block.y + block.height, height)
    if right <= left or bottom <= top:
        return None
    image = block.image
    if image is not None:
        image = image.crop((left - block.x, top - block.y, right - block.x, bottom - block.y))
    return Block(left, top, right - left, bottom - top, image)


def _label_fields(label: Label, stock: Stock, scale: float) -> list[tuple[int, int, str]]:
    """The commands of one label with their position on it."""
    width, height = round(stock.width_mm * scale), round(stock.height_mm * scale)
    fields = []
    turned = stock.orientation == "landscape"
    for block in blocks(label, scale):
        placed = rotate(block, round(label.height * scale)) if turned else block
        visible = _clip(placed, width, height)
        if visible is None:
            continue
        if visible.image is None:
            thickness = min(visible.width, visible.height)
            command = f"^GB{visible.width},{visible.height},{thickness}"
        else:
            command = _graphic(visible.image)
        fields.append((visible.x, visible.y, command))
    return fields


def _format(rows: Sequence[list[tuple[int, int, str]]], stock: Stock, scale: float) -> str:
    step = round((stock.width_mm + stock.gap_mm) * scale)
    lines = [
        "^XA",
        f"^PW{round(stock.roll_width * scale)}",
        f"^LL{round(stock.height_mm * scale)}",
        "^LH0,0",
    ]
    for column, fields in enumerate(rows):
        lines.extend(f"^FO{column * step + x},{y}{command}^FS" for x, y, command in fields)
    return "\n".join(lines)


def _across(labels: Sequence[tuple[Label, int]], columns: int) -> Iterator[tuple[list[Label], int]]:
    """Fill the rows of the roll; equal rows in a row become one with a count."""
    row: list[Label] = []
    for label, copies in labels:
        # Finish the started row, then whole rows of this label, then the rest.
        filling = min(-len(row) % columns, copies)
        row.extend([label] * filling)
        if len(row) == columns:
            yield row, 1
            row = []
        whole, rest = divmod(copies - filling, columns)
        if whole:
            yield [label] * columns, whole
        row.extend([label] * rest)
    if row:
        yield row, 1


def render_zpl(
    labels: Sequence[tuple[Label, int]],
    stock: Stock,
    dpi: int,
    *,
    check: Callable[[int], None] = lambda _size: None,
) -> bytes:
    """The labels with their number of copies as one ZPL file for a roll.

    ``check`` gets the size so far after every row and may raise to stop.
    """
    scale = DOTS_PER_MM[dpi]
    cache: dict[int, list[tuple[int, int, str]]] = {}

    def fields(label: Label) -> list[tuple[int, int, str]]:
        if id(label) not in cache:
            cache[id(label)] = _label_fields(label, stock, scale)
        return cache[id(label)]

    out = []
    size = 0
    for row, copies in _across(labels, stock.columns):
        text = _format([fields(label) for label in row], stock, scale)
        out.append(f"{text}\n^PQ{min(copies, _MAX_COPIES)}\n^XZ\n")
        size += len(out[-1])
        check(size)
    return "".join(out).encode("ascii")
