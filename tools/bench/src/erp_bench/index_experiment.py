"""Per-tenant partial expression index experiment (issues #14, #173).

Measures the ``tier = gold`` custom-field filter on the biggest bench
tenant in three arms — baseline, extended statistics only, and the real
``erp_core.metadata.indexes.ensure_custom_field_index`` mechanism (partial expression index plus
statistics, ADR 0006) — then drops everything again. The verdict section
says which arm the engine keeps; nothing here changes application code.

The ``meta.customization`` flip (``in_filter``) is raw SQL, so it publishes
no ``meta_changed`` (issue #361): this experiment must not rely on
cross-process eviction. It measures through the in-process app, whose
compiled-cache key carries the tenant's customization fingerprint, re-read
on every fetch, so the flip is seen without one.
"""

from __future__ import annotations

import os
import uuid
from typing import Any

import asyncpg
import httpx
from erp_core.metadata.indexes import ensure_custom_field_index

from erp_bench.bench import LIST_SCENARIOS, _app_for, _measure_get, member_ids
from erp_bench.config import BenchConfig
from erp_bench.stats import summarize

CUSTOM_FIELD = "tier"
CUSTOM_VALUE = "gold"
CUSTOM_FIELD_TYPE = "data"
CUSTOMER_ENTITY = "crm.Customer"
CUSTOMER_SCHEMA = "crm"
CUSTOMER_TABLE = "customer"


def _custom_params() -> dict[str, Any]:
    for name, _description, params in LIST_SCENARIOS:
        if name == "list_filter_custom":
            return dict(params)
    raise AssertionError("list_filter_custom scenario missing")


async def _explain(admin: asyncpg.Connection, tenant_id: uuid.UUID, params: dict[str, Any]) -> str:
    from erp_bench.bench import _mirror_sql

    sql, values = _mirror_sql("list_filter_custom", params)
    rows = await admin.fetch(f"EXPLAIN (ANALYZE, BUFFERS) {sql}", str(tenant_id), *values)
    return "\n".join(str(row[0]) for row in rows)


