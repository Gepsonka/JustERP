"""Printing test isolation: the PDF backend is always the test double.

Rendering tests must not depend on the host's Pango installation: the
``printing.render`` feature probe checks the configured backend, so every
database test in this directory runs with ``PRINTING_PDF_BACKEND=test-double``
unless the test itself overrides it. (The one degrade-path test sets the
backend back to ``weasyprint`` explicitly.)
"""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _pdf_backend_test_double(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PRINTING_PDF_BACKEND", "test-double")
