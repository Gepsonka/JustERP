"""Platform database commands: migrate, status, reset, test (issue #328).

``erp db migrate`` applies ``db/migrations/*.sql`` in filename order on any
Postgres 17 (only ``pgcrypto`` is needed). Each file runs in its own
transaction together with its row in ``migrations.platform_migrations``
(version, name, SHA-256 checksum, applied_at), under a session-level
advisory lock so two migrators never double-apply. Like module migrations
(:mod:`erp_core.modules.migrations`), a file whose bytes no longer match
its recorded checksum stops the run before anything is applied.

It then migrates the sign-in service's identity database (issue #362):
``db/identity/migrations`` on ``IDENTITY_DATABASE_URL``, by default the main
database's name plus ``_identity`` on the same instance, created when
missing. Each database keeps its own ledger.

``erp db reset`` drops and recreates both databases, then migrates: it is a
development tool and refuses every host that is not the local machine.
``erp db test`` runs the pgTAP suite in ``db/tests`` with ``pg_prove``
(from ``PATH``, or inside the ``db/Dockerfile`` image when it is not
installed). ``erp modules install`` runs after ``erp db migrate``.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Final
from urllib.parse import parse_qs, urlsplit, urlunsplit

import asyncpg
import sqlalchemy as sa
import typer
from erp_core.data import insert
from erp_core.data.publish import publishing_transaction
from erp_core.db import CheckedConnection, resolve_database_url
from erp_core.error_text import error_message
from erp_core.identity import IDENTITY_DATABASE_SUFFIX, identity_database_url
from erp_core.kernel.schema.writes import write_table
from erp_core.schema import DIALECT
from sqlalchemy.schema import CreateTable

from erp_cli.common import repo_root

__all__ = [
    "LOCAL_HOSTS",
    "PLATFORM_MIGRATION_LOCK_KEY",
    "MigrationState",
    "PlatformMigration",
    "PlatformMigrationError",
    "PlatformMigrationResult",
    "StatusRow",
    "apply_platform_migrations",
    "database_of",
    "db_app",
    "discover_platform_migrations",
    "ensure_tracking_table",
    "migration_status",
    "pg_prove_command",
    "read_applied",
    "require_local_database",
    "reset_database",
    "with_database",
]

#: Session-level advisory lock serializing platform migrators per database.
#: Distinct from the module migration lock (939407) and the worker
#: scheduler leadership key (939472).
PLATFORM_MIGRATION_LOCK_KEY: Final[int] = 939406

#: The tracking table every applied platform migration is recorded in.
_TRACKING_TABLE: Final = sa.Table(
    "platform_migrations",
    sa.MetaData(),
    sa.Column("version", sa.Text, primary_key=True),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("checksum", sa.Text, nullable=False),
    sa.Column(
        "applied_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
    ),
    sa.CheckConstraint("checksum ~ '^[0-9a-f]{64}$'", name="ck_platform_migrations_checksum"),
    schema="migrations",
)
PLATFORM_MIGRATIONS: Final = write_table(_TRACKING_TABLE)

#: Hosts ``erp db reset`` accepts: the local machine only.
LOCAL_HOSTS: Final[frozenset[str]] = frozenset({"localhost", "127.0.0.1", "::1"})

#: Databases ``erp db reset`` never drops (cluster maintenance and templates).
_PROTECTED_DATABASES: Final[frozenset[str]] = frozenset({"postgres", "template0", "template1"})

#: The image ``erp db test`` runs ``pg_prove`` in when it is not installed.
DEFAULT_PGTAP_IMAGE: Final[str] = "justerp-postgres:17"

_FILENAME_RE: Final[re.Pattern[str]] = re.compile(
    r"^(?P<version>\d{4,})_(?P<name>[a-z0-9_]+)\.sql$"
)
_SAFE_DATABASE_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")

#: Created before the first file runs, so it is no migration of its own.
_TRACKING_DDL: Final[tuple[str, ...]] = (
    "create schema if not exists migrations",
    "revoke all on schema migrations from public",
    str(CreateTable(_TRACKING_TABLE, if_not_exists=True).compile(dialect=DIALECT)),
    "revoke all on table migrations.platform_migrations from public",
)

db_app = typer.Typer(
    name="db",
    help="Platform database: apply db/migrations, list them, reset a local database, run pgTAP.",
)


class PlatformMigrationError(Exception):
    """A platform migration run that must not proceed (bad file, edited file)."""


class MigrationState(StrEnum):
    """Where one platform migration stands in a database."""

    APPLIED = "applied"
    PENDING = "pending"
    CHANGED = "changed"
    MISSING = "missing"


@dataclass(frozen=True, slots=True)
class PlatformMigration:
    """One ``db/migrations/<version>_<name>.sql`` file."""

    version: str
    name: str
    path: Path

    @property
    def checksum(self) -> str:
        """SHA-256 of the raw file bytes (a line-ending change counts as an edit)."""
        return hashlib.sha256(self.path.read_bytes()).hexdigest()


@dataclass(frozen=True, slots=True)
class StatusRow:
    """One line of ``erp db status``."""

    version: str
    name: str
    state: MigrationState


@dataclass(slots=True)
class PlatformMigrationResult:
    """Outcome of :func:`apply_platform_migrations`."""

    applied: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    total_files: int = 0


def _apply_order(path: Path) -> tuple[int, str]:
    """Numeric version first (``10000_x`` after ``9999_y``), then the name."""
    match = _FILENAME_RE.match(path.name)
    return (int(match["version"]) if match else -1, path.name)


def discover_platform_migrations(migrations_dir: Path) -> list[PlatformMigration]:
    """Platform migration files in apply order; reject bad names and duplicate versions."""
    if not migrations_dir.is_dir():
        raise PlatformMigrationError(f"no migrations directory at {migrations_dir}")
    found: list[PlatformMigration] = []
    seen: dict[str, str] = {}
    for path in sorted(migrations_dir.glob("*.sql"), key=_apply_order):
        match = _FILENAME_RE.match(path.name)
        if match is None:
            raise PlatformMigrationError(
                f"migration {path.name!r} must be named <version>_<name>.sql"
                " (digits, an underscore, lowercase letters, digits and underscores)"
            )
        version = match["version"]
        if version in seen:
            raise PlatformMigrationError(
                f"migrations {seen[version]!r} and {path.name!r} share version {version}"
            )
        seen[version] = path.name
        found.append(PlatformMigration(version=version, name=match["name"], path=path))
    return found


async def ensure_tracking_table(conn: asyncpg.Connection) -> None:
    """Create ``migrations.platform_migrations`` (owner-only, no grants)."""
    for statement in _TRACKING_DDL:
        await conn.execute(statement)


async def read_applied(conn: asyncpg.Connection) -> dict[str, tuple[str, str]]:
    """Recorded ``{version: (name, checksum)}``; empty when nothing was ever applied."""
    exists = await conn.fetchval("select to_regclass('migrations.platform_migrations')")
    if exists is None:
        return {}
    rows = await conn.fetch("select version, name, checksum from migrations.platform_migrations")
    return {str(row["version"]): (str(row["name"]), str(row["checksum"])) for row in rows}


def migration_status(
    files: Sequence[PlatformMigration], applied: dict[str, tuple[str, str]]
) -> list[StatusRow]:
    """Each file's state, plus recorded versions whose file is gone, by version."""
    rows: list[StatusRow] = []
    for migration in files:
        recorded = applied.get(migration.version)
        if recorded is None:
            state = MigrationState.PENDING
        elif recorded != (migration.name, migration.checksum):
            state = MigrationState.CHANGED
        else:
            state = MigrationState.APPLIED
        rows.append(StatusRow(migration.version, migration.name, state))
    on_disk = {migration.version for migration in files}
    for version, (name, _checksum) in applied.items():
        if version not in on_disk:
            rows.append(StatusRow(version, name, MigrationState.MISSING))
    return sorted(rows, key=lambda row: row.version)


