"""SLA escalation for workflow states (issue #44, ``ARCHITECTURE.md`` §16).

An hourly ``@scheduled`` job, fanned out once per active tenant: for every
entity whose effective workflow (module row plus the tenant's ``workflow``
customization) declares ``sla_hours`` on a state, documents sitting in
that state past the deadline emit ``{entity}.workflow.sla_breached``
through the outbox. One row per (tenant, entity, document, state) in
``core.workflow_sla_breach`` makes the emission idempotent: the job
inserts before emitting, so a retry or a second tick never double-emits.

The state-entry time is the document's ``modified_at`` (every transition
bumps it in the same UPDATE that moves the state). Notifications are an
optional module (§16): this job emits events only.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import asyncpg
from erp_core.data import insert_many, upsert_many
from erp_core.error_text import error_text
from erp_core.jobs import scheduled
from erp_core.kernel.schema.writes import kernel_table
from erp_core.outbox import publish_outbox
from erp_core.tables import OUTBOX

from erp_worker.runner import HandlerContext

logger = logging.getLogger(__name__)

SLA_BREACH = kernel_table("core.workflow_sla_breach")

SCHEDULE_CRON = "0 * * * *"
SCHEDULE_NAME = "core.workflow_sla"


def _sla_states(workflow: Any) -> list[dict[str, Any]]:
    """States of one effective workflow that declare a positive SLA."""
    if not isinstance(workflow, dict):
        return []
    states = workflow.get("states")
    if not isinstance(states, list):
        return []
    result: list[dict[str, Any]] = []
    for state in states:
        if not isinstance(state, dict):
            continue
        sla = state.get("sla_hours", state.get("sla"))
        if isinstance(sla, bool) or not isinstance(sla, (int, float)) or float(sla) <= 0:
            continue
        name = state.get("name")
        if isinstance(name, str) and name:
            result.append({"name": name, "sla_hours": float(sla)})
    return result


async def _effective_workflows(
    connection: asyncpg.Connection, *, tenant_id: UUID
) -> list[tuple[str, str, list[dict[str, Any]]]]:
    """Effective workflow SLA states per entity for one tenant.

    Returns ``(entity_key, table_name, sla_states)``. The module row comes
    from ``meta.workflow``; the tenant's latest ``workflow``
    customization replaces it outright (same layering the compiler
    uses). Entities without a workflow or without SLA states are skipped.
    """
    rows = await connection.fetch(
        "SELECT key, table_name FROM meta.entity WHERE is_active AND NOT is_child"
    )
    tables = {str(row["key"]): str(row["table_name"]) for row in rows}
    module_workflows: dict[str, dict[str, Any]] = {}
    for row in await connection.fetch(
        "SELECT entity_key, definition FROM meta.workflow WHERE is_active"
    ):
        raw = row["definition"]
        definition = json.loads(raw) if isinstance(raw, str) else raw
        if isinstance(definition, dict):
            module_workflows[str(row["entity_key"])] = definition
    tenant_workflows: dict[str, dict[str, Any]] = {}
    for row in await connection.fetch(
        "SELECT target, payload FROM meta.customization"
        " WHERE tenant_id = $1 AND kind = 'workflow' AND NOT COALESCE(is_orphaned, false)"
        " ORDER BY created_at",
        tenant_id,
    ):
        raw_payload = row["payload"]
        payload = json.loads(raw_payload) if isinstance(raw_payload, str) else raw_payload
        if isinstance(payload, dict):
            tenant_workflows[str(row["target"])] = payload
    result: list[tuple[str, str, list[dict[str, Any]]]] = []
    for entity_key, table_name in tables.items():
        workflow = tenant_workflows.get(entity_key, module_workflows.get(entity_key))
        states = _sla_states(workflow)
        if states:
            result.append((entity_key, table_name, states))
    return result


async def check_workflow_sla(
    connection: asyncpg.Connection, *, tenant_id: UUID, now: datetime | None = None
) -> dict[str, Any]:
    """Emit SLA-breach events for one tenant; returns counts (pure logic).

    Takes an engine-transaction connection (the engine scopes every query
    to ``tenant_id``) so tests and the scheduled wrapper share it.
    """
    moment = now if now is not None else datetime.now(UTC)
    checked = 0
    breached = 0
    for entity_key, table_name, sla_states in await _effective_workflows(
        connection, tenant_id=tenant_id
    ):
        schema, dot, table = table_name.partition(".")
        if not dot or not schema or not table:
            continue
        for state in sla_states:
            deadline = moment - timedelta(hours=state["sla_hours"])
            try:
                # A savepoint: a table that cannot be scanned must not cost
                # the breaches of the other entities.
                async with connection.transaction():
                    overdue = await connection.fetch(
                        f'SELECT id FROM "{schema}"."{table}"'
                        " WHERE tenant_id = $1 AND workflow_state = $2"
                        " AND modified_at < $3 AND deleted_at IS NULL"
                        " LIMIT 200",
                        tenant_id,
                        state["name"],
                        deadline,
                    )
            except asyncpg.PostgresError as exc:
                logger.warning("workflow SLA: cannot scan %s: %s", entity_key, error_text(exc))
                continue
            checked += len(overdue)
            if not overdue:
                continue
            # Only newly recorded breaches come back (DO NOTHING), so a
            # retry or a second tick never emits twice.
            inserted = await upsert_many(
                connection,
                SLA_BREACH,
                [
                    {"entity_key": entity_key, "document_id": doc["id"], "state": state["name"]}
                    for doc in overdue
                ],
                conflict=["entity_key", "document_id", "state"],
                tenant_id=tenant_id,
            )
            if not inserted:
                continue
            breached += len(inserted)
            payload = json.dumps(
                {"state": state["name"], "sla_hours": state["sla_hours"], "actor": "system"}
            )
            await insert_many(
                connection,
                OUTBOX,
                [
                    {
                        "event_type": f"{entity_key}.workflow.sla_breached",
                        "entity_key": entity_key,
                        "document_id": row["document_id"],
                        "payload": payload,
                    }
                    for row in inserted
                ],
                tenant_id=tenant_id,
            )
            await publish_outbox(connection)
    return {"checked": checked, "breached": breached}


@scheduled(
    SCHEDULE_CRON,
    name=SCHEDULE_NAME,
    queue="default",
    timeout=600.0,
    retries=1,
)
async def workflow_sla(ctx: HandlerContext) -> dict[str, Any]:
    """Hourly fan-out entry point: escalate overdue workflow states."""
    stats = await check_workflow_sla(ctx.connection, tenant_id=ctx.tenant_id)
    logger.info(
        "workflow SLA for tenant %s: %d overdue, %d breached",
        ctx.tenant_id,
        stats["checked"],
        stats["breached"],
    )
    return stats
