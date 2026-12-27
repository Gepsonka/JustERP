"""``erp db`` without a database: file discovery, status, reset guard, pg_prove argv."""

from __future__ import annotations

import asyncio
from pathlib import Path

import asyncpg
import erp_cli.db as db_module
import pytest
from erp_cli.cli import app
from erp_cli.common import repo_root
from erp_cli.db import (
    MigrationState,
    PlatformMigrationError,
    discover_platform_migrations,
    ensure_database,
    migration_status,
    pg_prove_command,
    require_local_database,
)
from typer.testing import CliRunner


def _write(directory: Path, name: str, sql: str = "select 1;") -> Path:
    path = directory / name
    path.write_text(sql)
    return path


def test_discovery_orders_by_filename_and_splits_version(tmp_path: Path) -> None:
    _write(tmp_path, "0002_second.sql")
    _write(tmp_path, "0001_first.sql")
    _write(tmp_path, "README.txt")

    found = discover_platform_migrations(tmp_path)

    assert [(item.version, item.name) for item in found] == [("0001", "first"), ("0002", "second")]


@pytest.mark.parametrize("bad", ["1_short.sql", "0001-dash.sql", "0001_Upper.sql", "first.sql"])
def test_discovery_rejects_badly_named_files(tmp_path: Path, bad: str) -> None:
    _write(tmp_path, bad)

    with pytest.raises(PlatformMigrationError, match="must be named"):
        discover_platform_migrations(tmp_path)


def test_discovery_rejects_duplicate_versions(tmp_path: Path) -> None:
    _write(tmp_path, "0001_one.sql")
    _write(tmp_path, "0001_other.sql")

    with pytest.raises(PlatformMigrationError, match="share version 0001"):
        discover_platform_migrations(tmp_path)


def test_discovery_needs_the_directory(tmp_path: Path) -> None:
    with pytest.raises(PlatformMigrationError, match="no migrations directory"):
        discover_platform_migrations(tmp_path / "missing")


def test_the_repository_migrations_are_well_formed() -> None:
    root = Path(__file__).resolve().parents[3]

    found = discover_platform_migrations(root / "db" / "migrations")

    assert found[0].path.name == "0001_prerequisites.sql"


def test_status_classifies_applied_pending_changed_and_missing(tmp_path: Path) -> None:
    first = _write(tmp_path, "0001_first.sql")
    _write(tmp_path, "0002_second.sql")
    _write(tmp_path, "0003_third.sql")
    files = discover_platform_migrations(tmp_path)
    applied = {
        "0001": ("first", files[0].checksum),
        "0002": ("second", "0" * 64),
        "0009": ("gone", "f" * 64),
    }

    rows = migration_status(files, applied)

    assert [(row.version, row.state) for row in rows] == [
        ("0001", MigrationState.APPLIED),
        ("0002", MigrationState.CHANGED),
        ("0003", MigrationState.PENDING),
        ("0009", MigrationState.MISSING),
    ]
    first.write_text("select 2;")
    assert migration_status(files, applied)[0].state is MigrationState.CHANGED


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://postgres:postgres@127.0.0.1:55432/justerp_dev",
        "postgresql://postgres:postgres@localhost/justerp",
        "postgresql://postgres:postgres@[::1]:5432/justerp",
        "postgresql://postgres@/justerp?host=/var/run/postgresql",
    ],
)
def test_reset_accepts_local_databases(url: str) -> None:
    assert require_local_database(url) in {"justerp_dev", "justerp"}


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://postgres:secret@db.example.com:5432/justerp",
        "postgresql://postgres:secret@10.0.0.5/justerp",
        "postgresql://postgres:secret@db:5432/justerp",
        "postgresql://postgres:secret@127.0.0.1/justerp?host=prod.example.com",
        # asyncpg connects to the netloc host and ignores ?host= then (#328 review).
        "postgresql://u:p@db.prod.example.com/justerp?host=localhost",
        "postgresql://u:p@127.0.0.1,db.example.com/justerp",
    ],
)
def test_reset_refuses_every_other_host(url: str) -> None:
    with pytest.raises(PlatformMigrationError, match="local development databases only"):
        require_local_database(url)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("postgresql://u:p@db.prod.example.com/x?host=localhost", ["db.prod.example.com"]),
        ("postgresql://u:p@localhost/x", ["localhost"]),
        ("postgresql://u@/x?host=/var/run/postgresql", ["/var/run/postgresql/.s.PGSQL.5432"]),
    ],
)
def test_guard_reads_the_host_asyncpg_connects_to(url: str, expected: list[str]) -> None:
    """The guard uses asyncpg's own DSN parsing, so the two cannot disagree."""
    assert db_module._connect_hosts(url) == expected


