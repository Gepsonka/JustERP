"""PDF renderer tests (issue #51): the interface, the deterministic test
double, and the WeasyPrint adapter (skipped when Pango is unavailable).

Pure tests: no database needed. The test double must emit byte-identical
PDFs for identical input (idempotent reruns) and real readers must accept
the xref table.
"""

from __future__ import annotations

import os
import re

import pytest

from erp_printing.pdf import (
    PageOptions,
    PdfUnavailableError,
    TestDoublePdfRenderer,
    WeasyPrintPdfRenderer,
    get_pdf_renderer,
    pdf_backend_available,
)

HTML = "<html><body><h1>Acme Corp</h1><p>Total $1,234.50</p></body></html>"


def test_test_double_is_valid_pdf() -> None:
    pdf = TestDoublePdfRenderer().render_pdf(HTML, PageOptions())
    assert pdf.startswith(b"%PDF-1.4\n")
    assert pdf.rstrip().endswith(b"%%EOF")
    assert b"Acme Corp" in pdf
    # The xref offsets point at real objects.
    xref_at = int(pdf.split(b"startxref\n")[1].split(b"\n")[0])
    assert pdf[xref_at:].startswith(b"xref\n")
    body = pdf.decode("latin-1")
    offsets = [
        int(line.split(" ")[0])
        for line in body.split("xref\n")[1].splitlines()[1:]
        if line.endswith(" 00000 n ")
    ]
    assert len(offsets) == 5
    for offset, number in zip(offsets, range(1, len(offsets) + 1), strict=True):
        assert pdf[offset:].startswith(f"{number} 0 obj".encode("ascii"))


def test_test_double_is_deterministic() -> None:
    renderer = TestDoublePdfRenderer()
    first = renderer.render_pdf(HTML, PageOptions())
    second = renderer.render_pdf(HTML, PageOptions())
    assert first == second
    assert b"CreationDate" not in first


def test_get_renderer_test_double_by_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PRINTING_PDF_BACKEND", "test-double")
    assert isinstance(get_pdf_renderer(), TestDoublePdfRenderer)


def test_get_renderer_unknown_backend_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PRINTING_PDF_BACKEND", "prince")
    with pytest.raises(PdfUnavailableError, match="unknown"):
        get_pdf_renderer()


def test_page_options_landscape_swaps_size() -> None:
    css = PageOptions(paper_size="A4", orientation="landscape").page_css
    assert "297" in css and "210" in css
    portrait = PageOptions(paper_size="Letter", orientation="portrait").page_css
    assert "215.9mm" in portrait and "279.4mm" in portrait


def test_weasyprint_adapter_skips_without_pango() -> None:
    try:
        import weasyprint  # noqa: F401
    except Exception:
        with pytest.raises(PdfUnavailableError, match="Pango"):
            WeasyPrintPdfRenderer()
        return
    pytest.skip("WeasyPrint is installed: covered by the integration test below")


@pytest.mark.skipif(
    not pdf_backend_available("weasyprint"),
    reason="WeasyPrint/Pango is unavailable here; the test double covers rendering",
)
def test_weasyprint_renders_real_pdf() -> None:
    pdf = WeasyPrintPdfRenderer().render_pdf(HTML, PageOptions())
    assert pdf.startswith(b"%PDF-")
    assert len(pdf) > 1_000


def test_pdf_backend_available_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PRINTING_PDF_BACKEND", "test-double")
    assert pdf_backend_available() is True
    monkeypatch.setenv("PRINTING_PDF_BACKEND", "no-such-backend")
    assert pdf_backend_available() is False
    monkeypatch.delenv("PRINTING_PDF_BACKEND", raising=False)
    os.environ.pop("PRINTING_PDF_BACKEND", None)
