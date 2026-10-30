"""Command wiring tests: help text and argument validation (no database needed)."""

from __future__ import annotations

import pytest
import typer
from erp_cli.cli import app
from erp_cli.tenant import _enable_plan
from erp_core.modules.manifest import ModuleManifest
from typer.testing import CliRunner


def _manifests() -> dict[str, ModuleManifest]:
    return {
        "core": ModuleManifest(name="core", version="0.1.0"),
        "crm": ModuleManifest(name="crm", version="0.1.0", depends=("core>=0.1",)),
        "bridge": ModuleManifest(
            name="bridge",
            version="0.1.0",
            depends=("core>=0.1",),
            auto_install=("crm",),
        ),
    }


def test_help_lists_commands(runner: CliRunner) -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0, result.output
    for command in ("modules", "tenant", "metadata", "dev", "version"):
        assert command in result.output


def test_modules_list_without_database(runner: CliRunner, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    result = runner.invoke(app, ["modules", "list"])
    assert result.exit_code == 0, result.output
    assert "core" in result.output and "crm" in result.output


def test_modules_list_warns_on_unreachable_database(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:59999/postgres")
    result = runner.invoke(app, ["modules", "list"])
    assert result.exit_code == 0, result.output
    assert "warning" in result.output
    assert "core" in result.output


def test_modules_install_needs_target(runner: CliRunner, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://dummy/dummy")
    result = runner.invoke(app, ["modules", "install"])
    assert result.exit_code != 0
    assert "MODULE" in result.output


def test_modules_install_rejects_bad_name(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://dummy/dummy")
    result = runner.invoke(app, ["modules", "install", "Bad-Name!"])
    assert result.exit_code != 0
    assert "invalid module name" in result.output


def test_modules_install_rejects_unknown(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://dummy/dummy")
    result = runner.invoke(app, ["modules", "install", "ghostmod"])
    assert result.exit_code != 0
    assert "unknown module" in result.output


def test_modules_install_rejects_name_and_all(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://dummy/dummy")
    result = runner.invoke(app, ["modules", "install", "core", "--all"])
    assert result.exit_code != 0
    assert "not both" in result.output


def test_modules_upgrade_needs_target(runner: CliRunner, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://dummy/dummy")
    result = runner.invoke(app, ["modules", "upgrade"])
    assert result.exit_code != 0
    assert "MODULE" in result.output


def test_tenant_create_rejects_bad_slug(runner: CliRunner) -> None:
    result = runner.invoke(app, ["tenant", "create", "X", "--admin-email", "a@example.com"])
    assert result.exit_code != 0
    assert "invalid tenant slug" in result.output


def test_tenant_create_refuses_remote(runner: CliRunner, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://dummy/dummy")
    monkeypatch.setenv("SUPABASE_URL", "https://example.invalid")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "dummy")
    result = runner.invoke(app, ["tenant", "create", "demo", "--admin-email", "a@example.com"])
    assert result.exit_code != 0
    assert "non-local" in result.output and "--allow-remote" in result.output


def test_dev_help_lists_services(runner: CliRunner) -> None:
    result = runner.invoke(app, ["dev", "--help"])
    assert result.exit_code == 0, result.output
    assert "--no-api" in result.output and "--api-port" in result.output


def test_dev_rejects_all_disabled(runner: CliRunner) -> None:
    result = runner.invoke(app, ["dev", "--no-api", "--no-worker", "--no-web"])
    assert result.exit_code != 0
    assert "nothing to run" in result.output


def test_metadata_compile_help(runner: CliRunner) -> None:
    result = runner.invoke(app, ["metadata", "compile", "--help"])
    assert result.exit_code == 0, result.output
    assert "--check" in result.output


def test_enable_plan_orders_deps_and_bridges() -> None:
    plan = _enable_plan(["crm"], _manifests(), {"core", "crm", "bridge"})
    assert set(plan) == {"core", "crm", "bridge"}
    # core is the dependency of everything else, so it comes first.
    assert plan[0] == "core"


def test_enable_plan_refuses_not_installed() -> None:
    with pytest.raises(typer.BadParameter, match="not installed"):
        _enable_plan(["crm"], _manifests(), {"crm"})


def test_enable_plan_refuses_unknown_module() -> None:
    with pytest.raises(typer.BadParameter, match="unknown module"):
        _enable_plan(["ghostmod"], _manifests(), {"core", "crm"})
