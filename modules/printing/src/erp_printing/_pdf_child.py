"""The child that turns HTML pages into PDFs (:func:`erp_printing.rendering.render_pdfs`).

The request is JSON: ``pages``, ``options`` and whether they are ``joined`` in one
PDF. The answer is a line of JSON,
followed by the PDFs one after the other: ``{"sizes": [...]}``, or
``{"unavailable": why}`` without a backend, or ``{"layout": type}`` with the
type of the exception when the backend cannot lay out a page.
"""

from __future__ import annotations

import json
import sys
from typing import Any

from erp_core.child_side import Work, bare_package, serve


def _load() -> Work:
    bare_package("erp_printing", __file__)
    from erp_printing.pdf import PdfUnavailableError, get_pdf_renderer

    try:
        renderer = get_pdf_renderer(sys.argv[2])
    except PdfUnavailableError as exc:
        why = _head(unavailable=str(exc))
        return lambda _request: why
    return pdf_work(renderer)


def pdf_work(renderer: Any) -> Work:
    """The work of this child, with ``renderer`` as the backend."""
    from erp_printing.pdf import PageOptions

    def typeset(request: bytes) -> bytes:
        asked = json.loads(request)
        options = PageOptions(**asked["options"])
        try:
            if asked["joined"]:
                pdfs = [renderer.render_joined(asked["pages"], options)]
            else:
                pdfs = [renderer.render_pdf(html, options) for html in asked["pages"]]
        except MemoryError:
            raise
        except Exception as exc:  # noqa: BLE001 -- whatever it is, this page is at fault
            return _head(layout=type(exc).__name__)
        return _head(sizes=[len(pdf) for pdf in pdfs]) + b"".join(pdfs)

    return typeset


def _head(**values: Any) -> bytes:
    return json.dumps(values).encode() + b"\n"


if __name__ == "__main__":
    serve(_load)
