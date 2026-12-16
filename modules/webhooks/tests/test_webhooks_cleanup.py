"""Subscription cleanup as a write hook (issue #359).

Deleting or disabling a subscription parks its pending and failed
deliveries as dead; delivered and already dead rows keep their state.
The rule used to be a database trigger; it is a webhooks-owned
after-write hook now, so the test writes subscriptions through the write
layer (as the resource API and config-as-code apply do) in a rolled-back
transaction, and fails when the hook is unregistered. A tenant without
the module enabled runs no hook.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_core.sdk import NOW, Increment, delete, update
from erp_webhooks.cleanup import register_write_hooks
from erp_webhooks.tables import WEBHOOK_SUBSCRIPTION

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")

pytestmark = pytest.mark.db

register_write_hooks()

STATUSES = ("pending", "failed", "succeeded", "dead")


class _Rollback(Exception):
    """Leaves the test transaction without committing."""


@pytest_asyncio.fixture
async def conn() -> AsyncIterator[asyncpg.Connection]:
    connection = await asyncpg.connect(ADMIN_DSN)
    try:
        yield connection
    finally:
        await connection.close()


async def _tenant(conn: asyncpg.Connection, *, enabled: bool) -> UUID:
    tenant_id = uuid.uuid4()
    await conn.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"WH359 {tenant_id.hex[:8]}",
        f"wh359-{tenant_id.hex[:12]}",
    )
    if enabled:
        await conn.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state) VALUES ($1, 'webhooks', 'enabled')",
            tenant_id,
        )
    return tenant_id


async def _subscription(conn: asyncpg.Connection, tenant_id: UUID) -> UUID:
    """A subscription with one delivery in every state (plain SQL seed)."""
    subscription_id = uuid.uuid4()
    await conn.execute(
        "INSERT INTO webhooks.webhook_subscription"
        " (id, tenant_id, name, title, target_url, event_types, active)"
        " VALUES ($1, $2, $3, 'Hook', 'https://example.invalid/hook', '{}', true)",
        subscription_id,
        tenant_id,
        f"WH-{subscription_id.hex[:8]}",
    )
    for status in STATUSES:
        await conn.execute(
            "INSERT INTO webhooks.delivery_log"
            " (tenant_id, subscription_id, event_id, delivery_id, event_type, status,"
            "  next_attempt_at)"
            " VALUES ($1, $2, $3, $4, 'crm.Lead.created', $5, now())",
            tenant_id,
            subscription_id,
            uuid.uuid4(),
            uuid.uuid4(),
            status,
        )
    return subscription_id


async def _deliveries(conn: asyncpg.Connection, subscription_id: UUID) -> dict[str, Any]:
    rows = await conn.fetch(
        "SELECT status, last_error, next_attempt_at FROM webhooks.delivery_log"
        " WHERE subscription_id = $1 ORDER BY status, last_error",
        subscription_id,
    )
    return {
        "statuses": sorted(row["status"] for row in rows),
        "errors": sorted(str(row["last_error"]) for row in rows),
        "scheduled": sum(1 for row in rows if row["next_attempt_at"] is not None),
    }


async def test_deleting_or_disabling_parks_open_deliveries(conn: asyncpg.Connection) -> None:
    try:
        async with conn.transaction():
            tenant_id = await _tenant(conn, enabled=True)
            deleted, disabled, renamed = (
                await _subscription(conn, tenant_id),
                await _subscription(conn, tenant_id),
                await _subscription(conn, tenant_id),
            )
            await delete(conn, WEBHOOK_SUBSCRIPTION, deleted, tenant_id=tenant_id)
            await update(
                conn,
                WEBHOOK_SUBSCRIPTION,
                disabled,
                {"active": False, "modified_at": NOW, "version": Increment(1)},
                tenant_id=tenant_id,
            )
            await update(
                conn, WEBHOOK_SUBSCRIPTION, renamed, {"title": "Renamed"}, tenant_id=tenant_id
            )

            assert await _deliveries(conn, deleted) == {
                "statuses": ["dead", "dead", "dead", "succeeded"],
                "errors": ["None", "None", "subscription deleted", "subscription deleted"],
                "scheduled": 2,
            }
            assert await _deliveries(conn, disabled) == {
                "statuses": ["dead", "dead", "dead", "succeeded"],
                "errors": ["None", "None", "subscription disabled", "subscription disabled"],
                "scheduled": 2,
            }
            # Neither deleted nor disabled: every delivery keeps its state.
            assert (await _deliveries(conn, renamed))["statuses"] == sorted(STATUSES)
            raise _Rollback
    except _Rollback:
        pass


async def test_tenant_without_the_module_runs_no_cleanup(conn: asyncpg.Connection) -> None:
    try:
        async with conn.transaction():
            tenant_id = await _tenant(conn, enabled=False)
            subscription = await _subscription(conn, tenant_id)
            await update(
                conn, WEBHOOK_SUBSCRIPTION, subscription, {"active": False}, tenant_id=tenant_id
            )
            assert (await _deliveries(conn, subscription))["statuses"] == sorted(STATUSES)
            raise _Rollback
    except _Rollback:
        pass
