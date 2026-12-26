"""``erp db migrate``/``status``/``reset`` against scratch databases.

Every test creates its own ``erp_db_<hex>`` database next to the one
``DATABASE_URL`` names and drops it (and the ``erp_db_<hex>_identity``
database the CLI creates next to it, issue #362) afterwards; the shared
database is never migrated, reset or otherwise touched here.
"""

from __future__ import annotations

import asyncio
import re
import uuid
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import asyncpg
import erp_cli.db as db_module
import pytest
from erp_cli.cli import app
from erp_cli.db import PlatformMigrationError, apply_platform_migrations, ensure_database
from typer.testing import CliRunner

pytestmark = pytest.mark.db


def _with_database(url: str, database: str) -> str:
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, f"/{database}", parts.query, parts.fragment))


async def _admin(admin_dsn: str, statement: str) -> None:
    conn = await asyncpg.connect(_with_database(admin_dsn, "postgres"))
    try:
        await conn.execute(statement)
    finally:
        await conn.close()


@pytest.fixture(autouse=True)
def _no_identity_override(monkeypatch: pytest.MonkeyPatch) -> None:
    """A developer's own ``IDENTITY_DATABASE_URL`` must never reach migrate or reset here."""
    monkeypatch.delenv("IDENTITY_DATABASE_URL", raising=False)


@pytest.fixture
def scratch_url(admin_dsn: str) -> Iterator[str]:
    """A fresh empty database on the same instance, dropped afterwards."""
    name = f"erp_db_{uuid.uuid4().hex[:12]}"
    asyncio.run(_admin(admin_dsn, f'create database "{name}"'))
    try:
        yield _with_database(admin_dsn, name)
    finally:
        asyncio.run(_admin(admin_dsn, f'drop database if exists "{name}" with (force)'))
        for suffix in ("_identity", "_signin"):
            asyncio.run(_admin(admin_dsn, f'drop database if exists "{name}{suffix}" with (force)'))


async def _apply(url: str, directory: Path) -> list[str]:
    conn = await asyncpg.connect(url)
    try:
        return (await apply_platform_migrations(conn, directory)).applied
    finally:
        await conn.close()


async def _fetch(url: str, query: str) -> list[asyncpg.Record]:
    conn = await asyncpg.connect(url)
    try:
        return list(await conn.fetch(query))
    finally:
        await conn.close()


def _localhost_alias(url: str) -> str:
    """The same database through ``localhost`` instead of ``127.0.0.1``."""
    parts = urlsplit(url)
    if parts.hostname != "127.0.0.1":
        pytest.skip("the test database is not on 127.0.0.1")
    return urlunsplit(parts._replace(netloc=parts.netloc.replace("127.0.0.1", "localhost")))


async def _database_exists(url: str) -> bool:
    try:
        conn = await asyncpg.connect(url)
    except asyncpg.InvalidCatalogNameError:
        return False
    await conn.close()
    return True


def _tiny(tmp_path: Path) -> Path:
    directory = tmp_path / "migrations"
    directory.mkdir()
    (directory / "0001_create.sql").write_text("create table t (id int primary key);")
    (directory / "0002_seed.sql").write_text("insert into t values (1);")
    return directory


def test_migrate_applies_in_order_and_tracks_each_file(scratch_url: str, tmp_path: Path) -> None:
    directory = _tiny(tmp_path)

    assert asyncio.run(_apply(scratch_url, directory)) == ["0001_create.sql", "0002_seed.sql"]
    assert asyncio.run(_apply(scratch_url, directory)) == []

    rows = asyncio.run(
        _fetch(
            scratch_url,
            "select version, name, checksum, applied_at"
            " from migrations.platform_migrations order by version",
        )
    )
    assert [(row["version"], row["name"]) for row in rows] == [("0001", "create"), ("0002", "seed")]
    assert all(len(row["checksum"]) == 64 and row["applied_at"] for row in rows)
    assert [row["id"] for row in asyncio.run(_fetch(scratch_url, "select id from t"))] == [1]


