"""PDFs and clean previews, made in a child process that can be killed (issue #477).

A layout can be too heavy for the typesetter, and nobody can tell before. So
nothing of it runs in the worker or the API: :func:`render_pdfs` and
:func:`clean_preview` start a child with limits (:mod:`erp_core.child_process`),
as :mod:`erp_printing.sandbox` does for the templates.

Loading WeasyPrint takes about a second, laying out a normal page less than a
tenth of that. So a child makes many PDFs: one for a single print, a chunk of
documents for a ZIP.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Final

from erp_core import errors
from erp_core.child_process import (
    ChildBusyError,
    ChildError,
    ChildLimits,
    ChildOutOfMemoryError,
    ChildTooSlowError,
    run_child,
)

from erp_printing.pdf import PageOptions, PdfUnavailableError, pdf_backend_name
from erp_printing.prints import FailureReason
from erp_printing.sandbox import RENDER_TIMEOUT_SECONDS, TemplateStoppedError

__all__ = [
    "PdfLayoutError",
    "clean_preview",
    "render_pdfs",
    "stop_reason",
    "stopped_problem",
]

_PDF_CHILD: Final = Path(__file__).with_name("_pdf_child.py")
_PREVIEW_CHILD: Final = Path(__file__).with_name("_preview_child.py")

#: A combined batch of 500 invoices with 20 lines each needs a bit more than half.
_PDF_MEMORY_BYTES: Final = 2 * 1024**3
_PREVIEW_MEMORY_BYTES: Final = 512 * 1024**2
#: Everything one child returns; the worker holds it in its own memory.
_PDF_BYTES: Final = 200_000_000
_PREVIEW_BYTES: Final = 20_000_000

_TEXTS: Final[dict[FailureReason, str]] = {
    "too_heavy": "The print took too long.",
    "out_of_memory": "The print needs too much memory.",
    "crashed": "The program that makes the print stopped unexpectedly.",
}


class PdfLayoutError(Exception):
    """The backend cannot lay out this HTML. The text is the type of its error."""


async def render_pdfs(pages: Sequence[str], options: PageOptions, *, seconds: float) -> list[bytes]:
    """One PDF for each HTML page; ``seconds`` is for all of them.

    Raises :class:`PdfLayoutError`, :class:`PdfUnavailableError` or, when the
    child was stopped or crashed, a :class:`ChildError`.
    """
    request = json.dumps({"pages": list(pages), "options": asdict(options)}).encode()
    limits = ChildLimits(seconds, _PDF_MEMORY_BYTES, _PDF_BYTES)
    answer = await run_child(_PDF_CHILD, request, limits, pdf_backend_name())
    start = answer.index(b"\n") + 1
    head = json.loads(answer[:start])
    if "unavailable" in head:
        raise PdfUnavailableError(head["unavailable"])
    if "layout" in head:
        raise PdfLayoutError(head["layout"])
    pdfs = []
    for size in head["sizes"]:
        pdfs.append(answer[start : start + size])
        start += size
    return pdfs


async def clean_preview(html: str) -> str:
    """``html`` without anything active or fetched (:mod:`erp_printing.sanitize`)."""
    limits = ChildLimits(RENDER_TIMEOUT_SECONDS, _PREVIEW_MEMORY_BYTES, _PREVIEW_BYTES)
    return (await run_child(_PREVIEW_CHILD, html.encode(), limits)).decode()


def stop_reason(error: ChildError | TemplateStoppedError) -> FailureReason:
    """What a print keeps of a child that was stopped or crashed."""
    match error.cause if isinstance(error, TemplateStoppedError) else error:
        case ChildTooSlowError():
            return "too_heavy"
        case ChildOutOfMemoryError():
            return "out_of_memory"
        case _:
            return "crashed"


def stopped_problem(
    error: ChildError | ChildBusyError | TemplateStoppedError,
) -> errors.DomainError:
    """The same for a request that waits for its answer, in the person's language."""
    if isinstance(error, ChildBusyError):
        busy = errors.ConflictError(
            "Too many prints are being made right now. Try again shortly.",
            code="printing.error.busy",
        )
        busy.details = {"reason": "busy", "retryable": True}
        return busy
    reason = stop_reason(error)
    return errors.ValidationError(_TEXTS[reason], code=f"printing.jobs.error.{reason}")
