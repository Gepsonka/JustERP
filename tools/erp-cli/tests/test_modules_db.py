"""Modules install/upgrade against the shared local DB (idempotent, no resets)."""

from __future__ import annotations

import asyncio
import hashlib
import re
import shutil
from pathlib import Path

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


_BASE = {
    "module.yaml": "name: mtest_base\ntitle: Base\nversion: 1.0.0\n",
    "metadata/entities/thing.yaml": (
        "entity: Thing\nmodule: mtest_base\ntable: mtest_base.thing\nlabel: Thing\nfields: []\n"
    ),
    "migrations/0001_init.sql": "CREATE SCHEMA mtest_base;\n",
}
_BAD_PATCH = (
    "target: mtest_base.Thing\nadd_fields:\n  - { name: points, type: int, required: true }\n"
)
_BAD_MANIFEST = "name: mtest_bad\ntitle: Bad\nversion: 1.0.0\ndepends: [mtest_base]\n"
_BAD_LINK = (
    "entity: Note\nmodule: mtest_bad\ntable: mtest_bad.note\nlabel: Note\n"
    "fields:\n  - { name: ref, type: link, target: elsewhere.Thing }\n"
)


@pytest.mark.parametrize(
    ("bad", "message"),
    [
        (("metadata/patches/thing.yaml", _BAD_PATCH), "must be nullable or have a default"),
        (
            ("metadata/entities/note.yaml", _BAD_LINK),
            "mtest_bad.Note.ref: links to 'elsewhere.Thing'",
        ),
        # Packaged without its definitions (issue #621).
        (
            ("module.yaml", _BAD_MANIFEST + "provides:\n  entities: [Note]\n"),
            "its module.yaml names mtest_bad.Note, but the module does not define them",
        ),
    ],
)
def test_install_checks_the_definitions_before_the_first_migration(
    runner: CliRunner,
    cli_env: dict[str, str],
    tmp_path: Path,
    bad: tuple[str, str],
    message: str,
) -> None:
    files = {f"mtest_base/{name}": content for name, content in _BASE.items()}
    files |= {
        "mtest_bad/module.yaml": _BAD_MANIFEST,
        "mtest_bad/migrations/0001_init.sql": "SELECT 1;\n",
        f"mtest_bad/{bad[0]}": bad[1],
    }
    shutil.copytree(repo_root() / "schemas", tmp_path / "schemas")
    for name, content in files.items():
        path = tmp_path / "modules" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)

    async def migrated() -> list[str]:
        """The modules that got a migration, which are removed again."""
        names = ["mtest_base", "mtest_bad"]
        conn = await asyncpg.connect(cli_env["DATABASE_URL"])
        try:
            rows = await conn.fetch(
                "DELETE FROM meta.module_migrations WHERE module = ANY($1) RETURNING module", names
            )
            await conn.execute("DELETE FROM meta.field WHERE module = ANY($1)", names)
            await conn.execute("DELETE FROM meta.entity WHERE module = ANY($1)", names)
            await conn.execute("DELETE FROM meta.installed_module WHERE name = ANY($1)", names)
            await conn.execute("DROP SCHEMA IF EXISTS mtest_base CASCADE")
            return [str(row["module"]) for row in rows]
        finally:
            await conn.close()

    result = runner.invoke(
        app, ["modules", "install", "mtest_bad", "--repo-root", str(tmp_path)], env=cli_env
    )
    assert asyncio.run(migrated()) == []
    assert result.exit_code == 2, result.output
    assert message in " ".join(re.sub(r"[\u2500-\u257f]", "", result.output).split())