def test_tracking_table_has_no_public_grants(scratch_url: str, tmp_path: Path) -> None:
    asyncio.run(_apply(scratch_url, _tiny(tmp_path)))

    rows = asyncio.run(
        _fetch(
            scratch_url,
            "select has_table_privilege('public', 'migrations.platform_migrations', 'select')"
            " as can_read, has_schema_privilege('public', 'migrations', 'usage') as can_use",
        )
    )
    assert (rows[0]["can_read"], rows[0]["can_use"]) == (False, False)


def test_a_changed_file_stops_the_run_before_anything_new(scratch_url: str, tmp_path: Path) -> None:
    directory = _tiny(tmp_path)
    asyncio.run(_apply(scratch_url, directory))
    (directory / "0001_create.sql").write_text("create table t (id bigint primary key);")
    (directory / "0003_more.sql").write_text("insert into t values (3);")

    with pytest.raises(PlatformMigrationError, match=re.escape("0001_create.sql' was modified")):
        asyncio.run(_apply(scratch_url, directory))

    assert len(asyncio.run(_fetch(scratch_url, "select 1 from t"))) == 1


def test_a_failing_migration_rolls_back_with_its_tracking_row(
    scratch_url: str, tmp_path: Path
) -> None:
    directory = _tiny(tmp_path)
    (directory / "0003_broken.sql").write_text(
        "insert into t values (2); select * from no_such_table;"
    )

    with pytest.raises(PlatformMigrationError, match=re.escape("0003_broken.sql' failed")):
        asyncio.run(_apply(scratch_url, directory))

    versions = asyncio.run(
        _fetch(scratch_url, "select version from migrations.platform_migrations order by 1")
    )
    assert [row["version"] for row in versions] == ["0001", "0002"]
    assert [row["id"] for row in asyncio.run(_fetch(scratch_url, "select id from t"))] == [1]


def test_concurrent_migrators_apply_each_file_once(scratch_url: str, tmp_path: Path) -> None:
    directory = _tiny(tmp_path)

    async def _both() -> list[list[str]]:
        return list(
            await asyncio.gather(_apply(scratch_url, directory), _apply(scratch_url, directory))
        )

    results = asyncio.run(_both())

    assert sorted(len(applied) for applied in results) == [0, 2]
    assert len(asyncio.run(_fetch(scratch_url, "select 1 from t"))) == 1


def test_cli_migrates_the_platform_and_reports_status(runner: CliRunner, scratch_url: str) -> None:
    env = {"DATABASE_URL": scratch_url}

    first = runner.invoke(app, ["db", "migrate"], env=env)
    assert first.exit_code == 0, first.output
    assert "applied 0001_prerequisites.sql" in first.output

    again = runner.invoke(app, ["db", "migrate"], env=env)
    assert again.exit_code == 0, again.output
    assert "platform: up to date" in again.output

    status = runner.invoke(app, ["db", "status"], env=env)
    assert status.exit_code == 0, status.output
    assert "applied  0001_prerequisites.sql" in status.output
    assert " 0 pending, 0 changed, 0 missing" in status.output

    assert "identity: applied 1 of 1 migrations" in first.output
    assert "identity: up to date" in again.output


