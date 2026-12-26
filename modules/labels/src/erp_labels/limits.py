"""How much work one print may be.

Templates and values come from people, so the work has to be bounded by what
it costs, not only by the number of rows: sixty QR codes on a poster-sized
label are a thousand times the work of an item label. A :class:`Budget`
counts while the labels are laid out, and stops at the first row too many.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Mapping
from typing import Final

from erp_labels.fonts import LINE_HEIGHT, MM_PER_POINT, text_width
from erp_labels.layout import Label, Rect

__all__ = ["MAX_BYTES", "Budget", "TooHeavyError"]

#: Bars, squares and characters of all different labels of a print.
_MAX_MARKS: Final = 2_000_000
#: Printer dots covered by text and barcodes (ZPL only): 500 different
#: labels of 100 x 150 mm at 300 dpi need about a fifth of it.
_MAX_DOTS: Final = 2_000_000_000
#: Size of the finished file.
MAX_BYTES: Final = 50_000_000


class TooHeavyError(Exception):
    """The print is more work than one job may take."""


def _picture_area(label: Label) -> float:
    """Square millimetres that become bitmaps in a ZPL file."""
    area = 0.0
    for group in label.groups:
        bars = [item for item in group if isinstance(item, Rect) and item.bar]
        if bars:
            width = max(b.x + b.width for b in bars) - min(b.x for b in bars)
            area += width * (max(b.y + b.height for b in bars) - min(b.y for b in bars))
        for item in group:
            if not isinstance(item, Rect):
                size = item.size * MM_PER_POINT
                area += text_width(item.text, bold=item.bold) * size * size * LINE_HEIGHT
    return area


class Budget:
    """What is left of the time and the size of one print.

    Not a timer that interrupts: whoever works calls it between the rows. So
    a thread nobody waits for any more ends by itself, soon.
    """

    def __init__(self, *, seconds: float, dots_per_mm: float | None) -> None:
        self._end = time.monotonic() + seconds
        self._dots_per_mm = dots_per_mm or 0.0
        self._marks = 0
        self._dots = 0.0
        self._stopped = threading.Event()

    def stop(self) -> None:
        """Let the work end at the next row; called from another thread."""
        self._stopped.set()

    def check(self, size: int = 0) -> None:
        """Raise when time is up, the file is too big or nobody waits any more."""
        if self._stopped.is_set() or time.monotonic() > self._end or size > MAX_BYTES:
            raise TooHeavyError

    def add(self, label: Label, values: Mapping[str, str]) -> None:
        """Count one laid-out label."""
        self._marks += sum(len(group) for group in label.groups)
        self._marks += sum(len(value) for value in values.values())
        if self._dots_per_mm:
            self._dots += _picture_area(label) * self._dots_per_mm**2
        if self._marks > _MAX_MARKS or self._dots > _MAX_DOTS:
            raise TooHeavyError
        self.check()
