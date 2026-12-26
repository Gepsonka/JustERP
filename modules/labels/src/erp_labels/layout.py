"""The layout step: a template, a stock and one row of values -> a label.

:func:`layout_label` decides everything that matters for the result: which
elements appear, where, at what font size, where lines break and how wide
a bar is. The renderers only draw what it returns, which is why the PDF,
the ZPL and the preview agree.

The result is in millimetres. With ``dots_per_mm`` the module width of a
barcode is a whole number of printer dots; anything else would give bars
of uneven width.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

from erp_labels.barcodes import MIN_MODULE_MM, BarcodeError, Symbol, encode
from erp_labels.fonts import (
    ASCENT,
    LINE_HEIGHT,
    MM_PER_POINT,
    char_width,
    missing_glyphs,
    text_width,
)
from erp_labels.model import (
    EPSILON,
    BarcodeElement,
    BoxElement,
    Definition,
    LineElement,
    Stock,
    definition_for_size,
)

__all__ = [
    "DOTS_PER_MM",
    "MAX_CHARACTERS",
    "Issue",
    "Label",
    "Rect",
    "Text",
    "layout_label",
]

#: What Zebra means by 203 and 300 dpi.
DOTS_PER_MM: Final[dict[int, float]] = {203: 8.0, 300: 300 / 25.4}

#: Longer text is cut before the layout: no label holds more, and the time a
#: label takes stays bounded whatever a document contains.
MAX_CHARACTERS: Final = 2000

#: Widest module of a one-dimensional code: more only wastes ribbon.
_MAX_BAR_MM: Final = 0.5
_SHRINK_STEP: Final = 0.5
#: Lower bars are hard to hit with a hand scanner.
_MIN_BAR_HEIGHT_MM: Final = 5.0
_BARCODE_TEXT_POINTS: Final = 8.0
_BARCODE_TEXT_MIN: Final = 5.0
#: Tall codes get larger text: this part of their height.
_BARCODE_TEXT_SHARE: Final = 0.12
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b-\u200f\u2028-\u202e\u2066-\u2069\ufeff]")


@dataclass(frozen=True, slots=True)
class Rect:
    """A filled rectangle. ``bar`` marks a part of a barcode."""

    x: float
    y: float
    width: float
    height: float
    bar: bool = False


@dataclass(frozen=True, slots=True)
class Text:
    """One line of text; ``x`` is its left end, ``baseline`` its base line."""

    x: float
    baseline: float
    size: float
    bold: bool
    text: str


@dataclass(frozen=True, slots=True)
class Issue:
    """Something the person printing should know about one element.

    An ``error`` means the element is missing from the label; printing is
    refused. A ``warning`` prints.
    """

    code: str
    level: str
    element: str
    params: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Label:
    """One laid-out label, as a person reads it (before any rotation)."""

    width: float
    height: float
    #: One group per element, so a renderer can draw an element as a unit.
    groups: tuple[tuple[Rect | Text, ...], ...]
    issues: tuple[Issue, ...]


@dataclass(frozen=True, slots=True)
class _Frame:
    x: float
    y: float
    width: float
    height: float


def _axis(anchor: str, offset: float, size: float, end: float, total: float) -> tuple[float, float]:
    """Position and size along one axis."""
    if anchor == "stretch":
        return offset, max(total - offset - end, 0)
    if anchor in ("center", "middle"):
        return (total - size) / 2 + offset, size
    if anchor in ("right", "bottom"):
        return total - offset - size, size
    return offset, size


def _frame(element: Any, width: float, height: float) -> _Frame:
    x, w = _axis(element.anchor_x, element.x, element.width, element.margin_end_x, width)
    y, h = _axis(element.anchor_y, element.y, element.height, element.margin_end_y, height)
    return _Frame(x, y, w, h)


def clean(text: str) -> str:
    """Text without control and direction characters; tabs become spaces."""
    return _CONTROL.sub("", text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", " "))


# -- Text -----------------------------------------------------------------------


#: The words of a paragraph with their widths, measured once for every size.
_Words = list[tuple[str, float]]


def _measure(text: str, *, bold: bool) -> list[_Words]:
    return [
        [(word, text_width(word, bold=bold)) for word in paragraph.split()]
        for paragraph in text.split("\n")
    ]


def _fitting(text: str, limit: float, *, bold: bool) -> int:
    """How many characters from the start fit into ``limit``."""
    width = 0.0
    for index, char in enumerate(text):
        width += char_width(char, bold=bold)
        if width > limit:
            return index
    return len(text)


def _split_word(word: str, limit: float, *, bold: bool) -> list[str]:
    """Break a word that is wider than the box."""
    parts = []
    while len(word) > (count := max(_fitting(word, limit, bold=bold), 1)):
        parts.append(word[:count])
        word = word[count:]
    return [*parts, word]


def _wrap(paragraphs: list[_Words], limit: float, *, bold: bool) -> list[str]:
    """Break text into lines of at most ``limit`` (relative to the size)."""
    space = char_width(" ", bold=bold)
    lines = []
    for words in paragraphs:
        line, used = "", 0.0
        for word, width in words:
            if line and used + space + width <= limit:
                line, used = f"{line} {word}", used + space + width
                continue
            if line:
                lines.append(line)
            line, used = word, width
            if width > limit:
                *full, line = _split_word(word, limit, bold=bold)
                lines.extend(full)
                used = text_width(line, bold=bold)
        lines.append(line)
    return lines


def _cut(line: str, limit: float, *, bold: bool) -> str:
    """The start of a line with an ellipsis, so a cut is visible."""
    room = limit - char_width("…", bold=bold)
    return line[: _fitting(line, room, bold=bold)].rstrip() + "…"


def _sizes(largest: float, smallest: float | None) -> list[float]:
    if smallest is None:
        return [largest]
    steps = math.ceil((largest - smallest) / _SHRINK_STEP)
    return [max(largest - step * _SHRINK_STEP, smallest) for step in range(steps + 1)]


def _place(element: Any, frame: _Frame, lines: list[str], size: float) -> list[Rect | Text]:
    """Align the finished lines in the box."""
    step = size * MM_PER_POINT * LINE_HEIGHT
    spare = frame.height - step * len(lines)
    top = frame.y + {"top": 0.0, "middle": spare / 2, "bottom": spare}[element.valign]
    placed: list[Rect | Text] = []
    for index, line in enumerate(lines):
        if not line:
            continue
        width = text_width(line, bold=element.bold) * size * MM_PER_POINT
        shift = {"left": 0.0, "center": 0.5, "right": 1.0}[element.align]
        placed.append(
            Text(
                x=frame.x + (frame.width - width) * shift,
                baseline=top + index * step + ASCENT * size * MM_PER_POINT,
                size=size,
                bold=element.bold,
                text=line,
            )
        )
    return placed


def _text(element: Any, frame: _Frame, text: str, issues: list[Issue]) -> list[Rect | Text]:
    capped = len(text) > MAX_CHARACTERS
    text = clean(text[:MAX_CHARACTERS])
    if not element.wrap:
        text = " ".join(text.split())
    if not text.strip():
        if capped:
            issues.append(Issue("overflow", "warning", element.id, {"text": ""}))
        return []
    missing = missing_glyphs(text, bold=element.bold)
    if missing:
        issues.append(Issue("missing_glyph", "warning", element.id, {"characters": missing[:20]}))

    paragraphs = _measure(text, bold=element.bold)
    whole = text_width(text, bold=element.bold)
    widest_word = max(width for words in paragraphs for _, width in words)

    def attempt(size: float) -> tuple[list[str], float, int]:
        limit = (frame.width + EPSILON) / (size * MM_PER_POINT)
        room = max(int((frame.height + EPSILON) / (size * MM_PER_POINT * LINE_HEIGHT)), 0)
        lines = _wrap(paragraphs, limit, bold=element.bold) if element.wrap else [text]
        allowed = min(room, element.max_lines or 1000) if element.wrap else min(room, 1)
        return lines, limit, allowed

    smallest = element.min_font_size or element.font_size
    for size in _sizes(element.font_size, element.min_font_size):
        lines, limit, allowed = attempt(size)
        # Shrink before breaking a word: a code in two pieces is hard to read.
        broken = size > smallest and widest_word > limit
        if (
            not capped
            and not broken
            and len(lines) <= allowed
            # Wrapped lines fit, unless one character is wider than the box.
            and (
                all(text_width(line, bold=element.bold) <= limit for line in lines)
                if element.wrap
                else whole <= limit
            )
        ):
            break
    else:
        issues.append(Issue("overflow", "warning", element.id, {"text": text[:60]}))
        # One line always prints, even when the box is too low for it.
        kept = lines[: max(allowed, 1)]
        if capped or len(kept) < len(lines) or text_width(kept[-1], bold=element.bold) > limit:
            kept[-1] = _cut(kept[-1], limit, bold=element.bold)
        lines = kept

    return _place(element, frame, lines, size)


# -- Barcodes -------------------------------------------------------------------


def _barcode(
    element: BarcodeElement,
    frame: _Frame,
    value: str,
    dots_per_mm: float | None,
    issues: list[Issue],
) -> list[Rect | Text]:
    value = value.strip()
    if not value:
        issues.append(Issue("barcode_empty", "warning", element.id))
        return []
    try:
        symbol = encode(element.symbology, value)
    except BarcodeError as exc:
        issues.append(Issue(exc.code, "error", element.id, exc.params))
        return []

    linear = symbol.height == 0
    module = frame.width / symbol.width
    module = min(module, _MAX_BAR_MM if linear else frame.height / symbol.height)
    if dots_per_mm is not None:
        module = math.floor(module * dots_per_mm + EPSILON) / dots_per_mm
    text = _barcode_text(symbol, frame, module) if linear and element.show_text else None
    bar_height = frame.height - (text.size * MM_PER_POINT * LINE_HEIGHT if text else 0)
    if module <= 0 or (linear and bar_height <= 0):
        issues.append(Issue("barcode_does_not_fit", "error", element.id))
        return []
    smallest = MIN_MODULE_MM[element.symbology]
    if module < smallest - 0.001 or (linear and bar_height < _MIN_BAR_HEIGHT_MM):
        issues.append(
            Issue(
                "barcode_too_small",
                "warning",
                element.id,
                {"module": f"{module:.2f}", "minimum": f"{smallest:.2f}"},
            )
        )

    shift = {"left": 0.0, "center": 0.5, "right": 1.0}[element.align]
    x = frame.x + (frame.width - symbol.width * module) * shift
    y = frame.y if linear else frame.y + (frame.height - symbol.height * module) / 2
    if dots_per_mm is not None:
        # Start on a dot, or rounding would change the width of single bars.
        x, y = round(x * dots_per_mm) / dots_per_mm, round(y * dots_per_mm) / dots_per_mm
    placed: list[Rect | Text] = [
        Rect(
            x + mark_x * module,
            y + mark_y * module,
            width * module,
            bar_height if linear else height * module,
            bar=True,
        )
        for mark_x, mark_y, width, height in symbol.marks
    ]
    if text is not None:
        placed.append(text)
    return placed


def _barcode_text(symbol: Symbol, frame: _Frame, module: float) -> Text | None:
    """The readable text below the bars, as wide as the code at most."""
    if module <= 0:
        return None
    relative = text_width(symbol.text, bold=False)
    tall = frame.height * _BARCODE_TEXT_SHARE / (MM_PER_POINT * LINE_HEIGHT)
    size = min(max(_BARCODE_TEXT_POINTS, tall), frame.width / (relative * MM_PER_POINT))
    size = max(size, _BARCODE_TEXT_MIN)
    width = relative * size * MM_PER_POINT
    line = size * MM_PER_POINT * LINE_HEIGHT
    return Text(
        x=frame.x + (frame.width - width) / 2,
        baseline=frame.y + frame.height - line + ASCENT * size * MM_PER_POINT,
        size=size,
        bold=False,
        text=symbol.text,
    )


# -- Label ----------------------------------------------------------------------


def _line(element: LineElement, frame: _Frame) -> list[Rect | Text]:
    if frame.width >= frame.height:
        return [Rect(frame.x, frame.y, frame.width, element.thickness)]
    return [Rect(frame.x, frame.y, element.thickness, frame.height)]


def _box(element: BoxElement, frame: _Frame) -> list[Rect | Text]:
    thick = min(element.thickness, frame.width / 2, frame.height / 2)
    right, bottom = frame.x + frame.width - thick, frame.y + frame.height - thick
    return [
        Rect(frame.x, frame.y, frame.width, thick),
        Rect(frame.x, bottom, frame.width, thick),
        Rect(frame.x, frame.y, thick, frame.height),
        Rect(right, frame.y, thick, frame.height),
    ]


def _outside(items: Sequence[Rect | Text], width: float, height: float) -> bool:
    slack = 0.1
    for item in items:
        if isinstance(item, Rect):
            box = (item.x, item.y, item.x + item.width, item.y + item.height)
        else:
            size = item.size * MM_PER_POINT
            wide = text_width(item.text, bold=item.bold) * size
            box = (item.x, item.baseline - 0.72 * size, item.x + wide, item.baseline)
        if box[0] < -slack or box[1] < -slack:
            return True
        if box[2] > width + slack or box[3] > height + slack:
            return True
    return False


def layout_label(
    definition: Definition,
    stock: Stock,
    values: Mapping[str, str],
    *,
    dots_per_mm: float | None = None,
) -> Label:
    """Lay out one label.

    ``values`` maps element ids to the text to show: static texts in the
    print language and evaluated expressions, prefix and suffix included.
    """
    width, height = stock.canvas
    issues: list[Issue] = []
    groups: list[tuple[Rect | Text, ...]] = []
    for element in definition_for_size(definition, width, height):
        frame = _frame(element, width, height)
        if isinstance(element, LineElement):
            items = _line(element, frame)
        elif isinstance(element, BoxElement):
            items = _box(element, frame)
        elif isinstance(element, BarcodeElement):
            items = _barcode(element, frame, values.get(element.id, ""), dots_per_mm, issues)
        else:
            items = _text(element, frame, values.get(element.id, ""), issues)
        if not items:
            continue
        if _outside(items, width, height):
            issues.append(Issue("outside_label", "warning", element.id))
        groups.append(tuple(items))
    return Label(width, height, tuple(groups), tuple(issues))