def test_cli_puts_identity_in_its_own_database(runner: CliRunner, scratch_url: str) -> None:
    """The sign-in service's tables live next to, not in, the main database (#362, ADR 0012)."""
    result = runner.invoke(app, ["db", "migrate"], env={"DATABASE_URL": scratch_url})
    assert result.exit_code == 0, result.output
    identity_url = f"{scratch_url}_identity"

    # The main database holds no identity schema and none of its functions.
    [main] = asyncio.run(
        _fetch(
            scratch_url,
            "select to_regnamespace('identity') as schema,"
            " to_regprocedure('core.token_claims(uuid)') as claims,"
            " has_schema_privilege('erp_auth', 'core', 'usage') as auth_core,"
            " has_database_privilege('erp_auth', current_database(), 'connect')"
            "   as auth_connect,"
            " has_database_privilege(current_user, current_database(), 'connect')"
            "   as app_connect",
        )
    )
    assert main["schema"] is None
    assert main["claims"] is None
    assert main["auth_core"] is False
    # The sign-in login cannot even open a session on the main database.
    assert main["auth_connect"] is False
    assert main["app_connect"] is True

    # The identity database holds the sidecar's tables, for erp_auth only.
    tables = asyncio.run(
        _fetch(
            identity_url,
            "select tablename from pg_tables where schemaname = 'identity' order by tablename",
        )
    )
    assert [row["tablename"] for row in tables] == [
        "account",
        "jwks",
        "rate_limit",
        "session",
        "user",
        "verification",
    ]
    [grants] = asyncio.run(
        _fetch(
            identity_url,
            "select"
            " has_table_privilege('erp_auth', 'identity.user', 'select,insert,update,delete')"
            "   as auth_rows,"
            " has_table_privilege('public', 'identity.user', 'select') as public_rows,"
            " has_database_privilege('erp_auth', current_database(), 'connect') as auth_connect,"
            " has_database_privilege('public', current_database(), 'connect') as public_connect,"
            " has_schema_privilege('erp_auth', 'identity', 'create') as auth_ddl",
        )
    )
    assert grants["auth_rows"] is True
    assert grants["public_rows"] is False
    assert grants["auth_connect"] is True
    assert grants["public_connect"] is False
    assert grants["auth_ddl"] is False


def test_cli_status_fails_on_a_changed_file(
    runner: CliRunner, scratch_url: str, tmp_path: Path
) -> None:
    directory = _tiny(tmp_path)
    asyncio.run(_apply(scratch_url, directory))
    (directory / "0002_seed.sql").write_text("insert into t values (2);")
    (directory / "0003_new.sql").write_text("select 1;")

    result = runner.invoke(
        app,
        ["db", "status", "--migrations-dir", str(directory)],
        env={"DATABASE_URL": scratch_url},
    )

    assert result.exit_code == 1
    assert "changed  0002_seed.sql" in result.output
    assert "pending  0003_new.sql" in result.output


def test_cli_reset_recreates_a_local_database(
    runner: CliRunner, scratch_url: str, tmp_path: Path
) -> None:
    directory = _tiny(tmp_path)
    asyncio.run(_apply(scratch_url, directory))
    asyncio.run(_fetch(scratch_url, "insert into t values (42) returning id"))

    result = runner.invoke(
        app,
        ["db", "reset", "--yes", "--migrations-dir", str(directory)],
        env={"DATABASE_URL": scratch_url},
    )

    assert result.exit_code == 0, result.output
    assert "recreated" in result.output
    assert [row["id"] for row in asyncio.run(_fetch(scratch_url, "select id from t"))] == [1]


def test_a_renamed_applied_file_stops_the_run(scratch_url: str, tmp_path: Path) -> None:
    directory = _tiny(tmp_path)
    asyncio.run(_apply(scratch_url, directory))
    (directory / "0002_seed.sql").rename(directory / "0002_renamed.sql")

    with pytest.raises(PlatformMigrationError, match=re.escape("was applied as 'seed'")):
        asyncio.run(_apply(scratch_url, directory))


def test_an_applied_file_missing_on_disk_only_warns(scratch_url: str, tmp_path: Path) -> None:
    directory = _tiny(tmp_path)
    asyncio.run(_apply(scratch_url, directory))
    (directory / "0002_seed.sql").unlink()
    (directory / "0003_more.sql").write_text("insert into t values (3);")

    async def _run() -> list[str]:
        conn = await asyncpg.connect(scratch_url)
        try:
            return (await apply_platform_migrations(conn, directory)).warnings
        finally:
            await conn.close()

    warnings = asyncio.run(_run())

    assert warnings == ["migration 0002_seed.sql is recorded as applied but missing on disk"]
    assert len(asyncio.run(_fetch(scratch_url, "select 1 from t"))) == 2


