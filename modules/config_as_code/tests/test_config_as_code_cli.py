"""Config as code operator path: export, diff, apply round-trips (issues #106, #224).

Owned by the optional ``config_as_code`` module (the ``erp config`` group
resolves through the ``erp.cli`` entry-point group): every test seeds its
own tenant (slug ``cfgcli-<hex>``) and deletes it afterwards. Nothing here
resets the database or touches containers.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import asyncpg
import pytest
import yaml
from erp_cli.cli import app
from erp_core.data import insert
from erp_core.tables import TENANT
from typer.testing import CliRunner

pytestmark = pytest.mark.db


def _slug() -> str:
    return f"cfgcli-{uuid.uuid4().hex[:10]}"


@pytest.fixture
def tenant_slug(admin_dsn: str) -> Iterator[str]:
    slug = _slug()
    tenant_id = uuid.uuid4()
    asyncio.run(_create_tenant(admin_dsn, tenant_id, slug))
    try:
        yield slug
    finally:
        asyncio.run(_delete_tenant(admin_dsn, tenant_id))


async def _create_tenant(dsn: str, tenant_id: uuid.UUID, slug: str) -> None:
    conn = await asyncpg.connect(dsn)
    try:
        # Through the write layer, like the platform: the kernel hook seeds
        # the standard roles the export lists.
        await insert(conn, TENANT, {"id": tenant_id, "name": f"CFGCLI {slug}", "slug": slug})
    finally:
        await conn.close()


async def _delete_tenant(dsn: str, tenant_id: uuid.UUID) -> None:
    conn = await asyncpg.connect(dsn)
    try:
        await conn.execute("DELETE FROM audit.change_log WHERE tenant_id = $1", tenant_id)
        await conn.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
    finally:
        await conn.close()


def _invoke(runner: CliRunner, cli_env: dict[str, str], *args: str, tmp: Path | None = None) -> Any:
    env = dict(cli_env)
    return runner.invoke(app, list(args), env=env)


def test_export_diff_apply_round_trip(
    runner: CliRunner,
    clean: Any,
    cli_env: dict[str, str],
    tenant_slug: str,
    tmp_path: Path,
) -> None:
    target = tmp_path / "export"
    exported = _invoke(
        runner, cli_env, "config", "export", "--tenant", tenant_slug, "--dir", str(target)
    )
    assert exported.exit_code == 0, exported.output
    assert (target / "config.yaml").is_file()
    assert (target / "roles.yaml").is_file()

    diffed = _invoke(
        runner, cli_env, "config", "diff", "--tenant", tenant_slug, "--dir", str(target)
    )
    assert diffed.exit_code == 0, diffed.output
    assert "no changes" in clean(diffed.output)

    # Add a role to the export: diff reports one CREATE, apply runs it.
    roles_file = target / "roles.yaml"
    roles = yaml.safe_load(roles_file.read_text())
    roles.append(
        {
            "identifier": "CliRole",
            "fingerprint": None,
            "data": {"name": "CliRole", "description": "CLI added"},
        }
    )
    roles_file.write_text(yaml.safe_dump(roles, sort_keys=True))
    diffed = _invoke(
        runner, cli_env, "config", "diff", "--tenant", tenant_slug, "--dir", str(target)
    )
    assert diffed.exit_code == 0, diffed.output
    assert "CREATE roles:CliRole" in clean(diffed.output)

    applied = _invoke(
        runner, cli_env, "config", "apply", "--tenant", tenant_slug, "--dir", str(target)
    )
    assert applied.exit_code == 0, applied.output
    assert "already up to date" not in clean(applied.output)

    again = _invoke(
        runner, cli_env, "config", "diff", "--tenant", tenant_slug, "--dir", str(target)
    )
    assert again.exit_code == 0, again.output
    assert "no changes" in clean(again.output)

    dried = _invoke(
        runner,
        cli_env,
        "config",
        "apply",
        "--tenant",
        tenant_slug,
        "--dir",
        str(target),
        "--dry-run",
    )
    assert dried.exit_code == 0, dried.output
    assert "no changes" in clean(dried.output)


def test_apply_unknown_tenant_fails(
    runner: CliRunner, clean: Any, cli_env: dict[str, str], tmp_path: Path
) -> None:
    (tmp_path / "config.yaml").write_text(
        yaml.safe_dump({"format_version": 1, "kinds": {}}, sort_keys=True)
    )
    result = _invoke(
        runner, cli_env, "config", "diff", "--tenant", "no-such-tenant", "--dir", str(tmp_path)
    )
    assert result.exit_code != 0
    assert "unknown tenant" in clean(result.output)


def test_unresolvable_secret_blocks_apply(
    runner: CliRunner,
    clean: Any,
    cli_env: dict[str, str],
    tenant_slug: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from cryptography.fernet import Fernet

    monkeypatch.setenv("JUSTERP_WEBHOOK_SECRET_KEY", Fernet.generate_key().decode())
    monkeypatch.delenv("WEBHOOK_SECRET_WH_CLI", raising=False)
    target = tmp_path / "export"
    exported = _invoke(
        runner, cli_env, "config", "export", "--tenant", tenant_slug, "--dir", str(target)
    )
    assert exported.exit_code == 0, exported.output
    _write_a_webhook(target)
    applied = _invoke(
        runner, cli_env, "config", "apply", "--tenant", tenant_slug, "--dir", str(target)
    )
    assert applied.exit_code == 1
    # The variable name is reported so the operator knows what to set;
    # the plan still prints the (non-secret) subscription name.
    assert "WEBHOOK_SECRET_WH_CLI" in clean(applied.output)


def test_a_server_without_the_webhooks_key_ends_the_apply_with_a_sentence(
    runner: CliRunner,
    clean: Any,
    cli_env: dict[str, str],
    tenant_slug: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from erp_webhooks.config import get_webhook_settings

    monkeypatch.delenv("JUSTERP_WEBHOOK_SECRET_KEY", raising=False)
    monkeypatch.setenv("WEBHOOK_SECRET_WH_CLI", "a signing secret of the test")
    get_webhook_settings.cache_clear()
    target = tmp_path / "export"
    options = ("--tenant", tenant_slug, "--dir", str(target))
    exported = _invoke(runner, cli_env, "config", "export", *options)
    assert exported.exit_code == 0, exported.output
    _write_a_webhook(target)
    try:
        applied = _invoke(runner, cli_env, "config", "apply", *options)
    finally:
        get_webhook_settings.cache_clear()
    assert applied.exit_code == 1
    assert isinstance(applied.exception, SystemExit), "it ends with a traceback"
    assert "JUSTERP_WEBHOOK_SECRET_KEY is not set" in clean(applied.output)
    assert "a signing secret of the test" not in applied.output


def _write_a_webhook(target: Path) -> None:
    webhooks = [
        {
            "identifier": "WH-CLI",
            "fingerprint": None,
            "data": {
                "name": "WH-CLI",
                "title": "CLI hook",
                "target_url": "https://hooks.example.com/cli",
                "event_types": ["core.Company.created"],
                "active": True,
                "secret_ref": "env:WEBHOOK_SECRET_WH_CLI",
            },
        }
    ]
    (target / "webhooks.yaml").write_text(yaml.safe_dump(webhooks, sort_keys=True))
