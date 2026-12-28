"""PDFs and previews made in a child process: with the real typesetter, and its limits."""

from __future__ import annotations

import time
from typing import Any

import pytest
from erp_core.child_process import (
    ChildBusyError,
    ChildCrashedError,
    ChildError,
    ChildLimits,
    ChildOutOfMemoryError,
    ChildTooSlowError,
    live_children,
)
from erp_printing import rendering
from erp_printing.pdf import (
    PageOptions,
    PdfUnavailableError,
    TestDoublePdfRenderer,
    WeasyPrintPdfRenderer,
)
from erp_printing.prints import FailureReason
from erp_printing.rendering import clean_preview, render_pdfs, stop_reason, stopped_problem
from erp_printing.sandbox import TemplateStoppedError
from erp_printing.sanitize import sanitize_preview_html
from erp_printing.service import wrap_document_html
from printing_helpers import CALLER, PNG, needs_weasyprint

#: Minutes of work and gigabytes of memory for the typesetter.
HEAVY = "<table>" + "<tr><td>x</td></tr>" * 50_000 + "</table>"


async def test_one_child_makes_a_pdf_of_every_page() -> None:
    pages = [f"<p>Page {number}</p>" for number in range(3)]
    pdfs = await render_pdfs(pages, PageOptions(), seconds=60, caller=CALLER)
    assert pdfs == [TestDoublePdfRenderer().render_pdf(page, PageOptions()) for page in pages]


async def test_a_missing_backend_says_what_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PRINTING_PDF_BACKEND", "prince")
    with pytest.raises(PdfUnavailableError, match="prince"):
        await render_pdfs(["<p>x</p>"], PageOptions(), seconds=60, caller=CALLER)


@needs_weasyprint
async def test_the_real_typesetter_works_in_the_child(monkeypatch: pytest.MonkeyPatch) -> None:
    """With fonts, embedded images, and nothing it may not have."""
    monkeypatch.setenv("PRINTING_PDF_BACKEND", "weasyprint")
    body = f'<h1>Árvíztűrő</h1><img src="data:image/png;base64,{PNG}">'
    page = wrap_document_html(body, header_html="Fejléc", footer_html="Lábléc")
    [first, second] = await render_pdfs([page, page], PageOptions(), seconds=120, caller=CALLER)
    assert first.count(b"/Subtype /Image") >= 1
    # The embedded fonts are most of the file.
    direct = WeasyPrintPdfRenderer().render_pdf(page, PageOptions())
    assert abs(len(first) - len(direct)) < 100
    assert second.startswith(b"%PDF")


@needs_weasyprint
async def test_a_heavy_layout_is_killed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PRINTING_PDF_BACKEND", "weasyprint")
    with pytest.raises(ChildTooSlowError):
        await render_pdfs([wrap_document_html(HEAVY)], PageOptions(), seconds=3, caller=CALLER)
    assert not live_children


@needs_weasyprint
async def test_a_layout_that_needs_too_much_memory_is_killed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PRINTING_PDF_BACKEND", "weasyprint")
    monkeypatch.setenv("PRINTING_PDF_MEMORY_MB", "400")
    with pytest.raises(ChildOutOfMemoryError):
        await render_pdfs([wrap_document_html(HEAVY)], PageOptions(), seconds=600, caller=CALLER)
    assert not live_children


@pytest.mark.parametrize(("given", "used"), [("64", 256), ("300", 300), ("", 2048)])
async def test_a_pdf_gets_at_least_the_memory_it_cannot_do_without(
    monkeypatch: pytest.MonkeyPatch, given: str, used: int
) -> None:
    limits: list[ChildLimits] = []

    async def child(_script: Any, _request: bytes, limit: ChildLimits, *_: Any, **__: Any) -> bytes:
        limits.append(limit)
        raise ChildOutOfMemoryError("enough seen")

    monkeypatch.setattr(rendering, "run_child", child)
    monkeypatch.setenv("PRINTING_PDF_MEMORY_MB", given)
    with pytest.raises(ChildOutOfMemoryError):
        await render_pdfs(["<p>x</p>"], PageOptions(), seconds=1, caller=CALLER)
    assert [limit.memory_bytes for limit in limits] == [used * 1024**2]


async def test_a_preview_is_cleaned() -> None:
    html = '<h1 onclick="x()">Árvíz</h1><script>alert(1)</script><p style="color: red">é</p>'
    assert await clean_preview(html, caller=CALLER) == sanitize_preview_html(html)


async def test_a_preview_that_takes_too_long_does_not_stop_the_api(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cleaning this takes minutes, and used to run between the requests of everybody."""
    monkeypatch.setattr(rendering, "RENDER_TIMEOUT_SECONDS", 1.0)
    started = time.monotonic()
    with pytest.raises(ChildTooSlowError):
        await clean_preview("<style>" + "url()" * 200_000 + "</style>", caller=CALLER)
    assert time.monotonic() - started < 60
    assert not live_children


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (ChildTooSlowError("killed after 10 s"), "too_heavy"),
        (ChildOutOfMemoryError("exit 86"), "out_of_memory"),
        (ChildCrashedError("exit -6"), "crashed"),
    ],
)
def test_a_stopped_child_has_a_reason_of_its_own(error: ChildError, reason: FailureReason) -> None:
    for stopped in (error, TemplateStoppedError("template render stopped", error)):
        assert stop_reason(stopped) == reason
        problem = stopped_problem(stopped)
        assert problem.code == f"printing.jobs.error.{reason}"
        assert str(error) not in str(problem)


def test_a_full_house_says_try_again() -> None:
    problem = stopped_problem(ChildBusyError("no place within 15 s"))
    assert problem.details == {"reason": "busy", "retryable": True}
    assert "15 s" not in str(problem)
