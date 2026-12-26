"""The label font: one pair of files behind every output.

The PDF embeds the font, the ZPL and the preview draw it as dots. Widths
come from the same file in all of them, so a line breaks at the same word
on paper, on the label printer and on screen.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Final

from PIL import ImageFont
from reportlab.pdfbase.ttfonts import TTFont

__all__ = [
    "ASCENT",
    "LINE_HEIGHT",
    "MM_PER_POINT",
    "font_path",
    "metrics_font",
    "missing_glyphs",
    "pixel_font",
    "text_width",
]

MM_PER_POINT: Final = 25.4 / 72

#: Roboto, Apache-2.0 (``assets/Roboto-LICENSE.txt``).
_ASSETS: Final = Path(__file__).parent / "assets"

#: Distance from the top of a line to its baseline, and between two lines,
#: relative to the font size (from the metrics of the font).
ASCENT: Final = 1900 / 2048
LINE_HEIGHT: Final = 2400 / 2048


def font_path(*, bold: bool) -> str:
    """The font file for a weight."""
    return str(_ASSETS / f"Roboto-{'Bold' if bold else 'Regular'}.ttf")


@lru_cache(maxsize=2)
def metrics_font(*, bold: bool) -> TTFont:
    """The parsed font, for widths and for embedding into a PDF."""
    return TTFont("LabelBold" if bold else "Label", font_path(bold=bold))


@lru_cache(maxsize=256)
def pixel_font(size_px: float, *, bold: bool) -> ImageFont.FreeTypeFont:
    """The font for drawing dots."""
    return ImageFont.truetype(font_path(bold=bold), size_px, layout_engine=ImageFont.Layout.BASIC)


@lru_cache(maxsize=2)
def _widths(*, bold: bool) -> tuple[dict[int, float], float]:
    """Width by code point, and the one of a character the font lacks."""
    face = metrics_font(bold=bold).face
    known = {code: float(width) / 1000 for code, width in face.charWidths.items()}
    return known, float(face.defaultWidth) / 1000


def char_width(char: str, *, bold: bool) -> float:
    """Advance width of a character, relative to the font size."""
    known, default = _widths(bold=bold)
    return known.get(ord(char), default)


def text_width(text: str, *, bold: bool) -> float:
    """Width of a line relative to the font size."""
    known, default = _widths(bold=bold)
    return sum(known.get(ord(char), default) for char in text)


def missing_glyphs(text: str, *, bold: bool) -> str:
    """The characters the font cannot draw."""
    glyphs = metrics_font(bold=bold).face.charToGlyph
    return "".join(dict.fromkeys(c for c in text if not c.isspace() and ord(c) not in glyphs))
