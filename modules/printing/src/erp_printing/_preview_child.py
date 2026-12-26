"""The child that cleans the HTML of a preview (:func:`erp_printing.rendering.clean_preview`)."""

from __future__ import annotations

from erp_core.child_side import Work, bare_package, serve


def _load() -> Work:
    bare_package("erp_printing", __file__)
    from erp_printing.sanitize import sanitize_preview_html

    return lambda request: sanitize_preview_html(request.decode()).encode()


if __name__ == "__main__":
    serve(_load)
