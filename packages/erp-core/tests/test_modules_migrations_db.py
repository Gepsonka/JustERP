"""Runner behavior against the shared local DB (issue #19, ARCHITECTURE.md §9.5).

Uses unique scratch module names and ``tmp_path`` migration dirs, so tests
never touch real modules and never reset the shared database. Every test
deletes its own ``meta.module_migrations`` rows afterwards.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import asyncpg
import pytest
import pytest_asyncio
from erp_core.modules.migrations import (
    MigrationChecksumError,
    apply_module_migrations,
    sha256_bytes,
    verify_module_migrations,
)

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)

pytestmark = pytest.mark.db


async def _connect() -> asyncpg.Connection:
    try:
        return await asyncpg.connect(ADMIN_DSN)
    except (OSError, asyncpg.PostgresError) as exc:
        pytest.skip(f"no live database: {exc}")


@pytest_asyncio.fixture
async def conn() -> AsyncIterator[asyncpg.Connection]:
    connection = await _connect()
    try:
        yield connection
    finally:
        await connection.close()


def _module() -> str:
    return f"t19_{uuid.uuid4().hex[:12]}"


async def _cleanup(connection: asyncpg.Connection, module: str) -> None:
    await connection.execute("delete from meta.module_migrations where module = $1", module)


def _write(migrations_dir: Path, name: str, sql: str = "select 1;\n") -> Path:
    target = migrations_dir.joinpath(name)
    target.write_text(sql, encoding="utf-8")
    return target


async def test_rerun_is_noop(conn: asyncpg.Connection, tmp_path: Path) -> None:
    module = _module()
    try:
        _write(tmp_path, "0001_init.sql")
        first = await apply_module_migrations(conn, module, tmp_path)
        assert first.applied == ("0001_init.sql",)
        assert first.warnings == ()
        assert first.total_files == 1

        second = await apply_module_migrations(conn, module, tmp_path)
        assert second.applied == ()
        assert second.warnings == ()
        applied_count = await conn.fetchval(
            "select count(*) from meta.module_migrations where module = $1", module
        )
        assert applied_count == 1
    finally:
        await _cleanup(conn, module)


async def test_new_files_apply_in_filename_order(conn: asyncpg.Connection, tmp_path: Path) -> None:
    module = _module()
    try:
        _write(tmp_path, "0002_second.sql")
        _write(tmp_path, "0001_first.sql")
        result = await apply_module_migrations(conn, module, tmp_path)
        assert result.applied == ("0001_first.sql", "0002_second.sql")
        rows = await conn.fetch(
            "select filename, checksum from meta.module_migrations"
            " where module = $1 order by applied_at, filename",
            module,
        )
        assert [str(r["filename"]) for r in rows] == [
            "0001_first.sql",
            "0002_second.sql",
        ]
        for row in rows:
            expected = sha256_bytes((tmp_path / str(row["filename"])).read_bytes())
            assert str(row["checksum"]) == expected
    finally:
        await _cleanup(conn, module)


async def test_tampered_file_fails_before_applying_anything(
    conn: asyncpg.Connection, tmp_path: Path
) -> None:
    module = _module()
    try:
        original = _write(tmp_path, "0001_init.sql", "select 1;\n")
        await apply_module_migrations(conn, module, tmp_path)
        recorded = await conn.fetchval(
            "select checksum from meta.module_migrations where module = $1 and filename = $2",
            module,
            "0001_init.sql",
        )
        # Tamper the applied file and add a fresh one behind it.
        original.write_text("select 2;\n", encoding="utf-8")
        _write(tmp_path, "0002_next.sql")
        current = sha256_bytes(b"select 2;\n")
        assert str(recorded) != current

        with pytest.raises(MigrationChecksumError) as excinfo:
            await apply_module_migrations(conn, module, tmp_path)
        message = str(excinfo.value)
        assert module in message
        assert "0001_init.sql" in message
        assert str(recorded) in message
        assert current in message

        total = await conn.fetchval(
            "select count(*) from meta.module_migrations where module = $1", module
        )
        assert total == 1
        assert (
            await conn.fetchval(
                "select checksum from meta.module_migrations where module = $1 and filename = $2",
                module,
                "0001_init.sql",
            )
            == recorded
        )
    finally:
        await _cleanup(conn, module)


async def test_null_checksum_rows_adopt_current_hash(
    conn: asyncpg.Connection, tmp_path: Path
) -> None:
    module = _module()
    try:
        target = _write(tmp_path, "0001_init.sql")
        await apply_module_migrations(conn, module, tmp_path)
        # Simulate a row applied before checksums existed (issue #19 note).
        await conn.execute(
            "update meta.module_migrations set checksum = null where module = $1 and filename = $2",
            module,
            "0001_init.sql",
        )
        result = await apply_module_migrations(conn, module, tmp_path)
        assert result.applied == ()
        assert result.warnings == ()
        assert await conn.fetchval(
            "select checksum from meta.module_migrations where module = $1 and filename = $2",
            module,
            "0001_init.sql",
        ) == sha256_bytes(target.read_bytes())
    finally:
        await _cleanup(conn, module)


async def test_removed_file_warns_and_keeps_row(conn: asyncpg.Connection, tmp_path: Path) -> None:
    module = _module()
    try:
        target = _write(tmp_path, "0001_init.sql")
        await apply_module_migrations(conn, module, tmp_path)
        target.unlink()
        result = await apply_module_migrations(conn, module, tmp_path)
        assert result.applied == ()
        assert len(result.warnings) == 1
        assert "0001_init.sql" in result.warnings[0]
        kept = await conn.fetchval(
            "select count(*) from meta.module_migrations where module = $1", module
        )
        assert kept == 1
    finally:
        await _cleanup(conn, module)


async def test_concurrent_installers_do_not_double_apply(tmp_path: Path) -> None:
    module = _module()
    first = await _connect()
    second = await _connect()
    try:
        _write(tmp_path, "0001_slow.sql", "select pg_sleep(0.5);\n")

        async def _run(connection: asyncpg.Connection) -> tuple[str, ...]:
            return (await apply_module_migrations(connection, module, tmp_path)).applied

        got_first, got_second = await asyncio.gather(_run(first), _run(second))
        assert sorted([*got_first, *got_second]) == ["0001_slow.sql"]
        assert (
            await second.fetchval(
                "select count(*) from meta.module_migrations where module = $1", module
            )
            == 1
        )
    finally:
        try:
            await _cleanup(first, module)
        finally:
            await first.close()
            await second.close()


async def test_failed_migration_leaves_no_ledger_row(
    conn: asyncpg.Connection, tmp_path: Path
) -> None:
    module = _module()
    try:
        _write(tmp_path, "0001_broken.sql", "select * from no_such_table_xyz;\n")
        with pytest.raises(asyncpg.PostgresError):
            await apply_module_migrations(conn, module, tmp_path)
        failed_total = await conn.fetchval(
            "select count(*) from meta.module_migrations where module = $1", module
        )
        assert failed_total == 0
    finally:
        await _cleanup(conn, module)


async def test_verify_blocks_all_modules_before_anything_applies(
    conn: asyncpg.Connection, tmp_path: Path
) -> None:
    """A tamper in module B must block module A's new migration too."""
    module_a = _module()
    module_b = _module()
    dir_a = tmp_path / "a"
    dir_b = tmp_path / "b"
    dir_a.mkdir()
    dir_b.mkdir()
    table = f"{module_a}_proof"
    try:
        _write(dir_a, "0001_new.sql", f"create table {table} (id integer);\n")
        _write(dir_b, "0001_old.sql", "select 1;\n")
        await apply_module_migrations(conn, module_b, dir_b)
        # Tamper B's applied file after the fact.
        (dir_b / "0001_old.sql").write_text("select 2;\n", encoding="utf-8")

        with pytest.raises(MigrationChecksumError) as excinfo:
            await verify_module_migrations(conn, [(module_a, dir_a), (module_b, dir_b)])
        assert module_b in str(excinfo.value)
        assert "0001_old.sql" in str(excinfo.value)

        # Nothing was applied for A: no ledger row, no object created.
        assert (
            await conn.fetchval(
                "select count(*) from meta.module_migrations where module = $1", module_a
            )
            == 0
        )
        assert not await conn.fetchval("select to_regclass($1)", f"public.{table}")
        # B's ledger row is untouched.
        assert await conn.fetchval(
            "select checksum from meta.module_migrations where module = $1 and filename = $2",
            module_b,
            "0001_old.sql",
        ) == sha256_bytes(b"select 1;\n")
    finally:
        await conn.execute(f"drop table if exists {table}")
        await _cleanup(conn, module_a)
        await _cleanup(conn, module_b)


