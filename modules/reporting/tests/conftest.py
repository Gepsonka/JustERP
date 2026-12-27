"""Pytest fixtures for the reporting module tests (issue #53).

The reporting suites reuse the platform ``t99.Widget`` scratch fixture
(``apps/api/tests/scratch.py``): platform suites must not require any
business module, and neither must this module's tests. Two tenants
(``a`` with a Tenant Admin, a Sales User and a Visitor; ``b`` with a
Tenant Admin), the ``t99.Widget`` scratch entity, and the reporting
module enabled per tenant. Record-rule tests add their own
``meta.record_rule`` rows with module ``t99`` and remove them in
teardown, so parallel suites never see each other's rules.
"""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from erp_core.testing import delete_identity_user

_API_TESTS = Path(__file__).resolve().parents[3] / "apps" / "api" / "tests"
if str(_API_TESTS) not in sys.path:
    sys.path.insert(0, str(_API_TESTS))

import asyncpg  # noqa: E402
import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402
from erp_core.db import close_pool  # noqa: E402
from erp_core.metadata.compiler import invalidate_all_cached  # noqa: E402
from erp_core.storage import ensure_bucket, get_s3_client, s3_settings_from_env  # noqa: E402
from reporting_helpers import ADMIN_DSN  # noqa: E402
from scratch import delete_widget_rows, drop_widget, ensure_widget  # noqa: E402

pytestmark = pytest.mark.db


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
async def seed() -> AsyncIterator[dict[str, Any]]:
    from reporting_helpers import _add_user, _make_member

    admin = await asyncpg.connect(ADMIN_DSN)
    await ensure_widget(admin)
    tenant_a = await _make_member(admin, "a", ["Tenant Admin"])
    tenant_b = await _make_member(admin, "b", ["Tenant Admin"])
    seller = await _add_user(admin, tenant_a["tenant_id"], "seller", "Sales User")
    visitor = await _add_user(admin, tenant_a["tenant_id"], "visitor", "Visitor")
    # Read-only role on the widget: lists and reads allowed, writes denied.
    await admin.execute(
        "INSERT INTO meta.permission"
        " (entity_key, role, permlevel, module,"
        "  can_read, can_write, can_create, can_delete, can_submit, can_cancel)"
        " VALUES ('t99.Widget', 'Visitor', 0, 't99', TRUE, FALSE, FALSE, FALSE, FALSE, FALSE)"
    )
    for tenant in (tenant_a, tenant_b):
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, 'reporting', 'enabled')",
            tenant["tenant_id"],
        )
    try:
        yield {"tenant_a": tenant_a, "tenant_b": tenant_b, "seller": seller, "visitor": visitor}
    finally:
        try:
            await admin.execute(
                "DELETE FROM meta.permission WHERE entity_key = 't99.Widget' AND role = 'Visitor'"
            )
            await admin.execute("DELETE FROM meta.record_rule WHERE module = 't99'")
            for member in (seller, visitor):
                await admin.execute(
                    "DELETE FROM core.user_role WHERE user_id = $1", member["user_id"]
                )
                await admin.execute(
                    "DELETE FROM core.role WHERE tenant_id = $1"
                    " AND name IN ('Sales User', 'Visitor')",
                    member["tenant_id"],
                )
                await admin.execute('DELETE FROM core."user" WHERE id = $1', member["user_id"])
                await delete_identity_user(admin, member["user_id"])
            for tenant in (tenant_a, tenant_b):
                await admin.execute(
                    "DELETE FROM meta.tenant_module WHERE tenant_id = $1 AND module = 'reporting'",
                    tenant["tenant_id"],
                )
                for table in (
                    "reporting.run_content",
                    "reporting.report_run",
                    "reporting.dashboard",
                    "reporting.report",
                    "t99.widget",
                    "core.naming_counter",
                    "events.outbox",
                    "core.user_role",
                    "core.role",
                    "audit.change_log",
                ):
                    await admin.execute(
                        f"DELETE FROM {table} WHERE tenant_id = $1", tenant["tenant_id"]
                    )
                await admin.execute('DELETE FROM core."user" WHERE id = $1', tenant["user_id"])
                await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant["tenant_id"])
                await delete_identity_user(admin, tenant["user_id"])
            await delete_widget_rows(admin, tenant_a["tenant_id"])
            await delete_widget_rows(admin, tenant_b["tenant_id"])
        finally:
            await drop_widget(admin)
            invalidate_all_cached()
            await admin.close()


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()
