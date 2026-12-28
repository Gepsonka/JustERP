"""Daily audit-log partition maintenance (issues #28 and #357, ARCHITECTURE.md §19).

A global ``@scheduled`` job: the scheduler fans it out once per active
tenant, but the work itself is tenant-independent and idempotent, so every
fan-out run converges on the same partitions. :func:`ensure_partitions`
guarantees the current month plus three ahead exist (and the DEFAULT
partition); expired whole-month partitions are detached and dropped by
:func:`drop_expired_partitions` only when ``AUDIT_RETENTION_MONTHS`` is set
to a positive number (``0`` keeps everything forever).

Partition maintenance is plain DDL from Python (there are no SQL
maintenance functions): creating, detaching and dropping partitions are
schema changes, never row deletes, so the append-only rule of
``audit.change_log`` (a kernel before-write hook) is untouched. Partition
upkeep is the worker component's own work, not the job's engine
transaction (``erp_core.data.components``, issue #362): the job opens its
own short-lived connection from the same ``RunnerSettings`` the runner uses
for its queue pools, acts as the worker on it, and never touches
``ctx.connection``. Month boundaries come from the database clock and time
zone, as they did in SQL.
"""

from __future__ import annotations

import logging
import os
import re
from typing import Any

import asyncpg
from erp_core.data import Component, acting_as
from erp_core.db import CheckedConnection
from erp_core.jobs import scheduled
from erp_core.time_zones import earliest_today

from erp_worker.runner import HandlerContext, RunnerSettings

logger = logging.getLogger(__name__)

RETENTION_ENV_VAR = "AUDIT_RETENTION_MONTHS"
SCHEDULE_CRON = "0 3 * * *"
SCHEDULE_NAME = "audit.maintenance"
PARTITIONS_AHEAD = 3


def retention_months() -> int:
    """Retention window from the environment; ``0`` keeps forever."""
    try:
        return max(0, int(os.environ.get(RETENTION_ENV_VAR, "0").strip()))
    except ValueError:
        return 0


#: The partitioned audit log and the names of its partitions.
_PARENT = "audit.change_log"
_MONTHLY = re.compile(r"^change_log_[0-9]{4}_[0-9]{2}$")
_DEFAULT = "change_log_default"


async def _worker_connection() -> asyncpg.Connection:
    """One short-lived worker-role connection for the partition DDL."""
    settings = RunnerSettings()
    return await asyncpg.connect(
        settings.database_url.get_secret_value(), connection_class=CheckedConnection
    )


def _literal(value: str) -> str:
    """A SQL string literal (partition bounds cannot be bound parameters)."""
    return "'" + value.replace("'", "''") + "'"


async def ensure_partitions(connection: Any, months_ahead: int = PARTITIONS_AHEAD) -> list[str]:
    """Create the monthly partitions from this month to ``months_ahead`` on, and DEFAULT.

    Idempotent; returns the partitions it created (in month order, then
    ``change_log_default``).
    """
    if months_ahead < 0:
        raise ValueError(f"months_ahead must be >= 0, got {months_ahead}")
    months = await connection.fetch(
        "SELECT 'change_log_' || to_char(m, 'YYYY_MM') AS name,"
        " m::text AS lower, (m + interval '1 month')::text AS upper"
        " FROM generate_series(date_trunc('month', now()),"
        " date_trunc('month', now()) + make_interval(months => $1),"
        " interval '1 month') AS m ORDER BY m",
        months_ahead,
    )
    wanted = [str(row["name"]) for row in months] + [_DEFAULT]
    created: list[str] = []
    async with connection.transaction():
        # Concurrent runs (the scheduler fans out per tenant) serialize here,
        # then each sees what the previous one created.
        await _lock_parent(connection)
        existing = {
            str(row["relname"])
            for row in await connection.fetch(
                "SELECT relname FROM pg_catalog.pg_class"
                " WHERE relnamespace = 'audit'::regnamespace AND relname = ANY($1::text[])",
                wanted,
            )
        }
        for row in months:
            name = str(row["name"])
            if name in existing or not _MONTHLY.match(name):
                continue
            lower, upper = _literal(str(row["lower"])), _literal(str(row["upper"]))
            await connection.execute(
                f"CREATE TABLE IF NOT EXISTS audit.{name} PARTITION OF {_PARENT}"
                f" FOR VALUES FROM ({lower}) TO ({upper})"
            )
            created.append(name)
        if _DEFAULT not in existing:
            await connection.execute(
                f"CREATE TABLE IF NOT EXISTS audit.{_DEFAULT} PARTITION OF {_PARENT} DEFAULT"
            )
            created.append(_DEFAULT)
    return created


