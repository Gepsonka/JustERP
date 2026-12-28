"""Benchmark runner: list, save and concurrency scenarios (issue #14).

The API app runs in-process with the test stub context (``RequestContext``
injected like ``apps/api/tests/test_resource.py`` does) and requests go
through ``httpx.ASGITransport``. That measures the whole engine path —
routing, permissions, query building, Postgres, hooks, audit hook,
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
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

import asyncpg
import httpx
from erp_api.main import create_app
from erp_api.resource.read import list_documents
from erp_api.settings import ApiSettings
from erp_core.controllers import ControllerRegistry
from erp_core.db import EngineConnection, engine_transaction_for_job
from erp_core.deps import RequestContext, get_request_context
from erp_core.engine import EngineHandle
from erp_core.hooks import HookRegistry
from erp_core.permissions import DocumentShareRow, PermissionBundle, PermissionStore
from erp_core.registries import EngineRegistries
from erp_core.services import get_service_registry
from erp_core.testing import LoggedQuery, logged_queries

from erp_bench.config import BenchConfig
from erp_bench.generate import DORMANT_OWNER, DORMANT_STATUS, OWNERS
from erp_bench.stats import merge, summarize

ENTITY = "crm.Customer"
#: A user with whom nothing is shared.
NOBODY = uuid.UUID(int=0)
ENGINE_POOL_NOTE = "min 1 / max 10 (erp_core.db.get_pool)"
NAMING_POOL_NOTE = "min 1 / max 4 (erp_core.db.get_naming_pool)"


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
        "list_filter_status_rare",
        "Status of the 1% of new customers (status = Lead)",
        {"limit": 20, "filters": {"field": "status", "op": "=", "value": "Lead"}},
    ),
    (
        "list_filter_status_dormant",
        "Status of the 1% unchanged for longest (status = Inactive)",
        {"limit": 20, "filters": {"field": "status", "op": "=", "value": DORMANT_STATUS}},
    ),
    (
        "list_own_dormant",
        "Documents of the owner of the 1% unchanged for longest",
        {"limit": 20, "filters": {"field": "owner_id", "op": "=", "value": str(DORMANT_OWNER)}},
    ),
    (
        "list_filter_status_several",
        "Several statuses, none of them common (status in Inactive, Blocked)",
        {
            "limit": 20,
            "filters": {"field": "status", "op": "in", "value": [DORMANT_STATUS, "Blocked"]},
        },
    ),
    (
        "list_filter_status_all_but",
        "All but the common statuses (status not in Active, Lead)",
        {
            "limit": 20,
            "filters": {"field": "status", "op": "not_in", "value": ["Active", "Lead"]},
        },
    ),
    (
        "list_filter_status_of_owner",
        "All but one status, of one of 20 owners (status not Inactive, owner)",
        {
            "limit": 20,
            "filters": {
                "and": [
                    {"field": "status", "op": "!=", "value": DORMANT_STATUS},
                    {"field": "owner_id", "op": "=", "value": str(OWNERS[0])},
                ]
            },
        },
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


#: Lists that must find their first page with an index, whatever the machine is
#: doing: a page of 20 rows takes under 50 pages of 8 kB, a walk through the
#: tenant's rows thousands (issue #499).
PAGE_LIMIT = 100
PAGE_LIMITED = (
    "list_first_default",
    "list_filter_status",
    "list_filter_status_rare",
    "list_filter_status_dormant",
    "list_own_dormant",
    "list_filter_status_several",
    "list_filter_status_all_but",
    "list_filter_status_of_owner",
)
#: The list of somebody who sees their own documents, the 1% unchanged for longest,
#: and those shared with them. Not measured over HTTP, where the caller sees all.
OWN_OR_SHARED = "list_own_or_shared"
#: The same without one status, which none of these documents has.
OWN_OR_SHARED_BY_STATUS = "list_own_or_shared_by_status"
_SHARED_DOCUMENTS = 30


class _OwnAndShared(PermissionStore):
    """Permissions of somebody who sees their own documents and a few shared ones."""

    def __init__(self, shared: Sequence[uuid.UUID]) -> None:
        super().__init__()
        self._shared = shared

    async def for_entity(
        self, connection: EngineConnection, *, tenant_id: uuid.UUID, entity_key: str
    ) -> PermissionBundle:
        bundle = await super().for_entity(connection, tenant_id=tenant_id, entity_key=entity_key)
        own = tuple(replace(row, if_owner=True) for row in bundle.permissions)
        return replace(bundle, permissions=own)

    async def for_document_shares(
        self,
        connection: EngineConnection,  # noqa: ARG002 the shares are known
        *,
        tenant_id: uuid.UUID,  # noqa: ARG002
        user_id: uuid.UUID,  # noqa: ARG002
        entity_key: str,
    ) -> tuple[DocumentShareRow, ...]:
        return tuple(DocumentShareRow(entity_key, str(one)) for one in self._shared)


async def pages_read(connection: asyncpg.Connection, tenant_id: uuid.UUID) -> dict[str, int]:
    """How many 8 kB pages each limited list reads, cached or not."""
    scenarios = {name: params for name, _, params in LIST_SCENARIOS}
    queries = {name: await list_query(tenant_id, scenarios[name]) for name in PAGE_LIMITED}
    queries[OWN_OR_SHARED] = await own_or_shared_query(connection, tenant_id)
    queries[OWN_OR_SHARED_BY_STATUS] = await own_or_shared_query(
        connection, tenant_id, {"field": "status", "op": "!=", "value": "Lead"}
    )
    return {name: await page_count(connection, query) for name, query in queries.items()}


async def own_or_shared_query(
    connection: asyncpg.Connection, tenant_id: uuid.UUID, filters: dict[str, Any] | None = None
) -> LoggedQuery:
    """The query of :data:`OWN_OR_SHARED`, with a filter if there is one."""
    shared = await connection.fetch(
        "SELECT id FROM crm.customer WHERE tenant_id = $1 ORDER BY id LIMIT $2",
        tenant_id,
        _SHARED_DOCUMENTS,
    )
    return await list_query(
        tenant_id,
        {"limit": 20, **({"filters": filters} if filters else {})},
        user_id=DORMANT_OWNER,
        permissions=_OwnAndShared([row["id"] for row in shared]),
    )


async def page_count(connection: asyncpg.Connection, query: LoggedQuery) -> int:
    """How many 8 kB pages one query reads, cached or not."""
    plan = await connection.fetchval(
        f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {query.sql}", *query.args
    )
    top = json.loads(plan)[0]["Plan"]
    return int(top["Shared Hit Blocks"]) + int(top["Shared Read Blocks"])


def over_the_limit(pages: dict[str, int]) -> dict[str, int]:
    """The lists that read more than :data:`PAGE_LIMIT` pages."""
    return {name: count for name, count in pages.items() if count > PAGE_LIMIT}


async def _deep_page_params(client: httpx.AsyncClient, config: BenchConfig) -> dict[str, Any]:
    """Walk ``deep_page_count`` pages; the parameters of the page at that depth."""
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
    return {"limit": config.deep_page_size, "cursor": cursor}


async def _measure_creates(
    client: httpx.AsyncClient, config: BenchConfig, tag: str
) -> tuple[list[float], list[str]]:
    """Time document creates (naming, hooks, audit hook, outbox included)."""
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
    """Time document updates (hooks, audit hook, outbox included)."""
    admin = await asyncpg.connect(config.admin_dsn)
    try:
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


async def list_query(
    tenant_id: uuid.UUID,
    params: dict[str, Any],
    *,
    user_id: uuid.UUID = NOBODY,
    permissions: PermissionStore | None = None,
) -> LoggedQuery:
    """The query the engine sends for one list, recorded while it runs."""
    filters = params.get("filters")
    async with engine_transaction_for_job(tenant_id=tenant_id) as tx:
        engine = EngineHandle(
            tx=tx,
            registries=EngineRegistries(
                controllers=ControllerRegistry(),
                hooks=HookRegistry(),
                services=get_service_registry(),
            ),
            tenant_id=tenant_id,
            user_id=user_id,
            roles=("Tenant Admin",),
            permissions=permissions or PermissionStore(),
        )
        async with logged_queries(tx.connection) as queries:
            await list_documents(
                engine,
                ENTITY,
                filters=None if filters is None else json.dumps(filters),
                fields=None,
                order_by=params.get("order_by"),
                limit=params["limit"],
                cursor=params.get("cursor"),
            )
    [page] = [query for query in queries if " ORDER BY " in query.sql and " LIMIT $" in query.sql]
    return page


async def explain_list(
    connection: asyncpg.Connection, tenant_id: uuid.UUID, params: dict[str, Any]
) -> str:
    """``EXPLAIN (ANALYZE, BUFFERS)`` of the query the engine sends for one list."""
    query = await list_query(tenant_id, params)
    rows = await connection.fetch(f"EXPLAIN (ANALYZE, BUFFERS) {query.sql}", *query.args)
    return "\n".join(str(row[0]) for row in rows)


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
    os.environ.setdefault("DATABASE_URL", config.engine_dsn)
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
                deep_params = await _deep_page_params(client, config)
                deep = await _measure_get(
                    client, deep_params, max(config.list_iterations // 10, 10)
                )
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
            params_map["list_deep_page"] = deep_params
            admin = await asyncpg.connect(config.admin_dsn)
            try:
                report["pages_read"] = await pages_read(admin, ids["tenant_id"])
                report["explains"][slowest_key] = await explain_list(
                    admin, ids["tenant_id"], params_map[slowest_base]
                )
            finally:
                await admin.close()
            report["explains"]["slowest_scenario"] = slowest_key
    finally:
        from erp_core.db import close_pool

        leftover = await _delete_created(config, created_ids)
        report["save_cleanup"] = {"created": len(created_ids), "leftover": leftover}
        await close_pool()
    return report