def test_reset_accepts_a_query_host_that_repeats_the_netloc_host() -> None:
    assert require_local_database("postgresql://u:p@localhost/justerp?host=localhost") == "justerp"


def test_reset_without_a_host_follows_pghost(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PGHOST", "db.prod.example.com")
    with pytest.raises(PlatformMigrationError, match="local development databases only"):
        require_local_database("postgresql://u:p@/justerp")
    monkeypatch.setenv("PGHOST", "127.0.0.1")
    assert require_local_database("postgresql://u:p@/justerp") == "justerp"


def test_reset_asks_before_dropping_and_aborts_on_no(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The developer's own would be named in the question instead of the derived one.
    monkeypatch.delenv("IDENTITY_DATABASE_URL", raising=False)
    # Port 1 on loopback: nothing listens, so a connection attempt would fail loudly.
    result = runner.invoke(
        app,
        ["db", "reset", "--database-url", "postgresql://u:p@127.0.0.1:1/justerp_scratch"],
        input="n\n",
    )

    assert result.exit_code == 1
    assert (
        "Drop and recreate databases 'justerp_scratch' and 'justerp_scratch_identity'?"
        in result.output
    )
    assert "Aborted" in result.output
    assert "cannot reset" not in result.output


def test_status_reports_an_unreachable_database(runner: CliRunner) -> None:
    result = runner.invoke(
        app, ["db", "status", "--database-url", "postgresql://u:p@127.0.0.1:1/justerp"]
    )

    assert result.exit_code == 1
    assert "cannot reach the database" in result.output


def test_discovery_orders_versions_numerically(tmp_path: Path) -> None:
    _write(tmp_path, "10000_later.sql")
    _write(tmp_path, "9999_earlier.sql")

    found = discover_platform_migrations(tmp_path)

    assert [item.version for item in found] == ["9999", "10000"]


@pytest.mark.parametrize("database", ["postgres", "template1", "bad-name", ""])
def test_reset_refuses_maintenance_and_odd_databases(database: str) -> None:
    with pytest.raises(PlatformMigrationError, match="refusing to reset"):
        require_local_database(f"postgresql://postgres:postgres@127.0.0.1/{database}")


def test_reset_command_refuses_a_remote_host_before_touching_it(runner: CliRunner) -> None:
    result = runner.invoke(
        app,
        ["db", "reset", "--yes", "--database-url", "postgresql://u:p@db.example.com/justerp"],
    )

    assert result.exit_code == 1
    assert "local development databases only" in result.output


def test_reset_refuses_a_remote_identity_database_before_touching_anything(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _touched(*_: object) -> None:
        raise AssertionError("reset touched a database")

    monkeypatch.setattr(db_module, "reset_database", _touched)
    monkeypatch.setattr(db_module, "refuse_identity_on_main", _touched)
    result = runner.invoke(
        app,
        [
            "db",
            "reset",
            "--yes",
            "--database-url",
            "postgresql://u:p@127.0.0.1:1/justerp_scratch",
            "--identity-database-url",
            "postgresql://u:p@db.example.com/justerp_identity",
        ],
    )

    assert result.exit_code == 1
    assert "refusing to reset a database on db.example.com" in result.output


@pytest.mark.parametrize("database", ["bad-name", 'x"; drop database justerp; --', ""])
def test_ensure_database_refuses_an_unsafe_name(database: str) -> None:
    # Port 1 on loopback: the refusal comes before any connection attempt.
    with pytest.raises(PlatformMigrationError, match="refusing to create database"):
        asyncio.run(ensure_database(f"postgresql://u:p@127.0.0.1:1/{database}"))


def test_pg_prove_runs_locally_when_installed(tmp_path: Path) -> None:
    test_file = _write(tmp_path, "001_test.sql")

    command = pg_prove_command(
        "postgresql://u:p@127.0.0.1:55432/db",
        [test_file],
        pg_prove="/usr/bin/pg_prove",
        image="x",
        host_network=True,
    )

    assert command == [
        "/usr/bin/pg_prove",
        "--dbname",
        "postgresql://u:p@127.0.0.1:55432/db",
        str(test_file),
    ]


def test_pg_prove_in_the_image_reaches_the_host_through_docker_desktop(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    one = _write(tmp_path / "a", "001_one.sql")
    two = _write(tmp_path / "b", "002_two.sql")

    command = pg_prove_command(
        "postgresql://u:p@127.0.0.1:55432/db",
        [one, two],
        pg_prove=None,
        image="img:17",
        host_network=False,
    )

    assert command[:3] == ["docker", "run", "--rm"]
    assert "--network=host" not in command
    assert f"{(tmp_path / 'a').resolve()}:/tests/0:ro" in command
    assert f"{(tmp_path / 'b').resolve()}:/tests/1:ro" in command
    image_at = command.index("img:17")
    assert command[image_at:] == [
        "img:17",
        "pg_prove",
        "--dbname",
        "postgresql://u:p@host.docker.internal:55432/db",
        "/tests/0/001_one.sql",
        "/tests/1/002_two.sql",
    ]


def test_pg_prove_in_the_image_shares_the_host_network_on_linux(tmp_path: Path) -> None:
    one = _write(tmp_path, "001_one.sql")

    command = pg_prove_command(
        "postgresql://u:p@127.0.0.1:5432/x", [one], pg_prove=None, image="img", host_network=True
    )

    assert "--network=host" in command
    assert "postgresql://u:p@127.0.0.1:5432/x" in command


def test_pg_prove_in_the_image_keeps_a_non_local_host(tmp_path: Path) -> None:
    one = _write(tmp_path, "001_one.sql")

    command = pg_prove_command(
        "postgresql://u:p@db:5432/x", [one], pg_prove=None, image="img", host_network=False
    )

    assert "postgresql://u:p@db:5432/x" in command


def test_db_group_is_part_of_the_kernel_cli(runner: CliRunner) -> None:
    result = runner.invoke(app, ["db", "--help"])

    assert result.exit_code == 0
    for command in ("migrate", "status", "reset", "test"):
        assert command in result.output


def test_migrate_reads_the_repo_root_override(
    runner: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Images install the CLI outside the tree and point $JUSTERP_REPO_ROOT at it."""
    (tmp_path / "db" / "migrations").mkdir(parents=True)
    _write(tmp_path / "db" / "migrations", "1_bad.sql")
    monkeypatch.setenv("JUSTERP_REPO_ROOT", str(tmp_path))

    result = runner.invoke(
        app, ["db", "status", "--database-url", "postgresql://u:p@127.0.0.1:1/x"]
    )

    assert result.exit_code == 1
    assert "'1_bad.sql' must be named" in result.output


def test_repo_root_prefers_the_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JUSTERP_REPO_ROOT", str(tmp_path))

    assert repo_root() == tmp_path.resolve()

    monkeypatch.delenv("JUSTERP_REPO_ROOT")
    assert (repo_root() / "db" / "migrations").is_dir()


@pytest.mark.parametrize(
    "refusal", [asyncpg.InsufficientPrivilegeError, asyncpg.UndefinedFunctionError]
)
def test_an_unreadable_system_identifier_is_unknown_not_a_failure(
    monkeypatch: pytest.MonkeyPatch, refusal: type[asyncpg.PostgresError]
) -> None:
    class _Connection:
        async def fetchval(self, query: str) -> int:
            raise refusal("pg_control_system")

        async def fetch(self, query: str) -> list[dict[str, object]]:
            return [{"address": "10.0.0.1", "port": 5432, "database": "app", "has_core": False}]

        async def close(self) -> None:
            return None

    async def _connect(url: str, **_: object) -> _Connection:
        return _Connection()

    monkeypatch.setattr(asyncpg, "connect", _connect)

    facts = asyncio.run(db_module._server_facts("postgresql://u:p@db/app"))

    assert facts is not None
    assert facts.system_identifier is None
    assert facts.same_database(facts), "address and port still identify the server"