@pytest.mark.parametrize("how", ["option", "environment"])
def test_cli_migrates_the_identity_database_the_override_names(
    runner: CliRunner, scratch_url: str, tmp_path: Path, how: str
) -> None:
    identity_url = f"{scratch_url}_signin"
    args = ["db", "migrate", "--migrations-dir", str(_tiny(tmp_path))]
    env = {"DATABASE_URL": scratch_url}
    if how == "option":
        args += ["--identity-database-url", identity_url]
    else:
        env["IDENTITY_DATABASE_URL"] = identity_url

    result = runner.invoke(app, args, env=env)

    assert result.exit_code == 0, result.output
    assert f"identity: created database '{urlsplit(identity_url).path[1:]}'" in result.output
    tables = asyncio.run(
        _fetch(identity_url, "select tablename from pg_tables where schemaname = 'identity'")
    )
    assert {row["tablename"] for row in tables} >= {"user", "session"}
    assert not asyncio.run(_database_exists(f"{scratch_url}_identity"))


def test_cli_migrate_refuses_an_identity_url_naming_the_main_database(
    runner: CliRunner, scratch_url: str, tmp_path: Path
) -> None:
    result = runner.invoke(
        app,
        ["db", "migrate", "--migrations-dir", str(_tiny(tmp_path))],
        env={"DATABASE_URL": scratch_url, "IDENTITY_DATABASE_URL": _localhost_alias(scratch_url)},
    )

    assert result.exit_code == 1
    assert "names the main database" in result.output
    # Refused before the first step: nothing was migrated.
    [row] = asyncio.run(_fetch(scratch_url, "select to_regclass('public.t') as t"))
    assert row["t"] is None


def test_cli_migrate_refuses_an_identity_database_that_holds_the_kernel(
    runner: CliRunner, scratch_url: str, tmp_path: Path
) -> None:
    identity_url = f"{scratch_url}_signin"
    asyncio.run(ensure_database(identity_url))
    asyncio.run(_fetch(identity_url, "create schema core"))

    result = runner.invoke(
        app,
        ["db", "migrate", "--migrations-dir", str(_tiny(tmp_path))],
        env={"DATABASE_URL": scratch_url, "IDENTITY_DATABASE_URL": identity_url},
    )

    assert result.exit_code == 1
    assert "names the main database" in result.output


def test_cli_reset_refuses_an_identity_url_naming_the_main_database(
    runner: CliRunner, scratch_url: str, tmp_path: Path
) -> None:
    directory = _tiny(tmp_path)
    asyncio.run(_apply(scratch_url, directory))
    asyncio.run(_fetch(scratch_url, "insert into t values (42) returning id"))

    result = runner.invoke(
        app,
        ["db", "reset", "--yes", "--migrations-dir", str(directory)],
        env={"DATABASE_URL": scratch_url, "IDENTITY_DATABASE_URL": _localhost_alias(scratch_url)},
    )

    assert result.exit_code == 1
    assert "names the main database" in result.output
    assert sorted(row["id"] for row in asyncio.run(_fetch(scratch_url, "select id from t"))) == [
        1,
        42,
    ]


def test_cli_reset_clears_the_identity_database(
    runner: CliRunner, scratch_url: str, tmp_path: Path
) -> None:
    directory = _tiny(tmp_path)
    env = {"DATABASE_URL": scratch_url}
    assert (
        runner.invoke(app, ["db", "migrate", "--migrations-dir", str(directory)], env=env).exit_code
        == 0
    )
    identity_url = f"{scratch_url}_identity"
    asyncio.run(_fetch(identity_url, "create table public.reset_marker (id int)"))

    result = runner.invoke(
        app, ["db", "reset", "--yes", "--migrations-dir", str(directory)], env=env
    )

    assert result.exit_code == 0, result.output
    assert f"database '{urlsplit(identity_url).path[1:]}' recreated" in result.output
    [row] = asyncio.run(
        _fetch(
            identity_url,
            "select to_regclass('public.reset_marker') as marker,"
            " to_regclass('identity.user') as users",
        )
    )
    assert row["marker"] is None
    assert row["users"] is not None


def test_ensure_database_uses_an_existing_database_without_the_maintenance_one(
    scratch_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _no_maintenance(url: str, database: str) -> str:
        raise AssertionError(f"connected to the maintenance database {database!r}")

    monkeypatch.setattr(db_module, "with_database", _no_maintenance)

    assert asyncio.run(ensure_database(scratch_url)) is False