async def test_verify_passes_clean_and_writes_nothing(
    conn: asyncpg.Connection, tmp_path: Path
) -> None:
    """Verify is read-only: no adoption, no rows, no objects."""
    module_a = _module()
    module_b = _module()
    dir_a = tmp_path / "a"
    dir_b = tmp_path / "b"
    dir_a.mkdir()
    dir_b.mkdir()
    table = f"{module_a}_proof"
    try:
        _write(dir_a, "0001_new.sql", f"create table {table} (id integer);\n")
        _write(dir_b, "0001_old.sql")
        await apply_module_migrations(conn, module_b, dir_b)
        # Pre-checksum row: adopted at apply time, never by verify.
        await conn.execute(
            "update meta.module_migrations set checksum = null where module = $1 and filename = $2",
            module_b,
            "0001_old.sql",
        )

        await verify_module_migrations(conn, [(module_a, dir_a), (module_b, dir_b)])

        assert (
            await conn.fetchval(
                "select count(*) from meta.module_migrations where module = $1", module_a
            )
            == 0
        )
        assert not await conn.fetchval("select to_regclass($1)", f"public.{table}")
        assert (
            await conn.fetchval(
                "select checksum from meta.module_migrations where module = $1 and filename = $2",
                module_b,
                "0001_old.sql",
            )
            is None
        )
    finally:
        await conn.execute(f"drop table if exists {table}")
        await _cleanup(conn, module_a)
        await _cleanup(conn, module_b)