def _refuse_changed(
    files: Sequence[PlatformMigration], applied: dict[str, tuple[str, str]]
) -> None:
    for migration in files:
        recorded = applied.get(migration.version)
        if recorded is None:
            continue
        name, checksum = recorded
        if name != migration.name:
            raise PlatformMigrationError(
                f"migration version {migration.version} was applied as {name!r} but the file"
                f" is now {migration.path.name!r}; refusing to apply anything. Recreate a"
                " development database with `erp db reset`."
            )
        current = migration.checksum
        if checksum != current:
            raise PlatformMigrationError(
                f"migration {migration.path.name!r} was modified after it was applied"
                f" (recorded sha256 {checksum}, file sha256 {current}); refusing to apply"
                " anything. Restore the file, or recreate a development database with"
                " `erp db reset`."
            )


async def apply_platform_migrations(
    conn: asyncpg.Connection,
    migrations_dir: Path,
    progress: Callable[[str], None] | None = None,
) -> PlatformMigrationResult:
    """Apply pending platform migrations in order, each in its own transaction."""
    files = discover_platform_migrations(migrations_dir)
    result = PlatformMigrationResult(total_files=len(files))
    await conn.execute("select pg_advisory_lock($1)", PLATFORM_MIGRATION_LOCK_KEY)
    try:
        await ensure_tracking_table(conn)
        applied = await read_applied(conn)
        _refuse_changed(files, applied)
        on_disk = {migration.version for migration in files}
        result.warnings.extend(
            f"migration {version}_{name}.sql is recorded as applied but missing on disk"
            for version, (name, _checksum) in sorted(applied.items())
            if version not in on_disk
        )
        for migration in files:
            if migration.version in applied:
                continue
            sql = migration.path.read_text(encoding="utf-8")
            try:
                async with publishing_transaction(conn):
                    await conn.execute(sql)
                    await insert(
                        conn,
                        PLATFORM_MIGRATIONS,
                        {
                            "version": migration.version,
                            "name": migration.name,
                            "checksum": migration.checksum,
                        },
                    )
            except asyncpg.PostgresError as exc:
                raise PlatformMigrationError(
                    f"migration {migration.path.name!r} failed: {error_message(exc)}"
                ) from exc
            result.applied.append(migration.path.name)
            if progress is not None:
                progress(f"applied {migration.path.name}")
    finally:
        await conn.execute("select pg_advisory_unlock($1)", PLATFORM_MIGRATION_LOCK_KEY)
    return result


