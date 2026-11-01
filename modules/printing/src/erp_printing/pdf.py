"""HTML-to-PDF rendering behind an interface (issue #51).

The project is MIT and the PDF backend must stay permissively licensed:
WeasyPrint is BSD-3-Clause, which ``license-policy.toml`` allows, but it
needs system libraries (Pango) that may be missing on a dev machine. So
rendering goes through :class:`PdfRenderer`:

- :class:`WeasyPrintPdfRenderer` — the production backend, imported
  lazily so a machine without Pango fails with a clear
  :class:`PdfUnavailableError` instead of at import time.
- :class:`TestDoublePdfRenderer` — a deterministic dependency-free PDF
  writer used by tests and by environments without a PDF library. It
  produces a real, parseable one-page PDF (``%PDF-1.4`` with a correct
  xref table) embedding the document's text, so tests assert on bytes
  without a system dependency.

:func:`get_pdf_renderer` picks the backend from ``PRINTING_PDF_BACKEND``
(``weasyprint`` by default, ``test-double`` for tests and dev machines
without Pango). Integration tests that need a real typeset PDF skip with
a clear reason when WeasyPrint is unavailable.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Final, Protocol

__all__ = [
    "DEFAULT_PAPER_SIZES_MM",
    "PageOptions",
    "PdfRenderer",
    "PdfUnavailableError",
    "TestDoublePdfRenderer",
    "WeasyPrintPdfRenderer",
    "get_pdf_renderer",
    "pdf_backend_available",
]


class PdfUnavailableError(Exception):
    """No PDF backend can render here (WeasyPrint/Pango missing, S3 down).

    The worker records this on the print job and the API surfaces it as
    ``503`` with this message, so the operator knows exactly what to
    install instead of debugging a generic failure.
    """


#: Paper width/height in millimetres (ISO 216 plus US sizes).
DEFAULT_PAPER_SIZES_MM: Final[dict[str, tuple[float, float]]] = {
    "A4": (210.0, 297.0),
    "A5": (148.0, 210.0),
    "Letter": (215.9, 279.4),
    "Legal": (215.9, 355.6),
}


@dataclass(frozen=True, slots=True)
class PageOptions:
    """Page geometry from the print format row (``@page`` CSS source)."""

    paper_size: str = "A4"
    orientation: str = "portrait"
    margin_top_mm: int = 15
    margin_bottom_mm: int = 15
    margin_left_mm: int = 15
    margin_right_mm: int = 15

    @property
    def page_css(self) -> str:
        """The ``@page`` rule the HTML wrapper embeds for the backend."""
        width, height = DEFAULT_PAPER_SIZES_MM.get(self.paper_size, (210.0, 297.0))
        size = f"{width:g}mm {height:g}mm"
        if self.orientation == "landscape":
            size = f"{height:g}mm {width:g}mm"
        return (
            f"@page {{ size: {size}; margin: {self.margin_top_mm}mm"
            f" {self.margin_right_mm}mm {self.margin_bottom_mm}mm"
            f" {self.margin_left_mm}mm; }}"
        )


class PdfRenderer(Protocol):
    """One HTML-to-PDF backend (production or test double)."""

    name: str

    def render_pdf(self, html: str, options: PageOptions) -> bytes:
        """Render full HTML to PDF bytes (raises :class:`PdfUnavailableError`)."""
        ...  # pragma: no cover - interface


def _strip_to_text(html: str, limit: int = 4_000) -> str:
    text = re.sub(r"<script.*?</script>", " ", html, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<style.*?</style>", " ", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


def _pdf_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


class TestDoublePdfRenderer:
    """Deterministic dependency-free PDF writer (tests, Pango-less machines).

    Emits a minimal one-page ``%PDF-1.4`` document with Helvetica text: no
    timestamps, no ids, byte-identical for identical input. It is not a
    typesetter — long text wraps crudely at 90 characters — but the bytes
    are a real PDF (correct xref offsets) that any reader opens.
    """

    name = "test-double"

    def render_pdf(self, html: str, options: PageOptions) -> bytes:
        """Render ``html`` text content to deterministic PDF bytes."""
        _ = options
        lines: list[str] = []
        for paragraph in _strip_to_text(html).split("  "):
            paragraph = paragraph.strip()
            if not paragraph:
                continue
            while len(paragraph) > 90:
                lines.append(paragraph[:90])
                paragraph = paragraph[90:]
            if paragraph:
                lines.append(paragraph)
        content = b"BT /F1 11 Tf 36 800 Td 13 TL "
        for line in lines[:60]:
            content += f"({_pdf_escape(line)}) Tj T* ".encode("latin-1", "replace")
        content += b"ET"
        objects = [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842]"
            b" /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
            b"<< /Length "
            + str(len(content)).encode("ascii")
            + b" >>\nstream\n"
            + content
            + b"\nendstream",
        ]
        out = bytearray(b"%PDF-1.4\n")
        offsets = [0]
        for number, body in enumerate(objects, start=1):
            offsets.append(len(out))
            out += f"{number} 0 obj\n".encode("ascii") + body + b"\nendobj\n"
        xref_at = len(out)
        out += f"xref\n0 {len(objects) + 1}\n".encode("ascii")
        out += b"0000000000 65535 f \n"
        for offset in offsets[1:]:
            out += f"{offset:010d} 00000 n \n".encode("ascii")
        out += (
            f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref_at}\n%%EOF".encode("ascii")
        )
        return bytes(out)


class WeasyPrintPdfRenderer:
    """Production backend: WeasyPrint (BSD-3-Clause) HTML/CSS typesetting.

    Imported lazily so environments without Pango import fine and only
    fail here, with an actionable message. Page geometry arrives as the
    ``@page`` rule the service embeds, so nothing else is configured.
    """

    name = "weasyprint"

    def __init__(self) -> None:
        try:
            import weasyprint  # type: ignore[import-not-found]  # noqa: F401
        except Exception as exc:
            raise PdfUnavailableError(
                "WeasyPrint is unavailable (it needs the Pango system library):"
                f" {exc}. Set PRINTING_PDF_BACKEND=test-double for development,"
                " or install Pango and the weasyprint package."
            ) from exc

    def render_pdf(self, html: str, options: PageOptions) -> bytes:
        """Typeset ``html`` to PDF bytes (raises :class:`PdfUnavailableError`)."""
        _ = options
        try:
            from weasyprint import HTML
        except Exception as exc:
            raise PdfUnavailableError(
                "WeasyPrint is unavailable (it needs the Pango system library):"
                f" {exc}. Set PRINTING_PDF_BACKEND=test-double for development,"
                " or install Pango and the weasyprint package."
            ) from exc
        try:
            return bytes(HTML(string=html).write_pdf())
        except Exception as exc:
            raise PdfUnavailableError(f"WeasyPrint failed to render the PDF: {exc}") from exc


def get_pdf_renderer(backend: str | None = None) -> PdfRenderer:
    """Pick the PDF backend (``PRINTING_PDF_BACKEND`` or ``backend``).

    ``weasyprint`` (default) raises :class:`PdfUnavailableError` with an
    actionable message when Pango is missing; ``test-double`` always
    works and is deterministic, for tests and Pango-less machines.
    """
    name = (backend or os.environ.get("PRINTING_PDF_BACKEND") or "weasyprint").strip().lower()
    if name in ("test-double", "testdouble", "test_double", "stub", "dummy"):
        return TestDoublePdfRenderer()
    if name == "weasyprint":
        return WeasyPrintPdfRenderer()
    raise PdfUnavailableError(
        f"unknown PRINTING_PDF_BACKEND {name!r}: expected 'weasyprint' or 'test-double'"
    )


def pdf_backend_available(backend: str | None = None) -> bool:
    """Whether :func:`get_pdf_renderer` succeeds (feature probing)."""
    try:
        get_pdf_renderer(backend)
    except PdfUnavailableError:
        return False
    return True
