"""``erp db migrate``/``status``/``reset`` against scratch databases.

Every test creates its own ``erp_db_<hex>`` database next to the one
``DATABASE_URL`` names and drops it afterwards; the shared database is
never migrated, reset or otherwise touched here.
"""

from __future__ import annotations

import asyncio
import re
import uuid
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import asyncpg
import pytest
from erp_cli.cli import app
from erp_cli.db import PlatformMigrationError, apply_platform_migrations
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


@pytest.fixture
def scratch_url(admin_dsn: str) -> Iterator[str]:
    """A fresh empty database on the same instance, dropped afterwards."""
    name = f"erp_db_{uuid.uuid4().hex[:12]}"
    asyncio.run(_admin(admin_dsn, f'create database "{name}"'))
    try:
        yield _with_database(admin_dsn, name)
    finally:
        asyncio.run(_admin(admin_dsn, f'drop database if exists "{name}" with (force)'))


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
    assert "applied 0001_platform.sql" in first.output

    again = runner.invoke(app, ["db", "migrate"], env=env)
    assert again.exit_code == 0, again.output
    assert "platform: up to date" in again.output

    status = runner.invoke(app, ["db", "status"], env=env)
    assert status.exit_code == 0, status.output
    assert "applied  0001_platform.sql" in status.output
    assert " 0 pending, 0 changed, 0 missing" in status.output

    claims = asyncio.run(_fetch(scratch_url, "select to_regprocedure('core.token_claims(uuid)')"))
    assert claims[0][0] is not None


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
