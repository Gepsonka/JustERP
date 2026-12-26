"""Barcodes as dark rectangles on a grid of modules.

pyStrich encodes all four types; this module checks the data first and
turns the result into one shape, so the layout does not care which code it
places.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from itertools import groupby
from typing import Final

from pystrich.code128 import Code128Encoder
from pystrich.datamatrix import DataMatrixData, DataMatrixEncoder
from pystrich.ean13 import EAN13Encoder
from pystrich.exceptions import PyStrichError
from pystrich.qrcode import QRCodeEncoder

__all__ = [
    "MIN_MODULE_MM",
    "BarcodeError",
    "Symbol",
    "ean13_check_digit",
    "encode",
]

#: Narrowest bar (or smallest square) a common scanner still reads, in mm.
MIN_MODULE_MM: Final[dict[str, float]] = {
    "code128": 0.19,
    "ean13": 0.249,  # 75 % of nominal, the least GS1 allows for thermal printing
    "qr": 0.25,
    "datamatrix": 0.25,
}

#: Beyond this a code is no use on a label, and encoding takes time.
MAX_DATA: Final[dict[str, int]] = {"code128": 80, "ean13": 13, "qr": 500, "datamatrix": 500}


class BarcodeError(ValueError):
    """The value cannot be encoded; ``code`` names the reason."""

    def __init__(self, code: str, message: str, **params: str) -> None:
        super().__init__(message)
        self.code = code
        self.params = params


@dataclass(frozen=True, slots=True)
class Symbol:
    """An encoded barcode: the size and the dark parts, in modules.

    ``width`` and ``height`` include the quiet zone, the empty space a
    scanner needs around the code. ``height`` is 0 for one-dimensional
    codes: their bars are as high as the label allows.
    """

    width: int
    height: int
    #: Dark areas ``(x, y, width, height)``; bars have y and height 0.
    marks: tuple[tuple[int, int, int, int], ...]
    #: The text to print below the bars.
    text: str


def ean13_check_digit(digits: str) -> int:
    """The check digit for the first twelve digits."""
    total = sum(int(digit) * (3 if index % 2 else 1) for index, digit in enumerate(digits[:12]))
    return (10 - total % 10) % 10


def _bars(pattern: str, *, left: int, right: int, text: str) -> Symbol:
    marks, position = [], left
    for bit, run in groupby(pattern):
        length = len(list(run))
        if bit == "1":
            marks.append((position, 0, length, 0))
        position += length
    return Symbol(width=position + right, height=0, marks=tuple(marks), text=text)


def _ean13(value: str) -> Symbol:
    if len(value) != MAX_DATA["ean13"] or not (value.isascii() and value.isdigit()):
        raise BarcodeError("ean13_digits", "an EAN-13 code has 13 digits", value=value[:40])
    expected = ean13_check_digit(value)
    if int(value[12]) != expected:
        raise BarcodeError(
            "ean13_check_digit",
            f"the last digit of {value} should be {expected}",
            value=value,
            expected=str(expected),
        )
    code = EAN13Encoder(value, require_valid_check_digit=True)
    pattern = f"101{code.left_bars}01010{code.right_bars}101"
    return _bars(pattern, left=11, right=7, text=value)


# A large QR code has thousands of marks: keep a few, for equal labels in a row.
@lru_cache(maxsize=32)
def encode(symbology: str, value: str) -> Symbol:
    """Encode ``value``; :class:`BarcodeError` when it is not valid."""
    if len(value) > MAX_DATA[symbology] and symbology != "ean13":
        raise BarcodeError(
            "barcode_too_long",
            f"at most {MAX_DATA[symbology]} characters",
            limit=str(MAX_DATA[symbology]),
        )
    try:
        if symbology == "ean13":
            return _ean13(value)
        if symbology == "code128":
            if not (value.isascii() and value.isprintable()):
                raise BarcodeError(
                    "code128_characters",
                    "Code 128 holds unaccented letters, digits and punctuation only",
                    value=value,
                )
            return _bars(Code128Encoder(value).bars, left=10, right=10, text=value)
        grid = (
            QRCodeEncoder(value)
            if symbology == "qr"
            else DataMatrixEncoder(DataMatrixData(value, auto_encoding=True))
        ).get_rect_marks()
    except PyStrichError as exc:
        raise BarcodeError("barcode_invalid", str(exc)) from exc
    return Symbol(width=grid.width, height=grid.height, marks=tuple(grid.marks), text=value)