def _connect_hosts(database_url: str) -> list[str]:
    """The hosts asyncpg will really connect to for ``database_url``.

    Uses asyncpg's own DSN parser, so the guard and the connection can
    never disagree: the URL's netloc host wins over ``?host=`` there, and
    with neither asyncpg falls back to ``$PGHOST`` or the local socket.
    Unix sockets come back as their path.
    """
    from asyncpg import connect_utils

    addresses, _params = connect_utils._parse_connect_dsn_and_args(  # noqa: SLF001 asyncpg's parser is the source of truth for where a DSN connects
        dsn=database_url,
        host=None,
        port=None,
        user=None,
        password=None,
        passfile=None,
        database=None,
        ssl=None,
        service=None,
        servicefile=None,
        direct_tls=None,
        server_settings=None,
        target_session_attrs=None,
        krbsrvname=None,
        gsslib=None,
    )
    return [
        str(address[0]) if isinstance(address, tuple) else str(address) for address in addresses
    ]


def _ambiguous_host(database_url: str) -> str | None:
    """``?host=`` when the URL also names a different host in its netloc."""
    parts = urlsplit(database_url)
    netloc_host = parts.hostname or ""
    for value in parse_qs(parts.query).get("host", []):
        if netloc_host and value and value != netloc_host:
            return value
    return None


def database_of(database_url: str) -> str:
    """The database name in ``database_url``."""
    return urlsplit(database_url).path.lstrip("/")


