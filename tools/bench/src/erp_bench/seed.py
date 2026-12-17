"""Scratch-database seeding: tenants, bulk COPY load, cleanup (issue #14).

Bulk rows go straight to ``crm.customer`` with ``COPY`` (the API write
path would take hours for 1M rows). ``COPY`` bypasses the write layer, so
the load leaves no audit rows and the outbox is untouched — both are per-request side effects
of the write path, which the save benchmark measures separately. After
the load, the naming counters are advanced past the seeded names so API
creates never collide with them, and the table is analyzed.

The ``meta.customization`` rows are written with raw SQL too, so they
publish no ``meta_changed`` (issue #361): bench runs must not rely on
cross-process eviction. They do not need to: the compiled cache key carries
the tenant's customization fingerprint, re-read on every fetch, so a
changed customization is never served stale in the measuring process.
"""

from __future__ import annotations

import asyncio
import json
import uuid

import asyncpg

from erp_bench.config import BenchConfig
from erp_bench.generate import COPY_COLUMNS, generate_rows, to_copy_records

CUSTOMER_SERIES = "CUST-.#####"
CUSTOMER_ENTITY = "crm.Customer"

#: The benchmark suite measures the CRM sample entity, so it only runs
#: where the ``crm`` module is installed (never in a core-only
#: distribution). Every entry point calls :func:`require_crm_installed`
#: first and fails with a how-to-fix message otherwise.


async def ensure_tenants(config: BenchConfig) -> dict[str, uuid.UUID]:
    """Create bench tenants plus one API member on the biggest tenant."""
    admin = await asyncpg.connect(config.admin_dsn)
    ids: dict[str, uuid.UUID] = {}
    try:
        for plan in config.tenants:
            tenant_id = uuid.uuid5(uuid.NAMESPACE_URL, f"erp-bench:{config.seed}:{plan.slug}")
            await admin.execute(
                "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)"
                " ON CONFLICT (id) DO UPDATE SET name = $2, slug = $3",
                tenant_id,
                plan.name,
                f"{plan.slug}-{config.seed}",
            )
            ids[plan.slug] = tenant_id
        biggest = config.tenants[0].slug
        tenant_id = ids[biggest]
        user_id = uuid.uuid5(uuid.NAMESPACE_URL, f"erp-bench:{config.seed}:user")
        role_id = uuid.uuid5(uuid.NAMESPACE_URL, f"erp-bench:{config.seed}:role")
        if await admin.fetchval('SELECT 1 FROM identity."user" WHERE id = $1', user_id) is None:
            await admin.execute(
                "SELECT identity.provision_user($1, $2)",
                user_id,
                f"bench-{config.seed}@example.com",
            )
        await admin.execute(
            'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)'
            " ON CONFLICT (id) DO UPDATE SET active_tenant_id = $2",
            user_id,
            tenant_id,
        )
        await admin.execute(
            "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, 'Tenant Admin')"
            " ON CONFLICT (id) DO NOTHING",
            role_id,
            tenant_id,
        )
        await admin.execute(
            "INSERT INTO core.user_role (tenant_id, user_id, role_id)"
            " VALUES ($1, $2, $3) ON CONFLICT DO NOTHING",
            tenant_id,
            user_id,
            role_id,
        )
        await admin.execute(
            "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
            " VALUES ($1, $2, 'custom_field', $3::jsonb) ON CONFLICT DO NOTHING",
            tenant_id,
            CUSTOMER_ENTITY,
            json.dumps({"name": "tier", "type": "data", "label": "Tier"}),
        )
    finally:
        await admin.close()
    return ids


async def load_rows(config: BenchConfig, tenant_ids: dict[str, uuid.UUID]) -> int:
    """COPY all planned rows; returns the row count written."""
    from erp_core.naming import counter_key

    series_key = counter_key(CUSTOMER_SERIES)
    admin = await asyncpg.connect(config.admin_dsn)
    total = 0
    try:
        # COPY bypasses the engine's write layer, so the rows leave no audit
        # trail (the audit is a write hook since issue #357).
        for plan in config.tenants:
            tenant_id = tenant_ids[plan.slug]
            remaining = plan.rows
            start = 0
            while remaining > 0:
                batch = min(remaining, config.copy_batch_rows)
                rows = list(
                    generate_rows(
                        tenant_id=str(tenant_id),
                        start=start,
                        count=batch,
                        seed=config.seed,
                    )
                )
                records = [(tenant_id, *r[1:]) for r in to_copy_records(rows)]
                await admin.copy_records_to_table(
                    "customer",
                    records=records,
                    columns=list(COPY_COLUMNS),
                    schema_name="crm",
                )
                total += batch
                start += batch
                remaining -= batch
            await admin.execute(
                "INSERT INTO core.naming_counter (tenant_id, series_key, last_value)"
                " VALUES ($1, $2, $3)"
                " ON CONFLICT (tenant_id, series_key)"
                " DO UPDATE SET last_value = GREATEST(core.naming_counter.last_value, $3)",
                tenant_id,
                series_key,
                plan.rows,
            )
        await admin.execute("VACUUM (ANALYZE) crm.customer")
    finally:
        await admin.close()
    return total