async def drop_expired_partitions(connection: Any, retention_months: int | None = 0) -> list[str]:
    """Detach and drop the whole monthly partitions older than the retention window.

    Keeps the newest ``retention_months`` calendar months including the
    current one, which begins once the month before it is over everywhere;
    ``0``, a negative number or ``None`` keeps everything. The DEFAULT
    partition, partitions whose bound cannot be read and current or future
    partitions are never dropped. Returns the dropped partitions.
    """
    if retention_months is None or retention_months <= 0:
        return []
    async with connection.transaction():
        # Serialize with concurrent runs, then read the partitions that are
        # still attached: one another run detached is gone from the list.
        await _lock_parent(connection)
        return await _drop_expired(connection, retention_months)


async def _lock_parent(connection: Any) -> None:
    """Self-conflicting lock on the log: maintenance runs queue, inserts do not."""
    await connection.execute(f"LOCK TABLE {_PARENT} IN SHARE UPDATE EXCLUSIVE MODE")


async def _drop_expired(connection: Any, retention_months: int) -> list[str]:
    rows = await connection.fetch(
        "SELECT c.relname,"
        " substring(pg_get_expr(c.relpartbound, c.oid) from 'TO \\(''([^'']+)''\\)')::timestamptz"
        "   AS upper_bound,"
        " ($2::date - make_interval(months => $1 - 1)) AT TIME ZONE 'UTC' AS cutoff,"
        " now() AS now"
        " FROM pg_catalog.pg_inherits i JOIN pg_catalog.pg_class c ON c.oid = i.inhrelid"
        " WHERE i.inhparent = 'audit.change_log'::regclass"
        " ORDER BY c.relname",
        retention_months,
        earliest_today().replace(day=1),
    )
    dropped: list[str] = []
    for row in rows:
        name = str(row["relname"])
        upper = row["upper_bound"]
        if not _MONTHLY.match(name) or upper is None:
            continue  # the default partition, or an unreadable bound
        if upper > row["cutoff"] or upper > row["now"]:
            continue  # retained, or current/future
        await connection.execute(f"ALTER TABLE {_PARENT} DETACH PARTITION audit.{name}")
        await connection.execute(f"DROP TABLE audit.{name}")
        dropped.append(name)
    return dropped


@scheduled(
    SCHEDULE_CRON,
    name=SCHEDULE_NAME,
    queue="default",
    timeout=600.0,
    retries=1,
    while_suspended=True,
)
async def audit_maintenance(ctx: HandlerContext) -> dict[str, Any]:
    """Ensure near-term partitions, then drop expired ones when configured."""
    # The job runs in an engine transaction; partition upkeep is the worker's own.
    with acting_as(Component.WORKER):
        connection = await _worker_connection()
        try:
            created = await ensure_partitions(connection, PARTITIONS_AHEAD)
            retention = retention_months()
            dropped = await drop_expired_partitions(connection, retention) if retention > 0 else []
        finally:
            await connection.close()
    logger.info(
        "audit maintenance ensured %d partition(s), dropped %d (retention=%d) for tenant %s",
        len(created),
        len(dropped),
        retention,
        ctx.tenant_id,
    )
    return {"created": created, "dropped": dropped, "retention": retention}
