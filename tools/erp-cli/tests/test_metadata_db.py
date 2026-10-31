"""Metadata compile --check against the shared local DB (seed tenant, cleanup)."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Iterator

import asyncpg
import pytest
from erp_cli.cli import app
from typer.testing import CliRunner

pytestmark = pytest.mark.db

_DUP_FIELD = {"name": "customer_name", "type": "data", "label": "Duplicate"}


@pytest.fixture
def seed_tenant(admin_dsn: str) -> Iterator[tuple[uuid.UUID, str]]:
    """A throwaway tenant with core+crm enabled; removed afterwards."""
    slug = f"mtest-{uuid.uuid4().hex[:10]}"

    async def setup() -> uuid.UUID:
        conn = await asyncpg.connect(admin_dsn)
        try:
            tenant_id = uuid.UUID(
                str(
                    await conn.fetchval(
                        "insert into core.tenant (name, slug) values ($1, $2) returning id",
                        slug,
                        slug,
                    )
                )
            )
            for module in ("core", "crm"):
                await conn.execute(
                    "insert into meta.tenant_module (tenant_id, module, state)"
                    " values ($1, $2, 'enabled')"
                    " on conflict (tenant_id, module) do nothing",
                    tenant_id,
                    module,
                )
            return tenant_id
        finally:
            await conn.close()

    tenant_id = asyncio.run(setup())
    yield tenant_id, slug

    async def teardown() -> None:
        conn = await asyncpg.connect(admin_dsn)
        try:
            await conn.execute("delete from core.tenant where id = $1", tenant_id)
        finally:
            await conn.close()

    asyncio.run(teardown())


def test_compile_check_clean(
    runner: CliRunner,
    cli_env: dict[str, str],
    installed: list[str],
    seed_tenant: tuple[uuid.UUID, str],
) -> None:
    result = runner.invoke(app, ["metadata", "compile", "--check"], env=cli_env)
    assert result.exit_code == 0, result.output
    assert "FAIL" not in (result.output or "")


def test_compile_reports_bad_customization(
    runner: CliRunner,
    cli_env: dict[str, str],
    installed: list[str],
    seed_tenant: tuple[uuid.UUID, str],
    admin_dsn: str,
) -> None:
    tenant_id, slug = seed_tenant

    async def seed_bad_rows() -> None:
        conn = await asyncpg.connect(admin_dsn)
        try:
            await conn.execute(
                "insert into meta.customization (tenant_id, target, kind, payload)"
                " values ($1, 'crm.Customer', 'custom_field', $2)",
                tenant_id,
                json.dumps(_DUP_FIELD),
            )
            await conn.execute(
                "insert into meta.customization (tenant_id, target, kind, payload)"
                " values ($1, 'crm.NoSuch', 'custom_field', $2)",
                tenant_id,
                json.dumps({"name": "x_extra", "type": "data", "label": "X"}),
            )
        finally:
            await conn.close()

    async def clear_bad_rows() -> None:
        conn = await asyncpg.connect(admin_dsn)
        try:
            await conn.execute("delete from meta.customization where tenant_id = $1", tenant_id)
        finally:
            await conn.close()

    asyncio.run(seed_bad_rows())
    try:
        result = runner.invoke(app, ["metadata", "compile", "--check"], env=cli_env)
        assert result.exit_code == 1, result.output
        body = result.output or ""
        assert f"FAIL {slug}: crm.Customer" in body
        assert "already exists" in body
        assert f"FAIL {slug}: crm.NoSuch" in body
    finally:
        asyncio.run(clear_bad_rows())

    rerun = runner.invoke(app, ["metadata", "compile", "--check"], env=cli_env)
    assert rerun.exit_code == 0, rerun.output
    assert "FAIL" not in (rerun.output or "")


def test_compile_reports_layer_errors_with_entity_and_layer(
    runner: CliRunner,
    cli_env: dict[str, str],
    installed: list[str],
    seed_tenant: tuple[uuid.UUID, str],
    admin_dsn: str,
) -> None:
    """A broken module patch fails --check with the entity and layer named."""
    tenant_id, slug = seed_tenant
    # The patch module is never installed, so it is invisible to every
    # other tenant (installed-only fallback); the seed tenant enables it
    # explicitly, which scopes the breakage to this test's tenant.
    module = f"mtest-broken-{uuid.uuid4().hex[:8]}"

    async def seed_bad_patch() -> None:
        conn = await asyncpg.connect(admin_dsn)
        try:
            await conn.execute(
                "insert into meta.tenant_module (tenant_id, module, state)"
                " values ($1, $2, 'enabled')",
                tenant_id,
                module,
            )
            await conn.execute(
                "insert into meta.patch (module, target, kind, payload)"
                " values ($1, 'crm.Customer', 'entity_patch', $2)",
                module,
                json.dumps({"modify_fields": [{"name": "no_such_field", "label": "X"}]}),
            )
        finally:
            await conn.close()

    async def clear_bad_patch() -> None:
        conn = await asyncpg.connect(admin_dsn)
        try:
            await conn.execute("delete from meta.patch where module = $1", module)
            await conn.execute(
                "delete from meta.tenant_module where tenant_id = $1 and module = $2",
                tenant_id,
                module,
            )
        finally:
            await conn.close()

    asyncio.run(seed_bad_patch())
    try:
        result = runner.invoke(app, ["metadata", "compile", "--check"], env=cli_env)
        assert result.exit_code == 1, result.output
        body = result.output or ""
        assert f"FAIL {slug}: crm.Customer" in body
        assert "crm.Customer" in body
        assert f"module-patch:{module}" in body
    finally:
        asyncio.run(clear_bad_patch())

    rerun = runner.invoke(app, ["metadata", "compile", "--check"], env=cli_env)
    assert rerun.exit_code == 0, rerun.output
    assert "FAIL" not in (rerun.output or "")


def test_orphans_lists_flagged_rows_and_filters_by_tenant(
    runner: CliRunner,
    cli_env: dict[str, str],
    installed: list[str],
    seed_tenant: tuple[uuid.UUID, str],
    admin_dsn: str,
) -> None:
    tenant_id, slug = seed_tenant

    async def seed_orphan() -> None:
        conn = await asyncpg.connect(admin_dsn)
        try:
            await conn.execute(
                "insert into meta.customization"
                " (tenant_id, target, kind, payload, is_orphaned, orphan_reason)"
                " values ($1, 'crm.Customer', 'property_override', $2, true, $3)",
                tenant_id,
                json.dumps({"field": "gone", "property": "label", "value": "Gone"}),
                "field 'gone' no longer exists on 'crm.Customer'",
            )
        finally:
            await conn.close()

    async def clear_orphan() -> None:
        conn = await asyncpg.connect(admin_dsn)
        try:
            await conn.execute("delete from meta.customization where tenant_id = $1", tenant_id)
        finally:
            await conn.close()

    asyncio.run(seed_orphan())
    try:
        result = runner.invoke(app, ["metadata", "orphans"], env=cli_env)
        assert result.exit_code == 0, result.output
        assert slug in (result.output or "")
        assert "property_override" in (result.output or "")
        scoped = runner.invoke(app, ["metadata", "orphans", "--tenant", slug], env=cli_env)
        assert scoped.exit_code == 0, scoped.output
        assert "property_override" in (scoped.output or "")
        other = runner.invoke(app, ["metadata", "orphans", "--tenant", "no-such"], env=cli_env)
        assert other.exit_code == 0, other.output
        assert "no orphaned customizations" in (other.output or "")
    finally:
        asyncio.run(clear_orphan())
