"""Command wiring tests: help text and argument validation (no database needed)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

import pytest
import typer
from erp_cli import tenant
from erp_cli.cli import app
from erp_cli.tenant import _enable_plan
from erp_core.db import CommitOutcomeUnknownError
from erp_core.modules.manifest import ModuleManifest
from typer.testing import CliRunner


def _manifests() -> dict[str, ModuleManifest]:
    return {
        "crm": ModuleManifest(name="crm", version="0.1.0"),
        "bridge": ModuleManifest(
            name="bridge",
            version="0.1.0",
            auto_install=("crm",),
        ),
    }


def test_help_lists_commands(runner: CliRunner, clean: Callable[[str | None], str]) -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0, clean(result.output)
    for command in ("modules", "tenant", "metadata", "dev", "build", "version"):
        assert command in clean(result.output)
    # Optional modules contribute groups through the `erp.cli` entry points
    # (issue #224): `config` is present exactly when config_as_code is
    # installed in this environment.
    from importlib.metadata import entry_points

    names = {entry_point.name for entry_point in entry_points(group="erp.cli")}
    if "config" in names:
        assert "config" in clean(result.output)


def test_minimal_cli_has_no_config_group(
    runner: CliRunner, clean: Callable[[str | None], str]
) -> None:
    """A minimal build (no contributed groups) has no `config` group (issue #224)."""
    from erp_cli.cli import build_cli

    result = runner.invoke(build_cli({}), ["--help"])
    assert result.exit_code == 0, clean(result.output)
    assert "config" not in clean(result.output)
    for command in ("modules", "tenant", "metadata", "dev", "build", "version"):
        assert command in clean(result.output)


def test_modules_list_without_database(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch, clean: Callable[[str | None], str]
) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    result = runner.invoke(app, ["modules", "list"])
    assert result.exit_code == 0, clean(result.output)
    assert "crm" in clean(result.output)
    assert "core" not in clean(result.output)


def test_modules_list_warns_on_unreachable_database(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch, clean: Callable[[str | None], str]
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:59999/postgres")
    result = runner.invoke(app, ["modules", "list"])
    assert result.exit_code == 0, clean(result.output)
    assert "warning" in clean(result.output)
    assert "crm" in clean(result.output)


def test_modules_install_needs_target(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch, clean: Callable[[str | None], str]
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://dummy/dummy")
    result = runner.invoke(app, ["modules", "install"])
    assert result.exit_code != 0
    assert "MODULE" in clean(result.output)


def test_modules_install_rejects_bad_name(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch, clean: Callable[[str | None], str]
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://dummy/dummy")
    result = runner.invoke(app, ["modules", "install", "Bad-Name!"])
    assert result.exit_code != 0
    assert "invalid module name" in clean(result.output)


def test_modules_install_rejects_unknown(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch, clean: Callable[[str | None], str]
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://dummy/dummy")
    result = runner.invoke(app, ["modules", "install", "ghostmod"])
    assert result.exit_code != 0
    assert "unknown module" in clean(result.output)


def test_modules_install_rejects_name_and_all(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch, clean: Callable[[str | None], str]
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://dummy/dummy")
    result = runner.invoke(app, ["modules", "install", "crm", "--all"])
    assert result.exit_code != 0
    assert "not both" in clean(result.output)


def test_modules_upgrade_needs_target(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch, clean: Callable[[str | None], str]
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://dummy/dummy")
    result = runner.invoke(app, ["modules", "upgrade"])
    assert result.exit_code != 0
    assert "MODULE" in clean(result.output)


def test_modules_install_uses_repo_root(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    clean: Callable[[str | None], str],
) -> None:
    """``--repo-root`` redirects module discovery outside the checkout (issue #42)."""
    monkeypatch.setenv("DATABASE_URL", "postgresql://dummy/dummy")
    other = tmp_path / "other"
    (other / "modules" / "smod" / "migrations").mkdir(parents=True)
    (other / "modules" / "smod" / "module.yaml").write_text(
        "name: smod\ntitle: Scratch\nversion: 0.1.0\ndepends: []\n"
    )
    (other / "modules" / "smod" / "migrations" / "0001_init.sql").write_text("select 1;\n")
    result = runner.invoke(app, ["modules", "install", "smod", "--repo-root", str(other)])
    assert result.exit_code != 0  # dummy database is unreachable ...
    assert "unknown module" not in clean(result.output)  # ... but discovery passed


def test_modules_repo_root_rejects_missing_modules_dir(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    clean: Callable[[str | None], str],
) -> None:
    """``--repo-root`` without ``modules/`` fails with a readable error."""
    monkeypatch.setenv("DATABASE_URL", "postgresql://dummy/dummy")
    result = runner.invoke(app, ["modules", "upgrade", "--all", "--repo-root", str(tmp_path)])
    assert result.exit_code != 0
    assert "no modules/ under --repo-root" in clean(result.output)


def test_modules_repo_root_envvar(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    clean: Callable[[str | None], str],
) -> None:
    """``$JUSTERP_REPO_ROOT`` is honored when ``--repo-root`` is absent."""
    monkeypatch.setenv("DATABASE_URL", "postgresql://dummy/dummy")
    monkeypatch.setenv("JUSTERP_REPO_ROOT", str(tmp_path))
    result = runner.invoke(app, ["modules", "upgrade", "--all"])
    assert result.exit_code != 0
    assert "no modules/ under --repo-root" in clean(result.output)


def test_tenant_create_rejects_bad_slug(
    runner: CliRunner, clean: Callable[[str | None], str]
) -> None:
    result = runner.invoke(app, ["tenant", "create", "X", "--admin-email", "a@example.com"])
    assert result.exit_code != 0
    assert "invalid tenant slug" in clean(result.output)


@pytest.mark.parametrize(
    ("failure", "account_deleted"),
    [(CommitOutcomeUnknownError("lost"), False), (RuntimeError("refused"), True)],
)
def test_tenant_create_keeps_the_account_of_a_tenant_that_may_exist(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    failure: Exception,
    *,
    account_deleted: bool,
) -> None:
    async def _preflight(*_: object) -> tuple[None, str, set[str]]:
        return None, "", {"crm"}

    async def _rows(*_: object) -> None:
        raise failure

    deleted: list[str] = []
    user_id = str(uuid4())
    monkeypatch.setattr(tenant, "_create_preflight", _preflight)
    monkeypatch.setattr(tenant, "_enable_plan", lambda *_: ["crm"])
    monkeypatch.setattr(tenant, "_auth_settings", lambda *_: ("http://127.0.0.1:1", "key"))
    monkeypatch.setattr(tenant, "_create_auth_user", lambda *_: user_id)
    monkeypatch.setattr(tenant, "_create_tenant_rows", _rows)
    monkeypatch.setattr(tenant, "_delete_auth_user", lambda _url, _key, user: deleted.append(user))
    result = runner.invoke(
        app,
        ["tenant", "create", "demo", "--admin-email", "a@example.com"],
        env={"DATABASE_URL": "postgresql://unused"},
    )
    assert result.exit_code != 0
    assert deleted == ([user_id] if account_deleted else [])


def test_tenant_create_refuses_remote(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch, clean: Callable[[str | None], str]
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://dummy/dummy")
    monkeypatch.setenv("AUTH_INTERNAL_URL", "https://example.invalid")
    monkeypatch.setenv("AUTH_INTERNAL_SECRET", "dummy")
    result = runner.invoke(app, ["tenant", "create", "demo", "--admin-email", "a@example.com"])
    assert result.exit_code != 0
    assert "non-local" in clean(result.output)
    assert "--allow-remote" in clean(result.output)


def test_dev_help_lists_services(runner: CliRunner, clean: Callable[[str | None], str]) -> None:
    result = runner.invoke(app, ["dev", "--help"])
    assert result.exit_code == 0, clean(result.output)
    assert "--no-api" in clean(result.output)
    assert "--api-port" in clean(result.output)


def test_dev_rejects_all_disabled(runner: CliRunner, clean: Callable[[str | None], str]) -> None:
    result = runner.invoke(app, ["dev", "--no-api", "--no-worker", "--no-web"])
    assert result.exit_code != 0
    assert "nothing to run" in clean(result.output)


def test_dev_web_binds_loopback_ipv4(
    runner: CliRunner, clean: Callable[[str | None], str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import erp_cli.dev as dev_module

    seen: list[tuple[str, list[str], object]] = []

    async def fake_run_services(services: list[tuple[str, list[str], object]]) -> int:
        seen.extend(services)
        return 0

    monkeypatch.setattr(dev_module, "_run_services", fake_run_services)
    result = runner.invoke(app, ["dev", "--no-api", "--no-worker"])
    assert result.exit_code == 0, clean(result.output)
    web = [command for name, command, _ in seen if name == "web"]
    assert len(web) == 1
    host_index = web[0].index("--host")
    assert web[0][host_index + 1] == "127.0.0.1"
    # No `--` separator: vite treats everything after it as positional and
    # would silently ignore --host/--port (binding ::1 only).
    assert "--" not in web[0]
    assert "http://127.0.0.1:5173" in clean(result.output)


def test_metadata_compile_help(runner: CliRunner, clean: Callable[[str | None], str]) -> None:
    result = runner.invoke(app, ["metadata", "compile", "--help"])
    assert result.exit_code == 0, clean(result.output)
    assert "--check" in clean(result.output)


def test_enable_plan_orders_deps_and_bridges() -> None:
    plan = _enable_plan(["crm"], _manifests(), {"crm", "bridge"})
    assert set(plan) == {"crm", "bridge"}


def test_enable_plan_refuses_not_installed() -> None:
    with pytest.raises(typer.BadParameter, match="not installed"):
        _enable_plan(["crm"], _manifests(), {"crm"})


def test_enable_plan_refuses_unknown_module() -> None:
    with pytest.raises(typer.BadParameter, match="unknown module"):
        _enable_plan(["ghostmod"], _manifests(), {"crm"})


def test_main_reports_missing_database_url(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """``erp`` without a database URL is a usage error, not a traceback."""
    from erp_cli.cli import main

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr("sys.argv", ["erp", "db", "status"])
    with pytest.raises(SystemExit) as exited:
        main()
    assert exited.value.code == 2
    assert "set DATABASE_URL or pass --database-url" in capsys.readouterr().err
