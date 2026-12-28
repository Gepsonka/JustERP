"""Orphan attachment cleanup (issue #34, ``ARCHITECTURE.md`` §20).

A daily ``@scheduled`` job, fanned out once per active tenant: purge
``pending`` uploads older than the TTL, ``attached`` rows whose parent
document is gone, and soft-deleted rows past the retention window.
Idempotent (re-running converges), bounded per run (``ATTACHMENTS_CLEANUP_BATCH``),
and tenant-safe — it runs on the handler's engine transaction, so the
engine confines every query to ``ctx.tenant_id``.

Storage objects are deleted before their rows; a storage failure skips
the row for the next run instead of leaking an orphan object.
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

import asyncpg
from erp_core import attachments
from erp_core.custom_entities.applied import applied_entity
from erp_core.custom_entities.names import is_custom
from erp_core.jobs import scheduled
from erp_core.storage import get_s3_client, s3_settings_from_env

from erp_worker.runner import HandlerContext

logger = logging.getLogger(__name__)

SCHEDULE_CRON = "0 5 * * *"
SCHEDULE_NAME = "core.attachment_cleanup"


async def _resolve_parent_table(
    connection: asyncpg.Connection, tenant_id: UUID, entity_key: str
) -> tuple[str, str] | None:
    """Map an entity key to ``(schema, table)`` for orphan detection.

    Reads the same ``meta.entity`` row the metadata compiler uses; unknown
    or inactive entities resolve to ``None`` so their rows are skipped
    (left for the next run), never purged blind.
    """
    if is_custom(entity_key):
        made = await applied_entity(connection, tenant_id=tenant_id, key=entity_key)
        if made is None:
            return None
        # Ids are unique, so the table that many entities share answers for this one.
        return _parts(entity_key, made.table)
    row = await connection.fetchrow(
        "SELECT table_name FROM meta.entity WHERE key = $1 AND is_active",
        entity_key,
    )
    if row is None:
        return None
    return _parts(entity_key, str(row["table_name"]))


def _parts(entity_key: str, name: str) -> tuple[str, str] | None:
    schema, dot, table = name.partition(".")
    if not dot or not schema or not table:
        logger.warning("attachment cleanup: entity %r has a bad table %r", entity_key, name)
        return None
    return schema, table


@scheduled(
    SCHEDULE_CRON,
    name=SCHEDULE_NAME,
    queue="default",
    timeout=600.0,
    retries=1,
    while_suspended=True,
)
async def attachment_cleanup(ctx: HandlerContext) -> dict[str, Any]:
    """Purge expired attachment rows and their storage objects (§20)."""
    s3_settings = s3_settings_from_env()
    if not s3_settings.endpoint_url or not s3_settings.bucket:
        logger.info("attachment cleanup skipped for tenant %s: S3 is not configured", ctx.tenant_id)
        return {"skipped": "s3_not_configured"}
    s3 = get_s3_client(s3_settings)

    async def resolve(entity_key: str) -> tuple[str, str] | None:
        return await _resolve_parent_table(ctx.connection, ctx.tenant_id, entity_key)

    stats = await attachments.purge_attachments(
        ctx.connection,
        tenant_id=ctx.tenant_id,
        s3=s3,
        s3_settings=s3_settings,
        resolve_parent_table=resolve,
    )
    logger.info(
        "attachment cleanup for tenant %s: %d pending, %d orphans, %d deleted, %d skipped",
        ctx.tenant_id,
        stats["pending"],
        stats["orphans"],
        stats["deleted"],
        stats["skipped"],
    )
    return stats
