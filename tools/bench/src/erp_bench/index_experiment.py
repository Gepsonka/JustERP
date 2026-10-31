"""Per-tenant partial expression index experiment (issue #14).

Measures the ``tier = gold`` custom-field filter on the biggest bench
tenant before and after a partial expression index, then drops the index
again. This module creates no migration and no application code: the
verdict section of the report says what the real mechanism should look
like (owner, timing, naming, drop), but nothing here implements it.
"""

from __future__ import annotations

import os
import uuid
from typing import Any

import asyncpg
import httpx

from erp_bench.bench import LIST_SCENARIOS, _app_for, _measure_get, member_ids
from erp_bench.config import BenchConfig
from erp_bench.stats import summarize

EXPERIMENT_INDEX = "bench_exp_customer_tier"
CUSTOM_FIELD = "tier"
CUSTOM_VALUE = "gold"


def _custom_params() -> dict[str, Any]:
    for name, _description, params in LIST_SCENARIOS:
        if name == "list_filter_custom":
            return dict(params)
    raise AssertionError("list_filter_custom scenario missing")


def index_ddl(tenant_id: uuid.UUID) -> str:
    """DDL for the experiment index (tenant id is our own UUID, validated)."""
    validated = uuid.UUID(str(tenant_id))
    return (
        f"CREATE INDEX {EXPERIMENT_INDEX} ON crm.customer (((custom ->> '{CUSTOM_FIELD}')))"
        f" WHERE tenant_id = '{validated}'"
    )


async def _explain(admin: asyncpg.Connection, tenant_id: uuid.UUID, params: dict[str, Any]) -> str:
    from erp_bench.bench import _mirror_sql

    sql, values = _mirror_sql("list_filter_custom", params)
    rows = await admin.fetch(f"EXPLAIN (ANALYZE, BUFFERS) {sql}", str(tenant_id), *values)
    return "\n".join(str(row[0]) for row in rows)


async def run(config: BenchConfig) -> dict[str, Any]:
    """Run the before/after experiment; the index is dropped before return."""
    from erp_bench.seed import require_crm_installed

    await require_crm_installed(config)
    os.environ.setdefault("ENGINE_DATABASE_URL", config.engine_dsn)
    ids = member_ids(config.seed)
    tenant_id = ids["tenant_id"]
    params = _custom_params()
    app = _app_for(tenant_id, ids["user_id"])
    transport = httpx.ASGITransport(app=app)
    report: dict[str, Any] = {
        "method": (
            "Same in-process app as the list benchmark; the custom-field"
            " scenario (tier = gold on bench-01) is measured before the index,"
            " after CREATE INDEX + ANALYZE, and the index is dropped again."
        ),
        "index": EXPERIMENT_INDEX,
        "tenant": str(tenant_id),
        "filter": {"field": CUSTOM_FIELD, "op": "=", "value": CUSTOM_VALUE},
    }
    admin = await asyncpg.connect(config.admin_dsn)
    try:
        await admin.execute("SELECT set_config('app.tenant_id', $1, false)", str(tenant_id))
        report["gold_rows"] = int(
            await admin.fetchval(
                "SELECT count(*) FROM crm.customer"
                " WHERE tenant_id = $1 AND deleted_at IS NULL"
                f" AND custom ->> '{CUSTOM_FIELD}' = $2",
                tenant_id,
                CUSTOM_VALUE,
            )
        )
        async with httpx.AsyncClient(transport=transport, base_url="http://bench") as client:
            for _ in range(10):  # warmup outside the samples
                await _measure_get(client, params, 1)
            report["before"] = summarize(await _measure_get(client, params, config.list_iterations))
            report["plan_before"] = await _explain(admin, tenant_id, params)
            await admin.execute(index_ddl(tenant_id))
            await admin.execute("ANALYZE crm.customer")
            report["plan_after"] = await _explain(admin, tenant_id, params)
            report["after"] = summarize(await _measure_get(client, params, config.list_iterations))
    finally:
        await admin.execute(f"DROP INDEX IF EXISTS crm.{EXPERIMENT_INDEX}")
        await admin.close()
    from erp_core.db import close_pool

    await close_pool()
    return report