def with_database(database_url: str, database: str) -> str:
    """``database_url`` pointed at another database of the same server."""
    parts = urlsplit(database_url)
    return urlunsplit((parts.scheme, parts.netloc, f"/{database}", parts.query, parts.fragment))


def require_local_database(database_url: str) -> str:
    """The database name of a local, droppable development database, or an error."""
    query_host = _ambiguous_host(database_url)
    if query_host is not None:
        raise PlatformMigrationError(
            f"refusing to reset: the URL names host {urlsplit(database_url).hostname!r} and"
            f" ?host={query_host!r}; give one host (`erp db reset` is for local development"
            " databases only)"
        )
    try:
        hosts = _connect_hosts(database_url)
    except ValueError as exc:  # asyncpg.ClientConfigurationError is a ValueError
        raise PlatformMigrationError(
            f"refusing to reset: cannot parse the database URL ({exc})"
        ) from exc
    remote = [host for host in hosts if host not in LOCAL_HOSTS and not host.startswith("/")]
    if remote or not hosts:
        raise PlatformMigrationError(
            f"refusing to reset a database on {', '.join(remote) or 'an unknown host'}:"
            " `erp db reset` is for local development databases only"
        )
    database = database_of(database_url)
    if not _SAFE_DATABASE_RE.match(database):
        raise PlatformMigrationError(f"refusing to reset database {database!r}: not a plain name")
    if database in _PROTECTED_DATABASES:
        raise PlatformMigrationError(
            f"refusing to reset the {database!r} database: point DATABASE_URL at a named"
            " development database (for example /justerp)"
        )
    return database


async def reset_database(database_url: str) -> None:
    """Drop and recreate the local database ``database_url`` names (roles stay)."""
    database = require_local_database(database_url)
    maintenance = await asyncpg.connect(
        with_database(database_url, "postgres"), connection_class=CheckedConnection
    )
    try:
        await maintenance.execute(f'drop database if exists "{database}" with (force)')
        await maintenance.execute(f'create database "{database}"')
    finally:
        await maintenance.close()


async def ensure_database(database_url: str) -> bool:
    """Create the database ``database_url`` names when it is missing; ``True`` if created.

    Connects to the database itself first, so a database created beforehand
    (an operator without ``CREATEDB``) needs no access to anything else.
    Only when it does not exist does this connect to the instance's
    ``postgres`` maintenance database with the same credentials and create
    it, so the creating role owns it (issue #362: the identity database next
    to the main one).
    """
    database = database_of(database_url)
    if not _SAFE_DATABASE_RE.match(database):
        raise PlatformMigrationError(f"refusing to create database {database!r}: not a plain name")
    try:
        existing = await asyncpg.connect(database_url, connection_class=CheckedConnection)
    except asyncpg.InvalidCatalogNameError:
        pass
    else:
        await existing.close()
        return False
    maintenance = await asyncpg.connect(
        with_database(database_url, "postgres"), connection_class=CheckedConnection
    )
    try:
        await maintenance.execute(f'create database "{database}"')
    finally:
        await maintenance.close()
    return True


@dataclass(frozen=True, slots=True)
class _ServerFacts:
    """Where a connection landed: the instance, the database, whether it holds ``core``."""

    system_identifier: int | None
    address: str | None
    port: int | None
    database: str
    has_core: bool

    def same_database(self, other: _ServerFacts) -> bool:
        """Whether both name one database; unknown facts never count as equal."""
        if self.database != other.database:
            return False
        if self.system_identifier is not None and other.system_identifier is not None:
            return self.system_identifier == other.system_identifier
        return self.address is not None and (self.address, self.port) == (
            other.address,
            other.port,
        )


