"""From a print request to checked labels: the step the preview and the job share.

:func:`prepare` reads the values with the caller's rights, lays out every
row and collects the problems. The preview shows its result, printing pins
it; so a preview never shows more, or anything else, than the print.
"""

from __future__ import annotations

import asyncio
import base64
import io
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.sdk import EngineHandle

from erp_labels.barcodes import ean13_check_digit
from erp_labels.data import MAX_COPIES, Reader, RowValues, enabled_modules, expressions_of
from erp_labels.layout import DOTS_PER_MM, Issue, Label, layout_label
from erp_labels.limits import Budget, TooHeavyError
from erp_labels.model import (
    BarcodeElement,
    Definition,
    FieldElement,
    Stock,
    TextElement,
    localize,
)
from erp_labels.raster import preview_image

__all__ = [
    "MAX_LABELS",
    "MAX_ROWS",
    "Prepared",
    "RowRequest",
    "check_output",
    "in_thread",
    "prepare",
    "preview_png",
    "sample_values",
]

#: Different labels in one job, and labels in total. A full roll has about
#: 1000 to 2500 labels; the limits keep a job at a few seconds.
MAX_ROWS: Final = 500
MAX_LABELS: Final = 5000

#: For checking all labels of a request; 500 shipped labels take under a second.
_LAYOUT_SECONDS: Final = 15.0


@dataclass(frozen=True, slots=True)
class RowRequest:
    """One row to print: a document, or one line of it."""

    document_id: UUID
    row_id: UUID | None = None
    copies: int = 1


@dataclass(slots=True)
class Prepared:
    """Checked rows. Only one label is kept: hundreds of QR codes fill the memory."""

    rows: list[RowValues]
    shown: Label
    #: What the layout found, by row.
    issues: list[tuple[Issue, ...]]
    copies: list[int]
    reader: Reader

    @property
    def problems(self) -> list[tuple[int, Issue]]:
        """Every issue with the index of its row."""
        found: list[tuple[int, Issue]] = []
        for index, (row, issues) in enumerate(zip(self.rows, self.issues, strict=True)):
            # A value that failed leaves an empty barcode: one message is enough.
            failed = {issue.element for issue in row.issues}
            found.extend((index, issue) for issue in row.issues)
            found.extend((index, i) for i in issues if i.element not in failed)
        return found


def check_output(stock: Stock, output: str, dpi: int | None, start: int) -> None:
    """Refuse combinations that cannot print."""
    if output == "zpl":
        if stock.kind != "roll":
            raise errors.ValidationError(
                "ZPL is for label rolls; print sheets as PDF",
                field_errors=[{"field": "format", "message": "needs a roll"}],
            )
        if dpi not in DOTS_PER_MM:
            raise errors.ValidationError(
                "ZPL needs the resolution of the printer: 203 or 300 dpi",
                field_errors=[{"field": "dpi", "message": "must be 203 or 300"}],
            )
    if start != 1 and (stock.kind != "sheet" or start > stock.per_sheet):
        raise errors.ValidationError(
            f"the start position must be between 1 and {stock.per_sheet}"
            if stock.kind == "sheet"
            else "only sheets have a start position",
            field_errors=[{"field": "start", "message": "out of range"}],
        )


async def in_thread[T](work: Callable[[], T], budget: Budget) -> T:
    """Run ``work`` in a thread and never leave it behind.

    A thread cannot be cancelled. When the caller is, the budget tells the
    thread to stop, and the caller waits for that: a retry then never runs
    beside the attempt it replaces.
    """
    task = asyncio.ensure_future(asyncio.to_thread(work))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        budget.stop()
        await asyncio.wait({task})
        if not task.cancelled():
            task.exception()  # seen: nobody else asks for it
        raise


async def prepare(
    engine: EngineHandle,
    *,
    entity: str,
    definition: Definition,
    stock: Stock,
    dots_per_mm: float | None,
    requested: Sequence[RowRequest],
    show: int = 0,
) -> Prepared:
    """Read, evaluate and lay out the requested rows; keep the label ``show``."""
    if len(requested) > MAX_ROWS:
        raise errors.ValidationError(f"at most {MAX_ROWS} different labels at once")
    total = sum(item.copies for item in requested)
    if total > MAX_LABELS or any(item.copies > MAX_COPIES for item in requested):
        raise errors.ValidationError(
            f"at most {MAX_COPIES} copies of a label and {MAX_LABELS} labels at once",
            code="labels.error.too_many_labels",
            params={"copies": MAX_COPIES, "labels": MAX_LABELS},
            field_errors=[{"field": "rows", "message": "too many labels"}],
        )
    reader = Reader(engine, modules=await enabled_modules(engine))
    ids = list(dict.fromkeys(item.document_id for item in requested))
    available = {
        (row.document_id, row.row_id): row for row in await reader.rows(entity, definition, ids)
    }
    rows = []
    for item in requested:
        row = available.get((item.document_id, item.row_id))
        if row is None:
            raise errors.NotFound("A row to print is no longer in its document")
        rows.append(row)

    budget = Budget(seconds=_LAYOUT_SECONDS, dots_per_mm=dots_per_mm)

    def lay_out() -> tuple[Label, list[tuple[Issue, ...]]]:
        shown, issues = None, []
        for index, row in enumerate(rows):
            label = layout_label(definition, stock, row.values, dots_per_mm=dots_per_mm)
            budget.add(label, row.values)
            issues.append(label.issues)
            if shown is None or index == show:
                shown = label
        assert shown is not None  # noqa: S101 -- a request has at least one row
        return shown, issues

    try:
        shown, issues = await in_thread(lay_out, budget)
    except TooHeavyError as exc:
        raise errors.ValidationError(
            "these labels are too much work for one print",
            code="labels.error.too_heavy",
            field_errors=[{"field": "rows", "message": "too much work"}],
        ) from exc
    return Prepared(rows, shown, issues, [item.copies for item in requested], reader)


def sample_values(definition: Definition, language: str) -> dict[str, str]:
    """Stand-in values for a preview without a document: the field names."""
    values: dict[str, str] = {}
    expressions = expressions_of(definition)
    for element in definition.elements:
        if isinstance(element, TextElement):
            values[element.id] = localize(element.text, language)
        elif isinstance(element, FieldElement):
            name = expressions[element.id].removeprefix("doc.").rpartition(".")[2]
            values[element.id] = (
                localize(element.prefix, language) + name + localize(element.suffix, language)
            )
        elif isinstance(element, BarcodeElement):
            digits = "599000000001"
            values[element.id] = (
                f"{digits}{ean13_check_digit(digits)}"
                if element.symbology == "ean13"
                else "SAMPLE-001"
            )
    return values


async def preview_png(label: Label, dpi: int) -> str:
    """The label as a base64 PNG, one pixel per printer dot."""

    def draw() -> str:
        buffer = io.BytesIO()
        preview_image(label, DOTS_PER_MM[dpi]).save(buffer, "PNG", optimize=True)
        return base64.b64encode(buffer.getvalue()).decode("ascii")

    return await asyncio.to_thread(draw)


def issue_json(issue: Issue, row: int | None = None) -> dict[str, Any]:
    """An issue for the client, which translates ``code``."""
    out: dict[str, Any] = {
        "code": issue.code,
        "level": issue.level,
        "element": issue.element,
        "params": dict(issue.params),
    }
    if row is not None:
        out["row"] = row
    return out
