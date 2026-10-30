"""Module SQL migration runner with checksums (ARCHITECTURE.md §9.5, issue #19).

Applies ``modules/<name>/migrations/*.sql`` once per database, tracked in
``meta.module_migrations (module, filename, checksum, applied_at)``. The
checksum is the SHA-256 of the raw file bytes (normalized nothing, so a
line-ending change counts as an edit) and is recorded in the same
transaction as the migration's SQL.

Behavior:

- A repeat run with no new files and no edits is a silent no-op.
- A file whose bytes no longer match its recorded checksum raises
  :class:`MigrationChecksumError` naming the module, the file, and both
  hashes, before any other migration is applied.
- Rows applied before checksums existed (null checksum) adopt the current
  file's hash on the next run instead of failing.
- A file removed from disk after being applied is reported in
  :attr:`MigrationResult.warnings`, not treated as an error.
- Concurrent installers serialize on a session-level advisory lock keyed by
  :data:`MIGRATION_LOCK_KEY`, so two installers can never double-apply.

Calls in dependency order come from the caller (the CLI resolves them with
:func:`erp_core.modules.resolver.resolve`); filenames always run in sorted
order within a module.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import asyncpg

from erp_core.modules.errors import ModuleError

__all__ = [
    "MIGRATION_LOCK_KEY",
    "MigrationChecksumError",
    "MigrationResult",
    "apply_module_migrations",
    "ensure_migrations_table",
    "migration_files",
    "read_applied",
    "sha256_bytes",
    "sha256_file",
    "verify_module_migrations",
]

#: Session-level advisory lock serializing module-migration installers per
#: database. Fixed and arbitrary, but distinct from the worker scheduler
#: leadership key (``SCHEDULER_LOCK_KEY = 939472``).
MIGRATION_LOCK_KEY: Final[int] = 939407


class MigrationChecksumError(ModuleError):
    """An applied migration file was edited after the fact.

    Raised before any other migration is applied. Attributes carry the
    module, the filename, and both hashes; the message renders all of them
    so the operator can diff the file against the applied version.
    """

    def __init__(self, *, module: str, filename: str, recorded: str, current: str) -> None:
        """Capture the tampered file's identity and both checksums."""
        self.module = module
        self.filename = filename
        self.recorded_checksum = recorded
        self.current_checksum = current
        super().__init__(
            f"module {module!r}: migration {filename!r} was modified after it was"
            f" applied (recorded sha256 {recorded}, file sha256 {current});"
            " refusing to apply anything. Restore the file to its applied"
            " contents, then re-run."
        )


@dataclass(frozen=True, slots=True)
class MigrationResult:
    """Outcome of :func:`apply_module_migrations` for one module."""

    module: str
    applied: tuple[str, ...]
    warnings: tuple[str, ...]
    total_files: int


def sha256_bytes(data: bytes) -> str:
    """SHA-256 hex digest of raw bytes (normalized nothing)."""
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    """SHA-256 hex digest of a migration file's raw bytes."""
    return sha256_bytes(path.read_bytes())


def migration_files(migrations_dir: Path) -> list[Path]:
    """Migration ``*.sql`` files in apply order (sorted by filename)."""
    if not migrations_dir.is_dir():
        return []
    return sorted(migrations_dir.glob("*.sql"), key=lambda path: path.name)


async def ensure_migrations_table(conn: asyncpg.Connection) -> None:
    """Create ``meta.module_migrations`` hardened, or heal older copies.

    New tables are created with the checksum column; tables created by
    older installers gain the nullable column and the checksum-shape
    check constraint. RLS stays forced with the engine-only policy and no
    client grants (same posture as ``supabase/migrations/0011_*``).
    """
    await conn.execute(
        """
        create table if not exists meta.module_migrations (
          module text not null,
          filename text not null,
          checksum text,
          applied_at timestamptz not null default now(),
          primary key (module, filename),
          constraint ck_module_migrations_checksum
            check (checksum is null or checksum ~ '^[0-9a-f]{64}$')
        )
        """
    )
    await conn.execute("alter table meta.module_migrations add column if not exists checksum text")
    await conn.execute(
        "alter table meta.module_migrations drop constraint if exists ck_module_migrations_checksum"
    )
    await conn.execute(
        "alter table meta.module_migrations"
        " add constraint ck_module_migrations_checksum"
        " check (checksum is null or checksum ~ '^[0-9a-f]{64}$')"
    )
    await conn.execute("alter table meta.module_migrations enable row level security")
    await conn.execute("alter table meta.module_migrations force row level security")
    await conn.execute("drop policy if exists engine_all on meta.module_migrations")
    await conn.execute(
        "create policy engine_all on meta.module_migrations"
        " for all to erp_engine using (true) with check (true)"
    )
    await conn.execute(
        "grant select, insert, update, delete on meta.module_migrations to erp_engine"
    )
    await conn.execute("revoke all on meta.module_migrations from public, anon, authenticated")


