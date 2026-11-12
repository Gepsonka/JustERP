"""Unit tests for the ``printing.render`` availability probe (no database).

The probe imports the configured backend: WeasyPrint failures surface the
backend's precise Pango message, a missing S3 configuration reports that,
and the test double needs nothing. These run without the stack (the API
tests cover the 503 mapping).
"""

from __future__ import annotations

import sys

import pytest

from erp_printing import _rendering_prerequisite as probe


def test_probe_needs_s3(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PRINTING_PDF_BACKEND", "test-double")
    monkeypatch.delenv("S3_ENDPOINT_URL", raising=False)
    monkeypatch.delenv("S3_BUCKET", raising=False)
    assert probe("tenant") == "file storage (S3) is not configured"


def test_probe_ok_with_backend_and_storage(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PRINTING_PDF_BACKEND", "test-double")
    monkeypatch.setenv("S3_ENDPOINT_URL", "http://s3.example/bucket")
    monkeypatch.setenv("S3_BUCKET", "bucket")
    assert probe("tenant") is True


def test_probe_reports_pango_without_importing_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """A Pango-less host gets the backend's actionable message, not a generic one."""
    monkeypatch.setenv("PRINTING_PDF_BACKEND", "weasyprint")
    monkeypatch.setitem(sys.modules, "weasyprint", None)
    try:
        reason = probe("tenant")
    finally:
        sys.modules.pop("weasyprint", None)
    assert isinstance(reason, str)
    assert "Pango" in reason
