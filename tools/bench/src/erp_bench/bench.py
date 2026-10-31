"""Benchmark runner: list, save and concurrency scenarios (issue #14).

The API app runs in-process with the test stub context (``RequestContext``
injected like ``apps/api/tests/test_resource.py`` does) and requests go
through ``httpx.ASGITransport``. That measures the whole engine path —
routing, permissions, query building, Postgres, hooks, audit trigger,
outbox and naming — minus TCP and JWT verification, which are small and
constant. The report records this so the numbers stay honest.
"""

from __future__ import annotations

import asyncio
import json
import os
import platform
import time
import uuid
from typing import Any

import asyncpg
import httpx
from erp_api.main import create_app
from erp_api.settings import ApiSettings
from erp_core.deps import RequestContext, get_request_context

from erp_bench.config import BenchConfig
from erp_bench.stats import merge, summarize

ENTITY = "crm.Customer"
ENGINE_POOL_NOTE = "min 1 / max 10 (erp_core.db.get_pool)"
NAMING_POOL_NOTE = "min 1 / max 4 (erp_core.db.get_naming_pool)"

SELECT_COLUMNS = (
    "id",
    "tenant_id",
    "name",
    "docstatus",
    "workflow_state",
    "owner_id",
    "created_at",
    "created_by",
    "modified_at",
    "modified_by",
    "version",
    "custom",
    "deleted_at",
    "customer_name",
    "email",
    "phone",
    "status",
    "notes",
)


def member_ids(seed: int) -> dict[str, uuid.UUID]:
    """Deterministic bench member ids (mirrors :func:`erp_bench.seed.ensure_tenants`)."""
    return {
        "tenant_id": uuid.uuid5(uuid.NAMESPACE_URL, f"erp-bench:{seed}:bench-01"),
        "user_id": uuid.uuid5(uuid.NAMESPACE_URL, f"erp-bench:{seed}:user"),
    }


def _app_for(tenant_id: uuid.UUID, user_id: uuid.UUID) -> Any:
    """API app with the request context stubbed (same as the API tests).

    Rate limiting is disabled: the per-principal bucket (1000 req/min)
    is flood protection, not part of the measured engine path, and every
    in-process request would otherwise share one bucket and 429.
    """
    app = create_app(ApiSettings(rate_limit_enabled=False))

    def _override() -> RequestContext:
        return RequestContext(
            user_id=str(user_id),
            tenant_id=str(tenant_id),
            roles=("Tenant Admin",),
            platform_admin=False,
            principal_type="user",
            scopes=(),
        )

    app.dependency_overrides[get_request_context] = _override
    return app


async def _timed_request(
    client: httpx.AsyncClient, method: str, url: str, **kwargs: Any
) -> tuple[float, Any]:
    """One request; returns (elapsed_ms, parsed JSON body). Fails fast on errors."""
    start = time.perf_counter()
    response = await client.request(method, url, **kwargs)
    body = response.json()
    elapsed_ms = (time.perf_counter() - start) * 1000.0
    if response.status_code >= 400:
        raise RuntimeError(f"{method} {url} -> {response.status_code}: {body!r}"[:2000])
    return elapsed_ms, body


async def _warmup(client: httpx.AsyncClient, rounds: int = 20) -> None:
    for _ in range(rounds):
        await _timed_request(client, "GET", f"/api/v1/resource/{ENTITY}", params={"limit": 20})


async def _measure_get(
    client: httpx.AsyncClient, params: dict[str, Any], iterations: int
) -> list[float]:
    request_params = {
        key: (json.dumps(value) if key == "filters" else value) for key, value in params.items()
    }
    samples: list[float] = []
    for _ in range(iterations):
        elapsed_ms, _ = await _timed_request(
            client, "GET", f"/api/v1/resource/{ENTITY}", params=request_params
        )
        samples.append(elapsed_ms)
    return samples


