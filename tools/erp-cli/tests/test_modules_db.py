"""Modules install/upgrade against the shared local DB (idempotent, no resets)."""

from __future__ import annotations

import asyncio
import hashlib

import asyncpg
import pytest
from erp_cli.cli import app
from erp_cli.common import repo_root
from typer.testing import CliRunner

pytestmark = pytest.mark.db


def test_install_then_upgrade_is_noop(
    runner: CliRunner, cli_env: dict[str, str], installed: list[str]
) -> None:
    first = runner.invoke(app, ["modules", "install", "crm"], env=cli_env)
    assert first.exit_code == 0, first.output

    second = runner.invoke(app, ["modules", "install", "crm"], env=cli_env)
    assert second.exit_code == 0, second.output
    assert "module crm: already up to date" in (second.output or "")

    upgraded = runner.invoke(app, ["modules", "upgrade", "--all"], env=cli_env)
    assert upgraded.exit_code == 0, upgraded.output
    assert "already up to date" in (upgraded.output or "")


def test_modules_list_shows_installed_state(
    runner: CliRunner, cli_env: dict[str, str], installed: list[str]
) -> None:
    result = runner.invoke(app, ["modules", "list"], env=cli_env)
    assert result.exit_code == 0, result.output
    body = result.output or ""
    assert "installed" in body
    assert "crm" in body
    assert "core" not in body


def test_upgrade_rejects_unknown_module(
    runner: CliRunner, cli_env: dict[str, str], installed: list[str]
) -> None:
    result = runner.invoke(app, ["modules", "upgrade", "ghostmod"], env=cli_env)
    assert result.exit_code != 0
    assert "unknown module" in result.output


def test_install_refuses_tampered_migration(
    runner: CliRunner, cli_env: dict[str, str], installed: list[str]
) -> None:
    """A recorded checksum that stops matching its file fails with non-zero exit."""
    first_file = min((repo_root() / "modules" / "crm" / "migrations").glob("*.sql"))
    real_digest = hashlib.sha256(first_file.read_bytes()).hexdigest()
    fake_digest = "0" * 64

    async def _swap(checksum: str) -> None:
        conn = await asyncpg.connect(cli_env["DATABASE_URL"])
        try:
            await conn.execute(
                "update meta.module_migrations set checksum = $1"
                " where module = 'crm' and filename = $2",
                checksum,
                first_file.name,
            )
        finally:
            await conn.close()

    asyncio.run(_swap(fake_digest))
    try:
        result = runner.invoke(app, ["modules", "install", "crm"], env=cli_env)
        assert result.exit_code != 0, result.output
        body = result.output or ""
        assert "crm" in body
        assert first_file.name in body
        assert fake_digest in body
        assert real_digest in body
    finally:
        asyncio.run(_swap(real_digest))

    healed = runner.invoke(app, ["modules", "install", "crm"], env=cli_env)
    assert healed.exit_code == 0, healed.output


def test_upgrade_hooks_run_with_module_services(
    admin_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Issue #348: ``erp modules upgrade`` builds the service registry before ``on_upgrade``."""
    from erp_cli import modules as modules_cli

    calls: list[str] = []

    async def record() -> None:
        calls.append("registered")

    monkeypatch.setattr(modules_cli, "register_module_services", record)
    asyncio.run(modules_cli._run_upgrade_hooks(admin_dsn, [], {}, repo_root()))
    assert calls == ["registered"]
