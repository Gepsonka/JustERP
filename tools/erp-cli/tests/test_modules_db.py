"""Modules install/upgrade against the shared local DB (idempotent, no resets)."""

from __future__ import annotations

import pytest
from erp_cli.cli import app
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
    assert "core" in body and "crm" in body


def test_upgrade_rejects_unknown_module(
    runner: CliRunner, cli_env: dict[str, str], installed: list[str]
) -> None:
    result = runner.invoke(app, ["modules", "upgrade", "ghostmod"], env=cli_env)
    assert result.exit_code != 0
    assert "unknown module" in result.output