async def _server_facts(database_url: str) -> _ServerFacts | None:
    """The facts of the database ``database_url`` names; ``None`` when it does not exist."""
    try:
        conn = await asyncpg.connect(database_url, connection_class=CheckedConnection)
    except asyncpg.InvalidCatalogNameError:
        return None
    try:
        try:
            system_identifier = await conn.fetchval(
                "select system_identifier from pg_control_system()"
            )
        except asyncpg.PostgresError:  # not allowed, or not offered by this provider
            system_identifier = None
        [row] = await conn.fetch(
            "select host(inet_server_addr()) as address, inet_server_port() as port,"
            " current_database() as database,"
            " exists (select 1 from pg_namespace where nspname = 'core') as has_core"
        )
    finally:
        await conn.close()
    return _ServerFacts(
        system_identifier=system_identifier,
        address=row["address"],
        port=row["port"],
        database=row["database"],
        has_core=row["has_core"],
    )


async def refuse_identity_on_main(database_url: str, identity_url: str) -> None:
    """Refuse an identity database URL that names the main database.

    Compares where both URLs land (the instance's system identifier when it
    is readable, else the server address and port, and the database name),
    so an alias such as ``localhost`` for ``127.0.0.1`` is caught too. A
    target that already holds the kernel's ``core`` schema is refused as
    well, which covers connections whose server facts are unknown (Unix
    sockets without access to ``pg_control_system``).
    """
    identity = await _server_facts(identity_url)
    if identity is None:
        return
    main = await _server_facts(database_url)
    if identity.has_core or (main is not None and main.same_database(identity)):
        raise PlatformMigrationError(
            f"the identity database URL names the main database {identity.database!r}:"
            " the sign-in service's tables need a database of their own"
            " (IDENTITY_DATABASE_URL / --identity-database-url, default"
            f" <main>{IDENTITY_DATABASE_SUFFIX})"
        )


def _db_root() -> Path:
    return repo_root() / "db"


def _identity_migrations_dir() -> Path:
    """The sign-in service's identity database migrations (issue #362)."""
    return _db_root() / "identity" / "migrations"


def _migrations_dir(value: str) -> Path:
    return Path(value) if value else _db_root() / "migrations"


async def _migrate(database_url: str, migrations_dir: Path) -> PlatformMigrationResult:
    conn = await asyncpg.connect(database_url, connection_class=CheckedConnection)
    try:
        return await apply_platform_migrations(conn, migrations_dir, progress=typer.echo)
    finally:
        await conn.close()


def _run_migrate(database_url: str, migrations_dir: Path, identity_url: str = "") -> None:
    """Migrate the main database, then the identity database next to it."""
    identity = identity_url or identity_database_url(database_url)
    for label, url, directory in (
        ("platform", database_url, migrations_dir),
        ("identity", identity, _identity_migrations_dir()),
    ):
        try:
            # Before each step: after the platform step the main database
            # holds `core`, which catches an identity URL with unknown facts.
            asyncio.run(refuse_identity_on_main(database_url, identity))
            if label == "identity" and asyncio.run(ensure_database(url)):
                typer.echo(f"identity: created database {database_of(url)!r}")
            result = asyncio.run(_migrate(url, directory))
        except PlatformMigrationError as exc:
            typer.echo(f"error: {label}: {exc}", err=True)
            raise typer.Exit(1) from exc
        except (OSError, asyncpg.PostgresError) as exc:
            typer.echo(f"error: cannot reach the {label} database: {exc}", err=True)
            raise typer.Exit(1) from exc
        for warning in result.warnings:
            typer.echo(f"warning: {label}: {warning}", err=True)
        if result.applied:
            typer.echo(f"{label}: applied {len(result.applied)} of {result.total_files} migrations")
        else:
            typer.echo(f"{label}: up to date ({result.total_files} migrations)")


_DATABASE_URL_OPTION = typer.Option(
    "",
    "--database-url",
    envvar="DATABASE_URL",
    help="Admin Postgres URL (defaults to $DATABASE_URL)",
)
_IDENTITY_DATABASE_URL_OPTION = typer.Option(
    "",
    "--identity-database-url",
    envvar="IDENTITY_DATABASE_URL",
    help=(
        "The sign-in service's identity database (default: the main database's name"
        " plus `_identity`, same instance and credentials; created when missing)."
    ),
)
_MIGRATIONS_DIR_OPTION = typer.Option(
    "",
    "--migrations-dir",
    help="Platform migrations directory (default: db/migrations of the repo root).",
)