async def run(config: BenchConfig) -> dict[str, Any]:
    """Run the three-arm experiment; every arm is dropped before return."""
    from erp_bench.seed import require_crm_installed

    await require_crm_installed(config)
    os.environ.setdefault("DATABASE_URL", config.engine_dsn)
    ids = member_ids(config.seed)
    tenant_id = ids["tenant_id"]
    params = _custom_params()
    app = _app_for(tenant_id, ids["user_id"])
    transport = httpx.ASGITransport(app=app)
    report: dict[str, Any] = {
        "method": (
            "Same in-process app as the list benchmark; the custom-field"
            " scenario (tier = gold on bench-01) is measured at baseline,"
            " with extended statistics only, and with the real"
            " ensure_custom_field_index mechanism (ADR 0006), which is"
            " dropped again afterwards."
        ),
        "tenant": str(tenant_id),
        "filter": {"field": CUSTOM_FIELD, "op": "=", "value": CUSTOM_VALUE},
    }
    admin = await asyncpg.connect(config.admin_dsn)
    created_customization = False
    updated_customization = False
    try:
        report["gold_rows"] = int(
            await admin.fetchval(
                "SELECT count(*) FROM crm.customer"
                " WHERE tenant_id = $1 AND deleted_at IS NULL"
                f" AND custom ->> '{CUSTOM_FIELD}' = $2",
                tenant_id,
                CUSTOM_VALUE,
            )
        )
        # The real mechanism only indexes fields flagged in_filter. The seed
        # fixture owns the tier customization, so upgrade it in place and
        # restore it afterwards instead of deleting it. (A missing flag
        # reads back as NULL, so fetch the rows instead of the comparison.)
        customization_rows = await admin.fetch(
            "SELECT id, (payload ->> 'in_filter') = 'true' AS flagged"
            " FROM meta.customization WHERE tenant_id = $1 AND target = $2"
            " AND kind = 'custom_field' AND payload ->> 'name' = $3",
            tenant_id,
            CUSTOMER_ENTITY,
            CUSTOM_FIELD,
        )
        if not customization_rows:
            await admin.execute(
                "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
                " VALUES ($1, $2, 'custom_field', $3::jsonb)",
                tenant_id,
                CUSTOMER_ENTITY,
                '{"name": "tier", "type": "data", "label": "Tier", "in_filter": true}',
            )
            created_customization = True
        elif not any(row["flagged"] for row in customization_rows):
            await admin.execute(
                "UPDATE meta.customization SET payload = payload || '{\"in_filter\": true}'"
                " WHERE tenant_id = $1 AND target = $2 AND kind = 'custom_field'"
                " AND payload ->> 'name' = $3",
                tenant_id,
                CUSTOMER_ENTITY,
                CUSTOM_FIELD,
            )
            updated_customization = True
        async with httpx.AsyncClient(transport=transport, base_url="http://bench") as client:
            for _ in range(10):  # warmup outside the samples
                await _measure_get(client, params, 1)
            report["before"] = summarize(await _measure_get(client, params, config.list_iterations))
            report["plan_before"] = await _explain(admin, tenant_id, params)
            stats_name = await admin.fetchval(
                "SELECT core.custom_field_stats_name($1, $2)", CUSTOMER_TABLE, CUSTOM_FIELD
            )
            await admin.execute(
                f"CREATE STATISTICS IF NOT EXISTS crm.{stats_name}"
                f" ON (((custom ->> '{CUSTOM_FIELD}'))) FROM crm.customer"
            )
            await admin.execute("ANALYZE crm.customer")
            report["plan_stats_only"] = await _explain(admin, tenant_id, params)
            report["stats_only"] = summarize(
                await _measure_get(client, params, config.list_iterations)
            )
            await admin.execute(f"DROP STATISTICS IF EXISTS crm.{stats_name}")
            index_name = await ensure_custom_field_index(
                admin,
                CUSTOMER_SCHEMA,
                CUSTOMER_TABLE,
                CUSTOM_FIELD,
                CUSTOM_FIELD_TYPE,
                tenant_id,
            )
            report["index"] = index_name
            report["plan_after"] = await _explain(admin, tenant_id, params)
            report["after"] = summarize(await _measure_get(client, params, config.list_iterations))
    finally:
        # Drop the experiment index only when the run created it: an arm
        # that never reached ensure leaves nothing managed to drop.
        managed = await admin.fetchval(
            "SELECT count(*) FROM core.managed_index WHERE kind = 'custom'"
            " AND schema_name = $1 AND table_name = $2 AND field_name = $3"
            " AND tenant_id = $4",
            CUSTOMER_SCHEMA,
            CUSTOMER_TABLE,
            CUSTOM_FIELD,
            tenant_id,
        )
        if managed:
            await admin.execute(
                "SELECT core.drop_custom_field_index($1, $2, $3, $4)",
                CUSTOMER_SCHEMA,
                CUSTOMER_TABLE,
                CUSTOM_FIELD,
                tenant_id,
            )
        if created_customization:
            await admin.execute(
                "DELETE FROM meta.customization WHERE tenant_id = $1"
                " AND target = $2 AND kind = 'custom_field' AND payload ->> 'name' = $3",
                tenant_id,
                CUSTOMER_ENTITY,
                CUSTOM_FIELD,
            )
        elif updated_customization:
            await admin.execute(
                "UPDATE meta.customization SET payload = payload - 'in_filter'"
                " WHERE tenant_id = $1 AND target = $2 AND kind = 'custom_field'"
                " AND payload ->> 'name' = $3",
                tenant_id,
                CUSTOMER_ENTITY,
                CUSTOM_FIELD,
            )
        await admin.close()
    from erp_core.db import close_pool

    await close_pool()
    return report
