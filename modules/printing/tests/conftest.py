"""Printing test isolation: the PDF backend is always the test double.

Rendering tests must not depend on the host's Pango installation: the
``printing.render`` feature probe checks the configured backend, so every
database test in this directory runs with ``PRINTING_PDF_BACKEND=test-double``
unless the test itself overrides it. (The one degrade-path test sets the
backend back to ``weasyprint`` explicitly.)
"""

from __future__ import annotations

import pytest
from erp_core.storage import ensure_bucket, get_s3_client, s3_settings_from_env


@pytest.fixture(autouse=True)
def _pdf_backend_test_double(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PRINTING_PDF_BACKEND", "test-double")


@pytest.fixture(scope="session")
def _storage_bucket() -> None:
    """The configured bucket, created when missing as the API does at startup."""
    settings = s3_settings_from_env()
    if settings.endpoint_url and settings.bucket:
        ensure_bucket(get_s3_client(settings), settings.bucket)


@pytest.fixture(autouse=True)
def _db_tests_have_a_bucket(request: pytest.FixtureRequest) -> None:
    if request.node.get_closest_marker("db"):
        request.getfixturevalue("_storage_bucket")