LIST_SCENARIOS: tuple[tuple[str, str, dict[str, Any]], ...] = (
    ("list_first_default", "First page, default sort (modified_at desc)", {"limit": 20}),
    (
        "list_first_name_sort",
        "First page sorted by customer_name",
        {
            "limit": 20,
            "order_by": "customer_name",
        },
    ),
    (
        "list_first_email_sort",
        "First page sorted by email (in_list_view index)",
        {
            "limit": 20,
            "order_by": "email",
        },
    ),
    (
        "list_first_status_sort",
        "First page sorted by status (in_list_view index)",
        {
            "limit": 20,
            "order_by": "status",
        },
    ),
    (
        "list_filter_status",
        "Status equality filter (status = Active)",
        {"limit": 20, "filters": {"field": "status", "op": "=", "value": "Active"}},
    ),
    (
        "list_filter_like",
        "Text LIKE filter (customer_name like 'son')",
        {
            "limit": 20,
            "filters": {"field": "customer_name", "op": "like", "value": "son"},
        },
    ),
    (
        "list_filter_custom",
        "Custom-field filter (tier = gold)",
        {"limit": 20, "filters": {"field": "tier", "op": "=", "value": "gold"}},
    ),
)


async def _measure_deep_page(client: httpx.AsyncClient, config: BenchConfig) -> list[float]:
    """Walk ``deep_page_count`` pages, then time the page at that depth."""
    cursor: str | None = None
    for _ in range(config.deep_page_count):
        _, body = await _timed_request(
            client,
            "GET",
            f"/api/v1/resource/{ENTITY}",
            params={
                "limit": config.deep_page_size,
                **({"cursor": cursor} if cursor else {}),
            },
        )
        cursor = body["next_cursor"]
        if cursor is None:
            break
    if cursor is None:
        raise RuntimeError("table too small to reach the deep page")
    params: dict[str, Any] = {"limit": config.deep_page_size, "cursor": cursor}
    return await _measure_get(client, params, max(config.list_iterations // 10, 10))


async def _measure_creates(
    client: httpx.AsyncClient, config: BenchConfig, tag: str
) -> tuple[list[float], list[str]]:
    """Time document creates (naming, hooks, audit trigger, outbox included)."""
    samples: list[float] = []
    created_ids: list[str] = []
    for index in range(config.save_iterations):
        body = {
            "customer_name": f"Bench Save {tag} {index}",
            "status": "Lead",
            "email": f"bench-save-{config.seed}-{tag}-{index}@example.com",
            "tier": "gold",
        }
        elapsed_ms, created = await _timed_request(
            client, "POST", f"/api/v1/resource/{ENTITY}", json=body
        )
        samples.append(elapsed_ms)
        created_ids.append(str(created["id"]))
    return samples, created_ids


async def _measure_updates(
    client: httpx.AsyncClient, config: BenchConfig, tenant_id: uuid.UUID
) -> list[float]:
    """Time document updates (hooks, audit trigger, outbox included)."""
    admin = await asyncpg.connect(config.admin_dsn)
    try:
        await admin.execute("SELECT set_config('app.tenant_id', $1, false)", str(tenant_id))
        rows = await admin.fetch(
            "SELECT id, version FROM crm.customer"
            " WHERE tenant_id = $1 AND deleted_at IS NULL"
            " ORDER BY random() LIMIT $2",
            tenant_id,
            config.save_iterations,
        )
    finally:
        await admin.close()
    if len(rows) < config.save_iterations:
        raise RuntimeError(f"only {len(rows)} rows available for the update benchmark")
    samples: list[float] = []
    for index, row in enumerate(rows):
        read_ms, document = await _timed_request(
            client, "GET", f"/api/v1/resource/{ENTITY}/{row['id']}"
        )
        del read_ms  # setup read stays outside the measured update
        elapsed_ms, _ = await _timed_request(
            client,
            "PATCH",
            f"/api/v1/resource/{ENTITY}/{row['id']}",
            json={"version": int(document["version"]), "phone": f"+1-555-019-{index:04d}"},
        )
        samples.append(elapsed_ms)
    return samples


async def _measure_concurrency(client: httpx.AsyncClient, config: BenchConfig) -> dict[str, Any]:
    """Concurrent first-page readers at 1, 8 and 32 clients."""
    outcome: dict[str, Any] = {}

    async def _worker(slot: int, samples: list[list[float]], requests: int) -> None:
        for _ in range(requests):
            elapsed_ms, _ = await _timed_request(
                client, "GET", f"/api/v1/resource/{ENTITY}", params={"limit": 20}
            )
            samples[slot].append(elapsed_ms)

    for level in config.concurrency_levels:
        per_client: list[list[float]] = [[] for _ in range(level)]
        requests = config.concurrency_requests_per_client
        wall_start = time.perf_counter()
        await asyncio.gather(*(_worker(slot, per_client, requests) for slot in range(level)))
        wall_s = time.perf_counter() - wall_start
        samples = merge(*per_client)
        stats = summarize(samples)
        stats["throughput_rps"] = round(len(samples) / wall_s, 1) if wall_s > 0 else 0.0
        stats["wall_s"] = round(wall_s, 2)
        outcome[f"clients_{level}"] = stats
    return outcome


def _mirror_sql(scenario: str, params: dict[str, Any]) -> tuple[str, list[Any]]:
    """Hand-mirrored SQL for a list scenario (the engine builds it dynamically).

    Mirrors the WHERE/ORDER/LIMIT shape of ``list_documents`` (tenant scope,
    soft-delete guard, keyset order ``<sort>, id ASC``, ``limit + 1`` rows)
    so the plan shows the real access path. Approximations are documented
    in the report: the column list is the readable set and the LIKE pattern
    is inlined after escaping (the engine binds it).
    """
    columns = ", ".join(f'"{name}"' for name in SELECT_COLUMNS)
    clauses = ["tenant_id = $1", "deleted_at IS NULL"]
    values: list[Any] = []
    order = '"modified_at" DESC'
    filters_raw = params.get("filters")
    if isinstance(filters_raw, dict):
        filt: dict[str, Any] = filters_raw
        if filt["field"] == "status":
            values.append(filt["value"])
            clauses.append(f'"status" = ${len(values) + 1}')
        elif filt["field"] == "customer_name":
            clauses.append("\"customer_name\" ILIKE '%son%'")
        elif filt["field"] == "tier":
            values.append(filt["value"])
            clauses.append(f"(custom ->> 'tier') = ${len(values) + 1}")
    order_by = params.get("order_by")
    if isinstance(order_by, str) and order_by.lstrip("-").isidentifier():
        direction = "DESC" if order_by.startswith("-") else "ASC"
        order = f'"{order_by.lstrip("-")}" {direction}'
    limit = int(params.get("limit", 20)) + 1
    sql = (
        f"SELECT {columns} FROM crm.customer"
        f" WHERE {' AND '.join(clauses)}"
        f' ORDER BY {order}, "id" ASC LIMIT {limit}'
    )
    return sql, values


async def explain_scenario(
    config: BenchConfig,
    tenant_id: uuid.UUID,
    scenario: str,
    params: dict[str, Any],
) -> str:
    """``EXPLAIN (ANALYZE, BUFFERS)`` for a hand-mirrored list query."""
    sql, values = _mirror_sql(scenario, params)
    admin = await asyncpg.connect(config.admin_dsn)
    try:
        await admin.execute("SELECT set_config('app.tenant_id', $1, false)", str(tenant_id))
        rows = await admin.fetch(f"EXPLAIN (ANALYZE, BUFFERS) {sql}", str(tenant_id), *values)
        return "\n".join(str(r[0]) for r in rows)
    finally:
        await admin.close()


async def machine_info(config: BenchConfig) -> dict[str, Any]:
    """Record the machine and Postgres the numbers were measured on."""
    uname = platform.uname()
    memory = "unknown"
    try:  # portable: works on Linux and macOS (no /proc on the latter)
        memory = f"{os.sysconf('SC_PAGE_SIZE') * os.sysconf('SC_PHYS_PAGES') // 1024} kB"
    except (OSError, ValueError):
        mem_path = "/proc/meminfo"
        try:
            with open(mem_path, encoding="utf-8") as handle:
                for line in handle:
                    if line.startswith("MemTotal:"):
                        memory = line.split()[1] + " kB"
                        break
        except OSError:
            pass
    admin = await asyncpg.connect(config.admin_dsn)
    try:
        version = str(await admin.fetchval("SELECT version()"))
        settings = {}
        for key in ("shared_buffers", "max_connections", "effective_cache_size"):
            settings[key] = str(await admin.fetchval(f"SHOW {key}"))
    finally:
        await admin.close()
    return {
        "system": f"{uname.system} {uname.release} {uname.machine}",
        "python": platform.python_version(),
        "cpu_count": os.cpu_count(),
        "memory_total": memory,
        "postgres": version,
        "postgres_settings": settings,
        "engine_pool": ENGINE_POOL_NOTE,
        "naming_pool": NAMING_POOL_NOTE,
    }


async def _delete_created(config: BenchConfig, created_ids: list[str]) -> int:
    """Remove rows the save benchmark created (plus their outbox/audit rows)."""
    if not created_ids:
        return 0
    ids = [uuid.UUID(value) for value in created_ids]
    admin = await asyncpg.connect(config.admin_dsn)
    try:
        await admin.execute("DELETE FROM events.outbox WHERE document_id = ANY($1)", ids)
        await admin.execute("DELETE FROM audit.change_log WHERE document_id = ANY($1)", ids)
        await admin.execute("DELETE FROM crm.customer WHERE id = ANY($1)", ids)
        count = await admin.fetchval("SELECT count(*) FROM crm.customer WHERE id = ANY($1)", ids)
        return int(count)
    finally:
        await admin.close()


async def run_all(config: BenchConfig) -> dict[str, Any]:
    """Run every scenario and return the JSON-serializable report (no cleanup)."""
    from erp_bench.seed import require_crm_installed

    await require_crm_installed(config)
    os.environ.setdefault("ENGINE_DATABASE_URL", config.engine_dsn)
    ids = member_ids(config.seed)
    app = _app_for(ids["tenant_id"], ids["user_id"])
    report: dict[str, Any] = {
        "method": (
            "FastAPI app in-process with RequestContext stubbed (as in"
            " apps/api/tests/test_resource.py), requests via httpx ASGITransport."
            " Rate limiting disabled (flood protection, not the measured path)."
            " Measures the full engine path minus TCP and JWT verification."
        ),
        "entity": ENTITY,
        "config": {
            "seed": config.seed,
            "total_rows": config.total_rows,
            "tenants": [
                {"slug": plan.slug, "share": plan.share, "rows": plan.rows}
                for plan in config.tenants
            ],
            "list_iterations": config.list_iterations,
            "save_iterations": config.save_iterations,
            "deep_pages": [config.deep_page_size, config.deep_page_count],
            "concurrency": {
                "levels": list(config.concurrency_levels),
                "requests_per_client": config.concurrency_requests_per_client,
            },
            "repeat": config.repeat,
        },
        "machine": await machine_info(config),
        "scenarios": {},
        "concurrency": {},
        "explains": {},
    }
    created_ids: list[str] = []
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://bench") as client:
            await _warmup(client)
            for repeat in range(config.repeat):
                tag = f"r{repeat}"
                for name, _description, params in LIST_SCENARIOS:
                    samples = await _measure_get(client, params, config.list_iterations)
                    key = f"{name}__{tag}" if config.repeat > 1 else name
                    report["scenarios"][key] = summarize(samples)
                deep = await _measure_deep_page(client, config)
                report["scenarios"][
                    f"list_deep_page__{tag}" if config.repeat > 1 else "list_deep_page"
                ] = summarize(deep)
                creates, ids_now = await _measure_creates(client, config, tag)
                created_ids.extend(ids_now)
                report["scenarios"][
                    f"save_create__{tag}" if config.repeat > 1 else "save_create"
                ] = summarize(creates)
                updates = await _measure_updates(client, config, ids["tenant_id"])
                report["scenarios"][
                    f"save_update__{tag}" if config.repeat > 1 else "save_update"
                ] = summarize(updates)
            report["concurrency"] = await _measure_concurrency(client, config)
            list_keys = [name for name in report["scenarios"] if name.startswith("list_")]
            slowest_key = max(
                list_keys,
                key=lambda n: float(report["scenarios"][n]["p95_ms"]),
            )
            slowest_base = slowest_key.split("__")[0]
            params_map = {name: params for name, _, params in LIST_SCENARIOS}
            if slowest_base == "list_deep_page":
                explain_params = {"limit": config.deep_page_size}
            else:
                explain_params = params_map[slowest_base]
            report["explains"][slowest_key] = await explain_scenario(
                config, ids["tenant_id"], slowest_base, explain_params
            )
            report["explains"]["slowest_scenario"] = slowest_key
    finally:
        from erp_core.db import close_pool

        leftover = await _delete_created(config, created_ids)
        report["save_cleanup"] = {"created": len(created_ids), "leftover": leftover}
        await close_pool()
    return report
