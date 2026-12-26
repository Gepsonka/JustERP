"""PDF renderer tests (issue #51): the interface, the deterministic test
double, and the WeasyPrint adapter (skipped when Pango is unavailable).

Pure tests: no database needed. The test double must emit byte-identical
PDFs for identical input (idempotent reruns) and real readers must accept
the xref table.
"""

from __future__ import annotations

import base64 as _base64
import logging
import os
from pathlib import Path

import pytest
from erp_printing.pdf import (
    MAX_DATA_URI_BYTES,
    PageOptions,
    PdfUnavailableError,
    TestDoublePdfRenderer,
    WeasyPrintPdfRenderer,
    data_image,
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
    assert "297" in css
    assert "210" in css
    portrait = PageOptions(paper_size="Letter", orientation="portrait").page_css
    assert "215.9mm" in portrait
    assert "279.4mm" in portrait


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


# ---------------------------------------------------------------------------
# URL fetching: the worker must never fetch or read for a tenant template.
# ---------------------------------------------------------------------------

_PIXEL = _base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64).decode("ascii")


def test_fetcher_rejects_network_and_file_urls() -> None:
    for url in (
        "file:///etc/passwd",
        "file://localhost/etc/hostname",
        "http://127.0.0.1:1/",
        "http://169.254.169.254/latest/meta-data/",
        "https://internal.example/logo.png",
        "ftp://files.example/x.pdf",
        "//cdn.example/x.png",
        "/absolute/path.png",
        "relative/path.png",
    ):
        with pytest.raises(ValueError, match=r"[Dd]isabled|fetching"):
            data_image(url)


def test_fetcher_accepts_small_data_image() -> None:
    result = data_image(f"data:image/png;base64,{_PIXEL}")
    assert result == ("image/png", _base64.b64decode(_PIXEL))


def test_fetcher_rejects_non_image_non_base64_and_oversized() -> None:
    with pytest.raises(ValueError, match="image"):
        data_image("data:text/plain;base64,aGk=")
    with pytest.raises(ValueError, match="base64"):
        data_image("data:image/png,AAAA")
    with pytest.raises(ValueError, match="malformed"):
        data_image("data:image/png;base64")
    big = _base64.b64encode(b"z" * (MAX_DATA_URI_BYTES + 1)).decode("ascii")
    with pytest.raises(ValueError, match="exceeds"):
        data_image(f"data:image/png;base64,{big}")


def test_fetcher_size_cap_is_module_level(monkeypatch: pytest.MonkeyPatch) -> None:
    import erp_printing.pdf as pdf_module

    monkeypatch.setattr(pdf_module, "MAX_DATA_URI_BYTES", 10)
    with pytest.raises(ValueError, match="exceeds"):
        data_image(f"data:image/png;base64,{_PIXEL}")


@pytest.mark.skipif(
    not pdf_backend_available("weasyprint"),
    reason="WeasyPrint/Pango is unavailable here; the fetcher units above prove the rule",
)
def test_weasyprint_sends_zero_requests_for_hostile_urls() -> None:
    """A template full of fetch vectors typesets with no request leaving.

    A counting HTTP server proves the deny-all fetcher (plus the PDF
    sanitizer) holds end to end: images, stylesheets, @import, @font-face,
    and file links all degrade without a single connection.
    """
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    hits: list[str] = []

    class CountingHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            hits.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.end_headers()
            self.wfile.write(b"\x89PNG\r\n\x1a\n")

        def log_message(self, *args: object) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), CountingHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        html = (
            "<html><head>"
            f'<link rel="stylesheet" href="http://127.0.0.1:{port}/a.css">'
            f"<style>@import url(http://127.0.0.1:{port}/b.css); "
            f"@font-face {{ font-family: X; src: url(http://127.0.0.1:{port}/c.woff2); }} "
            f".a {{ background: url(http://127.0.0.1:{port}/d.png); }}</style>"
            "</head><body>"
            f'<img src="http://127.0.0.1:{port}/e.png">'
            f'<img src="file:///etc/passwd"><a href="file:///etc/hostname">x</a>'
            "<h1>Hello</h1></body></html>"
        )
        pdf = WeasyPrintPdfRenderer().render_pdf(html, PageOptions())
        assert pdf.startswith(b"%PDF")
        assert hits == [], f"worker fetched URLs: {hits}"
    finally:
        server.shutdown()
        thread.join(timeout=5)


