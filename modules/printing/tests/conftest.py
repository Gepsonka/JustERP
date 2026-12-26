"""Printing test isolation: the PDF backend is always the test double.

Rendering tests must not depend on the host's Pango installation: the
``printing.render`` feature probe checks the configured backend, so every
database test in this directory runs with ``PRINTING_PDF_BACKEND=test-double``
unless the test itself overrides it. (The one degrade-path test sets the
backend back to ``weasyprint`` explicitly.)
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import asyncpg
import pytest
import pytest_asyncio
from erp_core.db import close_pool
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.modules.features import invalidate_feature_cache
from erp_core.storage import ensure_bucket, get_s3_client, s3_settings_from_env
from erp_core.testing import clear_module_enabled_cache
from printing_helpers import ADMIN_DSN, Shop, close_shop, open_shop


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


@pytest_asyncio.fixture
async def shop() -> AsyncIterator[Shop]:
    """A tenant with printing, its administrator and two sales users."""
    db = await asyncpg.connect(ADMIN_DSN)
    opened = await open_shop(db)
    invalidate_all_cached()
    clear_module_enabled_cache()
    try:
        yield opened
    finally:
        await close_pool()
        await close_shop(opened)
        await db.close()
        clear_module_enabled_cache()
        invalidate_all_cached()
        invalidate_feature_cache()