async def read_applied(conn: asyncpg.Connection, module: str) -> dict[str, str | None]:
    """Recorded ``{filename: checksum}`` for ``module`` (null = pre-checksum row)."""
    applied: dict[str, str | None] = {}
    rows = await conn.fetch(
        "select filename, checksum from meta.module_migrations where module = $1", module
    )
    for row in rows:
        raw: object = row["checksum"]
        applied[str(row["filename"])] = None if raw is None else str(raw)
    return applied


async def verify_module_migrations(
    conn: asyncpg.Connection, modules: Sequence[tuple[str, Path]]
) -> None:
    """Fail fast on any tampered file across ``modules``, writing nothing.

    Called once for every targeted module before anything is applied, so a
    tampered file later in dependency order blocks earlier modules' new
    migrations too (the per-module check inside
    :func:`apply_module_migrations` stays for direct library callers).
    Rows with a null checksum (applied before checksums existed) are
    skipped here; they are adopted, not rejected, at apply time.
    """
    await conn.execute("select pg_advisory_lock($1)", MIGRATION_LOCK_KEY)
    try:
        await ensure_migrations_table(conn)
        for module, migrations_dir in modules:
            digests = {
                path.name: sha256_bytes(path.read_bytes())
                for path in migration_files(migrations_dir)
            }
            applied = await read_applied(conn, module)
            for name in sorted(digests):
                recorded = applied.get(name)
                if recorded is not None and recorded != digests[name]:
                    raise MigrationChecksumError(
                        module=module,
                        filename=name,
                        recorded=recorded,
                        current=digests[name],
                    )
    finally:
        await conn.execute("select pg_advisory_unlock($1)", MIGRATION_LOCK_KEY)


async def apply_module_migrations(
    conn: asyncpg.Connection, module: str, migrations_dir: Path
) -> MigrationResult:
    """Apply pending migrations for one module, checksummed and lock-serialized.

    Verifies every on-disk file against its recorded checksum first, so a
    tampered file fails before anything else is applied; then adopts null
    checksums (pre-checksum rows) and applies new files in filename order,
    each in the same transaction as its ledger row.
    """
    await conn.execute("select pg_advisory_lock($1)", MIGRATION_LOCK_KEY)
    try:
        await ensure_migrations_table(conn)
        files = migration_files(migrations_dir)
        contents = {path.name: path.read_bytes() for path in files}
        digests = {name: sha256_bytes(data) for name, data in contents.items()}
        applied = await read_applied(conn, module)

        for name in sorted(digests):
            recorded = applied.get(name)
            if recorded is not None and recorded != digests[name]:
                raise MigrationChecksumError(
                    module=module,
                    filename=name,
                    recorded=recorded,
                    current=digests[name],
                )

        warnings = tuple(
            f"module {module!r}: previously applied migration {name!r} is missing"
            f" from {migrations_dir}; leaving its ledger row untouched"
            for name in sorted(applied)
            if name not in digests
        )

        for name in sorted(digests):
            if name in applied and applied[name] is None:
                await conn.execute(
                    "update meta.module_migrations set checksum = $1"
                    " where module = $2 and filename = $3",
                    digests[name],
                    module,
                    name,
                )

        fresh = [name for name in sorted(digests) if name not in applied]
        for name in fresh:
            async with conn.transaction():
                await conn.execute(contents[name].decode("utf-8"))
                await conn.execute(
                    "insert into meta.module_migrations (module, filename, checksum)"
                    " values ($1, $2, $3)",
                    module,
                    name,
                    digests[name],
                )
        return MigrationResult(
            module=module, applied=tuple(fresh), warnings=warnings, total_files=len(files)
        )
    finally:
        await conn.execute("select pg_advisory_unlock($1)", MIGRATION_LOCK_KEY)