@db_app.command("migrate")
def migrate(
    database_url: str = _DATABASE_URL_OPTION,
    migrations_dir: str = _MIGRATIONS_DIR_OPTION,
    identity_url: str = _IDENTITY_DATABASE_URL_OPTION,
) -> None:
    """Apply pending platform and identity migrations (checksummed, advisory-locked)."""
    _run_migrate(resolve_database_url(database_url), _migrations_dir(migrations_dir), identity_url)


@db_app.command("status")
def status(
    database_url: str = _DATABASE_URL_OPTION,
    migrations_dir: str = _MIGRATIONS_DIR_OPTION,
) -> None:
    """List platform migrations: applied, pending, changed or missing on disk."""
    url = resolve_database_url(database_url)

    async def _read() -> dict[str, tuple[str, str]]:
        conn = await asyncpg.connect(url, connection_class=CheckedConnection)
        try:
            return await read_applied(conn)
        finally:
            await conn.close()

    try:
        files = discover_platform_migrations(_migrations_dir(migrations_dir))
        applied = asyncio.run(_read())
    except PlatformMigrationError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from exc
    except (OSError, asyncpg.PostgresError) as exc:
        typer.echo(f"error: cannot reach the database: {exc}", err=True)
        raise typer.Exit(1) from exc
    rows = migration_status(files, applied)
    for row in rows:
        typer.echo(f"{row.state.value:<8} {row.version}_{row.name}.sql")
    counts = {state: sum(1 for row in rows if row.state is state) for state in MigrationState}
    typer.echo(
        f"{counts[MigrationState.APPLIED]} applied, {counts[MigrationState.PENDING]} pending,"
        f" {counts[MigrationState.CHANGED]} changed, {counts[MigrationState.MISSING]} missing"
    )
    if counts[MigrationState.CHANGED]:
        raise typer.Exit(1)


@db_app.command("reset")
def reset(
    database_url: str = _DATABASE_URL_OPTION,
    migrations_dir: str = _MIGRATIONS_DIR_OPTION,
    identity_url: str = _IDENTITY_DATABASE_URL_OPTION,
    yes: bool = typer.Option(False, "--yes", "-y", help="Do not ask for confirmation."),
) -> None:
    """Drop, recreate and migrate a LOCAL development database and its identity database."""
    url = resolve_database_url(database_url)
    identity = identity_url or identity_database_url(url)
    try:
        database = require_local_database(url)
        identity_database = require_local_database(identity)
    except PlatformMigrationError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from exc
    if not yes:
        typer.confirm(
            f"Drop and recreate databases {database!r} and {identity_database!r}?"
            " All their data is lost",
            abort=True,
        )
    try:
        asyncio.run(refuse_identity_on_main(url, identity))
    except PlatformMigrationError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from exc
    except (OSError, asyncpg.PostgresError) as exc:
        typer.echo(f"error: cannot reach the databases to reset: {exc}", err=True)
        raise typer.Exit(1) from exc
    for name, target in ((database, url), (identity_database, identity)):
        try:
            asyncio.run(reset_database(target))
        except (OSError, asyncpg.PostgresError) as exc:
            typer.echo(f"error: cannot reset {name!r}: {exc}", err=True)
            raise typer.Exit(1) from exc
        typer.echo(f"database {name!r} recreated")
    _run_migrate(url, _migrations_dir(migrations_dir), identity)


