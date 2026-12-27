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

Both backends sanitize with :func:`erp_printing.sanitize.sanitize_pdf_html`
first and WeasyPrint additionally resolves URLs through :func:`data_image`,
which allows only size-capped ``data:`` URIs:
a tenant template can never make the worker fetch ``http(s)``/``file``/
``ftp`` URLs or read local files (blind SSRF at least, exfiltrated file
contents at worst). Logos arrive as ``data:`` URIs pasted into the
template — never as URLs resolved at render time.

The worker never calls a backend itself: a layout can be too heavy, so
:func:`erp_printing.rendering.render_pdfs` runs it in a child process.

:func:`get_pdf_renderer` picks the backend from ``PRINTING_PDF_BACKEND``
(``weasyprint`` by default, ``test-double`` for tests and dev machines
without Pango). Integration tests that need a real typeset PDF skip with
a clear reason when WeasyPrint is unavailable.
"""

from __future__ import annotations

import base64
import logging
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Final, Protocol

from erp_printing.sanitize import sanitize_pdf_html

__all__ = [
    "DEFAULT_PAPER_SIZES_MM",
    "MAX_DATA_URI_BYTES",
    "PageOptions",
    "PdfRenderer",
    "PdfUnavailableError",
    "TestDoublePdfRenderer",
    "WeasyPrintPdfRenderer",
    "data_image",
    "get_pdf_renderer",
    "pdf_backend_available",
    "pdf_backend_name",
]


class PdfUnavailableError(Exception):
    """No PDF backend can render here (WeasyPrint/Pango missing, no storage).

    Never for a document the backend cannot lay out: that is any other
    exception of :meth:`PdfRenderer.render_pdf`.

    The worker records this on the print job and the API surfaces it as
    ``503`` with this message, so the operator knows exactly what to
    install instead of debugging a generic failure.
    """


#: ``data:`` URIs are the only remote content the PDF backend resolves
#: (letterhead logos pasted into the template). Decoded payloads past
#: this are rejected, so a pasted megabyte-scale image fails fast with a
#: clear error instead of bloating the worker.
MAX_DATA_URI_BYTES: Final[int] = 2_000_000

#: Paper width/height in millimetres (ISO 216 plus US sizes).
DEFAULT_PAPER_SIZES_MM: Final[dict[str, tuple[float, float]]] = {
    "A3": (297.0, 420.0),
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
    custom_width_mm: int | None = None
    custom_height_mm: int | None = None
    show_page_numbers: bool = True
    #: The page number, in the language of the document.
    page_number_text: str = "Page {page} of {pages}"

    @property
    def page_css(self) -> str:
        """The ``@page`` rule the HTML wrapper embeds for the backend."""
        if self.paper_size == "Custom" and self.custom_width_mm and self.custom_height_mm:
            width, height = float(self.custom_width_mm), float(self.custom_height_mm)
        else:
            width, height = DEFAULT_PAPER_SIZES_MM.get(self.paper_size, (210.0, 297.0))
        size = f"{width:g}mm {height:g}mm"
        if self.orientation == "landscape":
            size = f"{height:g}mm {width:g}mm"
        css = (
            f"@page {{ size: {size}; margin: {self.margin_top_mm}mm"
            f" {self.margin_right_mm}mm {self.margin_bottom_mm}mm"
            f" {self.margin_left_mm}mm; }}"
        )
        if self.show_page_numbers:
            css += (
                f"\n@page {{ @bottom-right {{ content: {self._page_number_css};"
                " font-family: sans-serif; font-size: 8pt; color: #555; } }"
            )
        return css

    @property
    def _page_number_css(self) -> str:
        """:attr:`page_number_text` as CSS ``content``."""
        counters = {"{page}": "counter(page)", "{pages}": "counter(pages)"}
        parts = re.split(r"({pages?})", self.page_number_text)
        return " ".join(
            counters.get(part) or '"' + re.sub(r'["\\<\n]', "", part) + '"'
            for part in parts
            if part
        )


class PdfRenderer(Protocol):
    """One HTML-to-PDF backend (production or test double)."""

    name: str

    def render_pdf(self, html: str, options: PageOptions) -> bytes:
        """Render full HTML to PDF bytes; an exception means it cannot be laid out."""
        ...  # pragma: no cover - interface

    def render_joined(self, pages: Sequence[str], options: PageOptions) -> bytes:
        """One PDF of many documents, each as :meth:`render_pdf` makes it alone."""
        ...  # pragma: no cover - interface


def _strip_to_text(html: str, limit: int = 4_000) -> str:
    text = re.sub(r"<script.*?</script>", " ", html, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<style.*?</style>", " ", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


def _pdf_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def data_image(url: str) -> tuple[str, bytes]:
    """The type and bytes of an embedded image, the only URL a print resolves.

    ``file://``, ``http(s)://``, ``ftp://``, protocol-relative, and
    relative URLs all raise :class:`ValueError` — the worker never
    fetches or reads for a tenant template. WeasyPrint catches the
    failure per resource and skips it, so a hostile reference degrades
    to a missing image instead of a request. An embedded SVG resolves its
    own references here too. ``base_url`` is always ``None`` and
    ``attachments`` are never passed, so there is no second resolution path.
    """
    if not url.lower().startswith("data:"):
        raise ValueError(f"URL fetching is disabled for print templates: {url!r}")
    header, comma, payload = url[5:].partition(",")
    if not comma:
        raise ValueError(f"malformed data: URI (no payload): {url[:60]!r}")
    parts = header.split(";")
    mime = parts[0].strip().lower() or "text/plain"
    if len(parts) != 2 or parts[1].strip().lower() != "base64":
        raise ValueError("only base64 data: URIs are allowed in print templates")
    if not mime.startswith("image/"):
        raise ValueError(f"only image data: URIs are allowed, not {mime!r}")
    try:
        # binascii.Error subclasses ValueError: one clause covers both.
        raw = base64.b64decode("".join(payload.split()), validate=True)
    except ValueError as exc:
        raise ValueError(f"invalid base64 data: URI: {exc}") from exc
    if len(raw) > MAX_DATA_URI_BYTES:
        raise ValueError(f"data: URI of {len(raw)} bytes exceeds {MAX_DATA_URI_BYTES} bytes")
    return mime, raw


def _embedded_images_only() -> Any:
    """WeasyPrint's URL fetcher, reduced to :func:`data_image`.

    It must be a subclass: WeasyPrint reads more than the result from it.
    Its own ways to open a URL are never reached, and are closed anyway.
    """
    from weasyprint.urls import URLFetcher, URLFetcherResponse

    class EmbeddedImagesOnly(URLFetcher):  # type: ignore[misc]  # no stubs
        def fetch(self, url: str, headers: Any = None) -> Any:
            _ = headers
            mime, raw = data_image(url)
            return URLFetcherResponse(url, raw, {"Content-Type": mime})

    return EmbeddedImagesOnly(allowed_protocols=("data",), allow_redirects=False)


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
        return self.render_joined([html], options)

    def render_joined(self, pages: Sequence[str], options: PageOptions) -> bytes:
        """The texts of all ``pages`` on one page."""
        _ = options
        lines: list[str] = []
        for paragraph in (_strip_to_text(sanitize_pdf_html(html)) for html in pages):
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
            (
                b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842]"
                b" /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>"
            ),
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
        # Imported (not merely found) so a Pango-less host fails here:
        # WeasyPrint dlopens Pango at import, so the import itself raises
        # ``OSError`` without the system library and callers degrade with
        # the actionable message below instead of queueing unrenderable jobs.
        try:
            import weasyprint  # noqa: F401
        except Exception as exc:
            raise PdfUnavailableError(
                "WeasyPrint is unavailable (it needs the Pango system library):"
                f" {exc}. Set PRINTING_PDF_BACKEND=test-double for development,"
                " or install Pango and the weasyprint package."
            ) from exc
        # Its warnings quote the CSS and the URLs of the document.
        logging.getLogger("weasyprint").setLevel(logging.CRITICAL)

    def render_pdf(self, html: str, options: PageOptions) -> bytes:
        """Typeset ``html`` to PDF bytes."""
        return self.render_joined([html], options)

    def render_joined(self, pages: Sequence[str], options: PageOptions) -> bytes:
        """Typeset each document on its own, so each counts its own pages."""
        _ = options
        try:
            from weasyprint import HTML
            from weasyprint.text.fonts import FontConfiguration
        except Exception as exc:
            raise PdfUnavailableError(
                "WeasyPrint is unavailable (it needs the Pango system library):"
                f" {exc}. Set PRINTING_PDF_BACKEND=test-double for development,"
                " or install Pango and the weasyprint package."
            ) from exc
        # base_url=None plus the deny-all fetcher: templates cannot
        # make the worker fetch URLs or read files. attachments= is
        # never passed, so there is no second resolution path.
        fetcher = _embedded_images_only()
        # A batch has up to 500 documents: fonts of its own and the parsed HTML would
        # take four times the memory of the pages.
        fonts = FontConfiguration()
        laid_out = []
        for html in pages:
            source = HTML(string=sanitize_pdf_html(html), base_url=None, url_fetcher=fetcher)
            document = source.render(font_config=fonts)
            laid_out += document.pages
        joined = document.copy(laid_out)
        return bytes(joined.write_pdf())


def pdf_backend_name() -> str:
    """The configured backend, which may be one that does not exist."""
    return (os.environ.get("PRINTING_PDF_BACKEND") or "weasyprint").strip().lower()


def get_pdf_renderer(backend: str | None = None) -> PdfRenderer:
    """Pick the PDF backend (``PRINTING_PDF_BACKEND`` or ``backend``).

    ``weasyprint`` (default) raises :class:`PdfUnavailableError` with an
    actionable message when Pango is missing; ``test-double`` always
    works and is deterministic, for tests and Pango-less machines.
    """
    name = backend.strip().lower() if backend else pdf_backend_name()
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