async def verify_counts(config: BenchConfig, tenant_ids: dict[str, uuid.UUID]) -> dict[str, int]:
    """Row counts per tenant (and total) for the report."""
    admin = await asyncpg.connect(config.admin_dsn)
    try:
        counts: dict[str, int] = {}
        for plan in config.tenants:
            counts[plan.slug] = await admin.fetchval(
                "SELECT count(*) FROM crm.customer WHERE tenant_id = $1",
                tenant_ids[plan.slug],
            )
        return counts
    finally:
        await admin.close()


def crm_missing_message(admin_dsn: str) -> str:
    """How-to-fix message when the ``crm`` module is not installed."""
    return (
        "erp-bench requires the crm module, but it is not installed in "
        f"{admin_dsn}. Run `erp modules install crm` against a distribution "
        "that lists crm (the default justerp.deploy.yaml does), then re-run."
    )


async def require_crm_installed(config: BenchConfig) -> None:
    """Fail fast unless ``crm`` is installed in the bench database."""
    admin = await asyncpg.connect(config.admin_dsn)
    try:
        state = await admin.fetchval("SELECT state FROM meta.installed_module WHERE name = 'crm'")
    finally:
        await admin.close()
    if state != "installed":
        raise RuntimeError(crm_missing_message(config.admin_dsn))


async def cleanup(config: BenchConfig) -> None:
    """Delete everything ``ensure_tenants``/``load_rows`` created (idempotent)."""
    await require_crm_installed(config)
    admin = await asyncpg.connect(config.admin_dsn)
    try:
        slugs = [f"{plan.slug}-{config.seed}" for plan in config.tenants]
        rows = await admin.fetch("SELECT id FROM core.tenant WHERE slug = ANY($1)", slugs)
        tenant_ids = [r["id"] for r in rows]
        if not tenant_ids:
            return
        await admin.execute("DELETE FROM meta.customization WHERE tenant_id = ANY($1)", tenant_ids)
        await admin.execute("DELETE FROM crm.customer WHERE tenant_id = ANY($1)", tenant_ids)
        await admin.execute("DELETE FROM events.outbox WHERE tenant_id = ANY($1)", tenant_ids)
        await admin.execute("DELETE FROM core.naming_counter WHERE tenant_id = ANY($1)", tenant_ids)
        await admin.execute("DELETE FROM audit.change_log WHERE tenant_id = ANY($1)", tenant_ids)
        await admin.execute("DELETE FROM core.user_role WHERE tenant_id = ANY($1)", tenant_ids)
        await admin.execute("DELETE FROM core.role WHERE tenant_id = ANY($1)", tenant_ids)
        user_rows = await admin.fetch(
            'SELECT id FROM core."user" WHERE active_tenant_id = ANY($1)', tenant_ids
        )
        user_ids = [r["id"] for r in user_rows]
        await admin.execute('DELETE FROM core."user" WHERE id = ANY($1)', user_ids)
        await admin.execute("DELETE FROM core.tenant WHERE id = ANY($1)", tenant_ids)
        if user_ids:
            await admin.execute('DELETE FROM identity."user" WHERE id = ANY($1)', user_ids)
    finally:
        await admin.close()


async def seed_all(config: BenchConfig, *, cleanup_first: bool = False) -> dict[str, int]:
    """Ensure tenants, bulk-load rows, and return per-tenant counts."""
    await require_crm_installed(config)
    if cleanup_first:
        await cleanup(config)
    tenant_ids = await ensure_tenants(config)
    await load_rows(config, tenant_ids)
    return await verify_counts(config, tenant_ids)


def main(argv: list[str] | None = None) -> int:
    """``erp-bench seed`` entry point (also used by :mod:`erp_bench.cli`)."""
    import argparse

    parser = argparse.ArgumentParser(description="Seed the scratch database")
    parser.add_argument("--total", type=int, default=1_000_000)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--cleanup-first", action="store_true")
    args = parser.parse_args(argv)
    config = BenchConfig(seed=args.seed).with_total(args.total)
    counts = asyncio.run(seed_all(config, cleanup_first=args.cleanup_first))
    print(f"seeded total={sum(counts.values())} counts={counts}")
    return 0