def _docker_reachable_url(database_url: str) -> str:
    """Point a loopback URL at the Docker host, as seen from inside a container."""
    parts = urlsplit(database_url)
    if (parts.hostname or "") not in LOCAL_HOSTS:
        return database_url
    userinfo, _, _ = parts.netloc.rpartition("@")
    hostport = "host.docker.internal" + (f":{parts.port}" if parts.port else "")
    netloc = f"{userinfo}@{hostport}" if userinfo else hostport
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def pg_prove_command(
    database_url: str,
    test_files: Sequence[Path],
    *,
    pg_prove: str | None,
    image: str,
    host_network: bool,
) -> list[str]:
    """``pg_prove`` argv: the local binary, or a throwaway container of ``image``.

    The container mounts each test file's directory read-only. On Linux it
    shares the host's network (``host_network``), so a loopback URL works
    as is; Docker Desktop (macOS, Windows) reaches the host's loopback
    through ``host.docker.internal`` instead.
    """
    if pg_prove is not None:
        return [pg_prove, "--dbname", database_url, *[str(path) for path in test_files]]
    mounts: dict[Path, str] = {}
    container_files: list[str] = []
    for path in test_files:
        directory = path.resolve().parent
        target = mounts.setdefault(directory, f"/tests/{len(mounts)}")
        container_files.append(f"{target}/{path.name}")
    network = ["--network=host"] if host_network else []
    command = ["docker", "run", "--rm", *network, "-e", "PGOPTIONS"]
    for directory, target in mounts.items():
        command += ["-v", f"{directory}:{target}:ro"]
    url = database_url if host_network else _docker_reachable_url(database_url)
    return [*command, image, "pg_prove", "--dbname", url, *container_files]


def _ensure_image(image: str) -> None:
    """Build ``image`` from ``db/Dockerfile`` when Docker does not have it yet."""
    probe = subprocess.run(  # noqa: S603 fixed argv, no shell
        ["docker", "image", "inspect", image],  # noqa: S607 docker resolved from PATH
        capture_output=True,
        check=False,
    )
    if probe.returncode == 0:
        return
    typer.echo(f"building {image} from db/Dockerfile")
    build = subprocess.run(  # noqa: S603 fixed argv, no shell
        ["docker", "build", "-t", image, str(_db_root())],  # noqa: S607 docker from PATH
        check=False,
    )
    if build.returncode != 0:
        typer.echo(f"error: cannot build {image}", err=True)
        raise typer.Exit(build.returncode)


async def _install_pgtap(database_url: str) -> None:
    conn = await asyncpg.connect(database_url, connection_class=CheckedConnection)
    try:
        await conn.execute(
            "create schema if not exists extensions;"
            " create extension if not exists pgtap with schema extensions"
        )
    finally:
        await conn.close()


@db_app.command("test")
def run_tests(
    paths: list[Path] = typer.Argument(  # noqa: B008 typer declares arguments through defaults
        None, help="pgTAP files or directories (default: db/tests of this checkout)."
    ),
    database_url: str = _DATABASE_URL_OPTION,
    image: str = typer.Option(
        DEFAULT_PGTAP_IMAGE,
        "--image",
        envvar="ERP_PGTAP_IMAGE",
        help="Image to run pg_prove in when it is not installed (built from db/Dockerfile).",
    ),
) -> None:
    """Run the pgTAP suite with pg_prove (installs the pgtap extension first)."""
    url = resolve_database_url(database_url)
    targets = paths or [_db_root() / "tests"]
    files: list[Path] = []
    for target in targets:
        files.extend(sorted(target.glob("*.sql")) if target.is_dir() else [target])
    if not files:
        typer.echo("error: no pgTAP files to run", err=True)
        raise typer.Exit(1)
    try:
        asyncio.run(_install_pgtap(url))
    except (OSError, asyncpg.PostgresError) as exc:
        typer.echo(f"error: cannot install pgtap: {exc}", err=True)
        raise typer.Exit(1) from exc
    local = shutil.which("pg_prove")
    if local is None:
        _ensure_image(image)
    command = pg_prove_command(
        url, files, pg_prove=local, image=image, host_network=sys.platform.startswith("linux")
    )
    env = {**os.environ, "PGOPTIONS": "-c search_path=public,extensions"}
    completed = subprocess.run(command, env=env, check=False)  # noqa: S603 argv built above, no shell
    raise typer.Exit(completed.returncode)
