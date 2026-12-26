"""A laid-out label as dots: for the ZPL file and for the preview.

Text is drawn character by character at the positions the font metrics
give, without anti-aliasing: a thermal printer only knows black and white.
"""

from __future__ import annotations

import math
from collections.abc import Iterator
from dataclasses import dataclass

from PIL import Image, ImageDraw

from erp_labels.fonts import MM_PER_POINT, char_width, pixel_font, text_width
from erp_labels.layout import Label, Rect, Text

__all__ = ["Block", "blocks", "preview_image", "rotate"]


@dataclass(frozen=True, slots=True)
class Block:
    """Dots at a position. ``image`` is ``None`` for a solid rectangle."""

    x: int
    y: int
    width: int
    height: int
    image: Image.Image | None


def _span(start: float, length: float, scale: float) -> tuple[int, int]:
    """First dot and number of dots; both edges round, so neighbours touch."""
    first = round(start * scale)
    return first, max(round((start + length) * scale) - first, 1)


def _text_block(text: Text, scale: float) -> Block | None:
    size = text.size * MM_PER_POINT * scale
    pad = math.ceil(size / 2) + 1
    width = math.ceil(text_width(text.text, bold=text.bold) * size) + 2 * pad
    # Work on a grid that starts on a whole dot; the fraction moves the glyphs.
    left = math.floor(text.x * scale)
    base = round(text.baseline * scale)
    above = math.ceil(size * 1.2)
    image = Image.new("1", (width, above + math.ceil(size * 0.4)), 0)
    draw = ImageDraw.Draw(image)
    draw.fontmode = "1"
    font = pixel_font(size, bold=text.bold)
    position = pad + text.x * scale - left
    for char in text.text:
        draw.text((round(position), above), char, fill=1, font=font, anchor="ls")
        position += char_width(char, bold=text.bold) * size
    box = image.getbbox()
    if box is None:
        return None
    image = image.crop(box)
    return Block(left - pad + box[0], base - above + box[1], *image.size, image)


def _barcode_block(bars: list[Rect], scale: float) -> Block:
    spans = [(_span(b.x, b.width, scale), _span(b.y, b.height, scale)) for b in bars]
    left = min(x for (x, _), _ in spans)
    top = min(y for _, (y, _) in spans)
    right = max(x + w for (x, w), _ in spans)
    bottom = max(y + h for _, (y, h) in spans)
    image = Image.new("1", (right - left, bottom - top), 0)
    draw = ImageDraw.Draw(image)
    for (x, w), (y, h) in spans:
        draw.rectangle((x - left, y - top, x - left + w - 1, y - top + h - 1), fill=1)
    return Block(left, top, *image.size, image)


def blocks(label: Label, scale: float) -> Iterator[Block]:
    """The label as blocks of dots, ``scale`` dots to the millimetre."""
    for group in label.groups:
        bars = [item for item in group if isinstance(item, Rect) and item.bar]
        if bars:
            yield _barcode_block(bars, scale)
        for item in group:
            if isinstance(item, Text):
                block = _text_block(item, scale)
                if block is not None:
                    yield block
            elif not item.bar:
                (x, w), (y, h) = (
                    _span(item.x, item.width, scale),
                    _span(item.y, item.height, scale),
                )
                yield Block(x, y, w, h, None)


def rotate(block: Block, canvas_height: int) -> Block:
    """The block on a label turned clockwise by 90 degrees."""
    image = block.image
    if image is not None:
        image = image.transpose(Image.Transpose.ROTATE_270)
    return Block(canvas_height - block.y - block.height, block.x, block.height, block.width, image)


def preview_image(label: Label, scale: float) -> Image.Image:
    """The label as black and white picture, as a person reads it."""
    size = (max(round(label.width * scale), 1), max(round(label.height * scale), 1))
    canvas = Image.new("1", size, 1)
    draw = ImageDraw.Draw(canvas)
    for block in blocks(label, scale):
        if block.image is None:
            x, y = block.x, block.y
            draw.rectangle((x, y, x + block.width - 1, y + block.height - 1), fill=0)
        else:
            canvas.paste(0, (block.x, block.y), block.image)
    return canvas
