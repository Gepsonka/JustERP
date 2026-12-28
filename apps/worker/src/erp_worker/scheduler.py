"""``@scheduled`` loop (issue #30, ``ARCHITECTURE.md`` §13.3).

JustERP needs no database extension but pgcrypto (no pg_cron), so the
worker itself ticks schedules: one iteration per ``interval_seconds`` takes a
session-level advisory lock (``SCHEDULER_LOCK_KEY``) so two workers never
fan out the same tick, then enqueues one job message per active tenant
for every schedule whose cron fired since its last tick.

Each tick gets a deterministic ``event_id``
(:func:`scheduled_tick_id <erp_worker.runner.scheduled_tick_id>`), so a
second leader that takes over mid-tick claims-skips instead of
double-running. ``events.schedule_state`` records the last enqueued fire
time per ``(schedule, tenant)`` in the same transaction as the sends.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Final
from uuid import UUID

import asyncpg
from erp_core.data import upsert
from erp_core.db import DEFAULT_DATABASE_URL, cut_after
from erp_core.jobs import ScheduleRegistry, cron_next_after
from erp_core.kernel.schema.writes import kernel_table
from erp_core.kernel.tenant_status import TENANT_SUSPENDED
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from erp_worker.database import CONNECT_SECONDS, Database, is_away, open_pool
from erp_worker.runner import SCHEDULER_LOCK_KEY, enqueue_job, scheduled_tick_id, utcnow

SCHEDULE_STATE = kernel_table("events.schedule_state")

logger = logging.getLogger(__name__)

#: So long one tick may take, for all tenants together.
TICK_SECONDS: Final = 600.0


class SchedulerSettings(BaseSettings):
    """Scheduler settings. Environment names match ``.env.example``."""

    model_config = SettingsConfigDict(populate_by_name=True, env_prefix="WORKER_")

    database_url: SecretStr = Field(
        default=SecretStr(DEFAULT_DATABASE_URL), validation_alias="DATABASE_URL"
    )
    schedule_interval_seconds: float = Field(default=30.0, ge=5.0, le=3600.0)
    pool_max_size: int = Field(default=5, ge=1, le=50)


@dataclass(frozen=True, slots=True)
class TickResult:
    """What one scheduler tick enqueued."""

    enqueued: int
    schedules: tuple[str, ...]


async def run_tick(
    connection: asyncpg.Connection,
    schedules: ScheduleRegistry,
    *,
    now: datetime | None = None,
    interval_seconds: float = 30.0,
    tenant_ids: list[UUID] | None = None,
) -> TickResult:
    """Enqueue every due schedule once per tenant (advisory-locked).

    A suspended tenant gets only the schedules that run ``while_suspended``.

    Takes ``pg_try_advisory_lock``; a lost race returns an empty tick. New
    schedules (no state) look back one interval so only a boundary crossed
    since the last tick fires — never a backfill storm. ``tenant_ids``
    scopes the fan-out (mirrors :func:`dispatch_batch
    <erp_worker.dispatcher.dispatch_batch>`); ``None`` means all of them.
    """
    resolved_now = now if now is not None else utcnow()
    locked = await connection.fetchval("SELECT pg_try_advisory_lock($1)", SCHEDULER_LOCK_KEY)
    if not locked:
        return TickResult(enqueued=0, schedules=())
    try:
        ordered = schedules.ordered()
        if not ordered:
            return TickResult(enqueued=0, schedules=())
        if tenant_ids is not None:
            tenants = await connection.fetch(
                "SELECT id, status FROM core.tenant WHERE id = ANY($1::uuid[]) ORDER BY id",
                tenant_ids,
            )
        else:
            tenants = await connection.fetch("SELECT id, status FROM core.tenant ORDER BY id")
        if not tenants:
            return TickResult(enqueued=0, schedules=())
        fired: list[str] = []
        enqueued = 0
        async with connection.transaction():
            for spec, _fn in ordered:
                states = await connection.fetch(
                    "SELECT tenant_id, last_enqueued_at FROM events.schedule_state"
                    " WHERE schedule = $1",
                    str(spec),
                )
                last_by_tenant = {row["tenant_id"]: row["last_enqueued_at"] for row in states}
                known = [value for value in last_by_tenant.values() if value is not None]
                baseline = max(known) if known else resolved_now.replace(second=0, microsecond=0)
                if known:
                    fire_time = cron_next_after(spec.resolved_parts, baseline)
                else:
                    # Brand-new schedule: fire only if a boundary passed
                    # within the last interval (no catch-up for older ticks).
                    lookback = resolved_now.timestamp() - interval_seconds
                    fire_time = cron_next_after(
                        spec.resolved_parts,
                        datetime.fromtimestamp(lookback, tz=resolved_now.tzinfo),
                    )
                    if fire_time > resolved_now:
                        continue
                    fire_time = fire_time.replace(second=0, microsecond=0)
                if fire_time > resolved_now:
                    continue
                for tenant_row in tenants:
                    tenant_id: UUID = tenant_row["id"]
                    last = last_by_tenant.get(tenant_id)
                    if last is not None and last >= fire_time:
                        continue
                    # A tick a suspended tenant misses counts as done, or all of
                    # them would run when it is reopened.
                    runs = spec.while_suspended or tenant_row["status"] != TENANT_SUSPENDED
                    if runs:
                        await enqueue_job(
                            connection,
                            queue=spec.queue,
                            handler=str(spec),
                            tenant_id=tenant_id,
                            payload={
                                "scheduled_at": fire_time.isoformat(),
                                "tick": fire_time.isoformat(),
                            },
                            event_id=scheduled_tick_id(str(spec), tenant_id, fire_time),
                            while_suspended=spec.while_suspended,
                        )
                    await upsert(
                        connection,
                        SCHEDULE_STATE,
                        {"schedule": str(spec), "last_enqueued_at": fire_time},
                        conflict=["schedule"],
                        update=["last_enqueued_at"],
                        tenant_id=tenant_id,
                    )
                    enqueued += runs
                fired.append(str(spec))
        if fired:
            logger.info("scheduler enqueued %d job(s): %s", enqueued, ", ".join(fired))
        return TickResult(enqueued=enqueued, schedules=tuple(fired))
    finally:
        await connection.execute("SELECT pg_advisory_unlock($1)", SCHEDULER_LOCK_KEY)


async def run_forever_scheduler(
    settings: SchedulerSettings | None = None,
    *,
    schedules: ScheduleRegistry | None = None,
    stop_event: asyncio.Event,
    database: Database | None = None,
) -> None:
    """Tick schedules until ``stop_event`` is set; while the ``database`` is away, wait."""
    from erp_core.jobs import get_schedules

    resolved = settings or SchedulerSettings()
    resolved_schedules = schedules if schedules is not None else get_schedules()
    link = (database or Database()).link("scheduler", stop_event)
    dsn = resolved.database_url.get_secret_value()
    async with open_pool(dsn, max_size=resolved.pool_max_size) as pool:
        logger.info(
            "scheduler started",
            extra={"interval": resolved.schedule_interval_seconds},
        )
        while not stop_event.is_set():
            async with link.trying(), pool.acquire(timeout=CONNECT_SECONDS) as connection:
                try:
                    with cut_after(connection, TICK_SECONDS):
                        await run_tick(
                            connection,
                            resolved_schedules,
                            interval_seconds=resolved.schedule_interval_seconds,
                        )
                except Exception as exc:
                    if is_away(exc):
                        raise
                    logger.exception("scheduler tick failed")
            if link.is_lost:
                continue  # it has waited
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(
                    stop_event.wait(), timeout=resolved.schedule_interval_seconds
                )
    logger.info("scheduler stopped")
