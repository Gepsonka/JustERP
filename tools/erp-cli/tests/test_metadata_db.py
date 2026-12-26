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

_DUP_FIELD = {"name": "company_name", "type": "data", "label": "Duplicate"}


@pytest.fixture
def seed_tenant(admin_dsn: str) -> Iterator[tuple[uuid.UUID, str]]:
    """A throwaway tenant (the kernel needs no enablement); removed afterwards."""
    slug = f"mtest-{uuid.uuid4().hex[:10]}"

    async def setup() -> uuid.UUID:
        conn = await asyncpg.connect(admin_dsn)
        try:
            return uuid.UUID(
                str(
                    await conn.fetchval(
                        "insert into core.tenant (name, slug) values ($1, $2) returning id",
                        slug,
                        slug,
                    )
                )
            )
            # the kernel needs no tenant_module row (§9.11).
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
                " values ($1, 'core.Company', 'custom_field', $2)",
                tenant_id,
                json.dumps(_DUP_FIELD),
            )
            await conn.execute(
                "insert into meta.customization (tenant_id, target, kind, payload)"
                " values ($1, 'core.NoSuch', 'custom_field', $2)",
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
        assert f"FAIL {slug}: core.Company" in body
        assert "already exists" in body
        assert f"FAIL {slug}: core.NoSuch" in body
    finally:
        asyncio.run(clear_bad_rows())

    rerun = runner.invoke(app, ["metadata", "compile", "--check"], env=cli_env)
    assert rerun.exit_code == 0, rerun.output
    assert "FAIL" not in (rerun.output or "")


def test_compile_warns_about_an_orphaned_customization(
    runner: CliRunner,
    cli_env: dict[str, str],
    installed: list[str],
    seed_tenant: tuple[uuid.UUID, str],
    admin_dsn: str,
) -> None:
    """Its target is gone, so it is reported, not compiled."""
    tenant_id, slug = seed_tenant

    async def execute(statement: str) -> None:
        conn = await asyncpg.connect(admin_dsn)
        try:
            await conn.execute(statement, tenant_id)
        finally:
            await conn.close()

    asyncio.run(
        execute(
            "insert into meta.customization"
            " (tenant_id, target, kind, payload, is_orphaned, orphan_reason)"
            " values ($1, 'gone.Thing', 'custom_field', '{}', true, 'the entity is gone')"
        )
    )
    try:
        result = runner.invoke(app, ["metadata", "compile", "--check"], env=cli_env)
    finally:
        asyncio.run(execute("delete from meta.customization where tenant_id = $1"))
    assert result.exit_code == 0, result.output
    assert slug in result.output
    assert "gone.Thing" in result.output
    assert "the entity is gone" in result.output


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
                " values ($1, 'core.Company', 'entity_patch', $2)",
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
        assert f"FAIL {slug}: core.Company" in body
        assert "core.Company" in body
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
                " values ($1, 'core.Company', 'property_override', $2, true, $3)",
                tenant_id,
                json.dumps({"field": "gone", "property": "label", "value": "Gone"}),
                "field 'gone' no longer exists on 'core.Company'",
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


def test_an_invalid_workflow_is_reported_by_upgrade_compile_and_states(
    runner: CliRunner,
    cli_env: dict[str, str],
    installed: list[str],
    seed_tenant: tuple[uuid.UUID, str],
    admin_dsn: str,
) -> None:
    """Administrators of the installation hear that approvals are blocked (#424)."""
    tenant_id, slug = seed_tenant
    workflow = {
        "workflow": "Company approval",
        "states": [
            {"name": "New", "docstatus": 0, "read_only": ["x_gone"]},
            {"name": "Approved", "docstatus": 1},
        ],
        "transitions": [{"name": "Approve", "from": "New", "to": "Approved", "roles": ["Boss"]}],
    }

    async def run(statement: str, *args: object) -> None:
        conn = await asyncpg.connect(admin_dsn)
        try:
            await conn.execute(statement, *args)
        finally:
            await conn.close()

    asyncio.run(
        run(
            "insert into meta.customization (tenant_id, target, kind, payload)"
            " values ($1, 'core.Company', 'workflow', $2::jsonb)",
            tenant_id,
            json.dumps(workflow),
        )
    )
    try:
        upgraded = runner.invoke(app, ["modules", "upgrade", "masterdata"], env=cli_env)
        assert upgraded.exit_code == 0, upgraded.output
        assert f"APPROVALS BLOCKED for tenant {str(tenant_id)[:8]}" in upgraded.output
        assert "x_gone" in upgraded.output
        compiled = runner.invoke(app, ["metadata", "compile", "--check"], env=cli_env)
        assert compiled.exit_code == 1, compiled.output
        assert f"FAIL {slug}: core.Company: approvals blocked" in compiled.output
        states = runner.invoke(app, ["metadata", "workflow-states", "--tenant", slug], env=cli_env)
        assert states.exit_code == 1, states.output
        assert "approvals blocked" in states.output
    finally:
        asyncio.run(run("delete from meta.customization where tenant_id = $1", tenant_id))
        asyncio.run(run("delete from events.outbox where tenant_id = $1", tenant_id))


def test_an_upgrade_offers_a_step_the_module_gained(
    runner: CliRunner,
    cli_env: dict[str, str],
    installed: list[str],
    seed_tenant: tuple[uuid.UUID, str],
    admin_dsn: str,
) -> None:
    """The shipped purchase workflow gains Revise; a tenant's older copy keeps working (#424)."""
    tenant_id, slug = seed_tenant

    async def before_revise() -> None:
        """The database as the version without the step left it."""
        conn = await asyncpg.connect(admin_dsn)
        try:
            older = json.loads(
                await conn.fetchval(
                    "select definition from meta.workflow"
                    " where entity_key = 'purchasing.PurchaseOrder'"
                )
            )
            older["transitions"] = [t for t in older["transitions"] if t["name"] != "Revise"]
            await conn.execute(
                "update meta.workflow set definition = $1::jsonb"
                " where entity_key = 'purchasing.PurchaseOrder'",
                json.dumps(older),
            )
            await conn.execute(
                "insert into meta.customization (tenant_id, target, kind, payload)"
                " values ($1, 'purchasing.PurchaseOrder', 'workflow', $2::jsonb)",
                tenant_id,
                json.dumps(older),
            )
        finally:
            await conn.close()

    async def clear() -> None:
        conn = await asyncpg.connect(admin_dsn)
        try:
            await conn.execute("delete from meta.customization where tenant_id = $1", tenant_id)
            await conn.execute("delete from events.outbox where tenant_id = $1", tenant_id)
        finally:
            await conn.close()

    asyncio.run(before_revise())
    try:
        upgraded = runner.invoke(app, ["modules", "upgrade", "purchasing"], env=cli_env)
        assert upgraded.exit_code == 0, upgraded.output
        assert (
            f"tenant {str(tenant_id)[:8]}: the module's workflow on purchasing.PurchaseOrder"
            " now offers Revise: Rejected → Draft"
        ) in upgraded.output
        assert "APPROVALS BLOCKED" not in upgraded.output
        again = runner.invoke(app, ["modules", "upgrade", "purchasing"], env=cli_env)
        assert "now offers" not in again.output
        compiled = runner.invoke(app, ["metadata", "compile", "--check"], env=cli_env)
        assert compiled.exit_code == 0, compiled.output
        note = f"NOTE {slug}: purchasing.PurchaseOrder: the module's workflow also offers Revise"
        assert note in compiled.output
    finally:
        asyncio.run(clear())
        runner.invoke(app, ["modules", "upgrade", "purchasing"], env=cli_env)