# ---------------------------------------------------------------------------
# The real typesetter. CI has Pango, so there these tests must not skip.
# ---------------------------------------------------------------------------

_needs_weasyprint = pytest.mark.skipif(
    not pdf_backend_available("weasyprint") and not os.environ.get("CI"),
    reason="WeasyPrint/Pango is unavailable here",
)
#: A real 1x1 PNG; `_PIXEL` only looks like one.
_PNG = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42m"
    "P8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _svg(body: str) -> str:
    """An embedded SVG image with ``body``, as an ``<img>`` tag."""
    source = (
        '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink"'
        f' width="20" height="20">{body}</svg>'
    )
    return f'<img src="data:image/svg+xml;base64,{_base64.b64encode(source.encode()).decode()}">'


def _images_in(html: str) -> int:
    return WeasyPrintPdfRenderer().render_pdf(html, PageOptions()).count(b"/Subtype /Image")


@_needs_weasyprint
def test_an_embedded_image_is_printed() -> None:
    """The way logos are printed: ``theme.logo`` and pasted ones (WeasyPrint 70)."""
    assert _images_in("<p>no image</p>") == 0
    assert _images_in(f'<img src="data:image/png;base64,{_PNG}">') >= 1


@_needs_weasyprint
def test_a_broken_image_leaves_the_rest_of_the_print() -> None:
    assert _images_in('<img src="data:image/png;base64,AAAA"><p>text</p>') == 0


@_needs_weasyprint
def test_an_embedded_svg_cannot_fetch_anything(tmp_path: Path) -> None:
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    # An SVG does resolve its references, so what follows proves something.
    embedded = f"data:image/png;base64,{_PNG}"
    assert _images_in(_svg(f'<image href="{embedded}" width="9" height="9"/>')) >= 1

    secret = tmp_path / "secret.png"
    secret.write_bytes(_base64.b64decode(_PNG))
    hits: list[str] = []

    class Redirecting(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            hits.append(self.path)
            self.send_response(302)
            self.send_header("Location", embedded)
            self.end_headers()

        def log_message(self, *args: object) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Redirecting)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    web = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        for url in (f"{web}/a.png", secret.as_uri(), str(secret), "ftp://127.0.0.1/a.png"):
            for body in (
                f'<image href="{url}" width="9" height="9"/>',
                f'<image xlink:href="{url}" width="9" height="9"/>',
                f'<use href="{url}#a"/>',
                f'<style>@import url("{url}"); rect {{ fill: url("{url}") }}</style><rect/>',
            ):
                assert _images_in(_svg(body)) == 0, body
    finally:
        server.shutdown()
        thread.join(timeout=5)
    assert hits == []


@_needs_weasyprint
def test_the_typesetter_logs_nothing_of_the_document(caplog: pytest.LogCaptureFixture) -> None:
    """It would quote CSS and URLs it does not understand."""
    with caplog.at_level(logging.DEBUG):
        html = '<p style="color: Kovacs-Anna">x</p><img src="data:image/png;base64,S292YWNz">'
        assert WeasyPrintPdfRenderer().render_pdf(html, PageOptions()).startswith(b"%PDF")
    assert "Kovacs" not in caplog.text
    assert "S292YWNz" not in caplog.text


@_needs_weasyprint
def test_a_layout_error_does_not_look_like_a_missing_backend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import weasyprint

    def _broken(*_: object, **__: object) -> None:
        raise RuntimeError("cannot lay this out")

    monkeypatch.setattr(weasyprint.HTML, "write_pdf", _broken)
    with pytest.raises(RuntimeError, match="lay this out"):
        WeasyPrintPdfRenderer().render_pdf("<p>x</p>", PageOptions())
