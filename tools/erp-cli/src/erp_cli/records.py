"""``erp records``: the records of entities that companies made in the app (ADR 0016)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

import asyncpg
import typer
from erp_core import errors
from erp_core.custom_entities.applied import applied_entities
from erp_core.custom_entities.upkeep import (
    Difference,
    Duplicate,
    find_differences,
    finish_fill,
    refill_portion,
)
from erp_core.db import CheckedConnection, EngineTransaction, resolve_database_url

__all__ = ["records_app"]

records_app = typer.Typer(name="records", help="Records of entities made in the app")


@records_app.callback()
def _records() -> None:
    """Keep ``records`` a group: Typer turns an app with one command into that command."""


@records_app.command("check")
def check(
    tenant: str = typer.Option("", "--tenant", help="Only check the tenant with this slug"),
    repair: bool = typer.Option(False, "--repair", help="Fill wrong copies from the records"),
    database_url: str = typer.Option(
        "", "--database-url", envvar="DATABASE_URL", help="Postgres URL (platform owner)"
    ),
) -> None:
    """Compare what lists filter and sort by with the records themselves.

    The worker does the same every night. Exits with 0 when everything agrees or
    was repaired, 1 when something is different, and 2 for an unknown tenant. Two
    records with the same value of a unique field cannot be repaired here: the
    command names one of them, goes on with the others and exits with 1.
    """
    url = resolve_database_url(database_url)
    try:
        found, duplicates = asyncio.run(_check(url, tenant or None, repair=repair))
    except errors.NotFound as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    for slug, item in found:
        typer.echo(
            f"{slug}: {item.entity}: {item.records} record(s) with another"
            f" {item.field} in {item.column} than in the record"
            if item.field
            else f"{slug}: {item.entity}: {item.records} record(s) with a value in"
            f" {item.column}, which no field has"
        )
    for slug, same in duplicates:
        typer.echo(
            f"{slug}: {same.entity} {same.record}: another record has the same {same.field}."
            " Change one of them and repair again",
            err=True,
        )
    if not found:
        typer.echo("every list agrees with its records")
    elif repair:
        typer.echo("repaired from the records" + (", except these" if duplicates else ""))
        if duplicates:
            raise typer.Exit(code=1)
    else:
        typer.echo("run again with --repair to fill them from the records")
        raise typer.Exit(code=1)


async def _check(
    database_url: str, tenant_slug: str | None, *, repair: bool
) -> tuple[list[tuple[str, Difference]], list[tuple[str, Duplicate]]]:
    connection = await asyncpg.connect(database_url, connection_class=CheckedConnection)
    try:
        tenants = await connection.fetch(
            "SELECT id, slug FROM core.tenant WHERE $1::text IS NULL OR slug = $1 ORDER BY slug",
            tenant_slug,
        )
        if tenant_slug is not None and not tenants:
            raise errors.NotFound(f"no tenant with the slug {tenant_slug!r}")
        found: list[tuple[str, Difference]] = []
        duplicates: list[tuple[str, Duplicate]] = []
        for tenant in tenants:
            async with _transaction(connection, tenant["id"]) as tx:
                differences = await find_differences(tx.connection, tenant_id=tenant["id"])
            found += [(str(tenant["slug"]), item) for item in differences]
            if repair:
                left = await _repair(connection, tenant["id"])
                duplicates += [(str(tenant["slug"]), item) for item in left]
        return found, duplicates
    finally:
        await connection.close()


async def _repair(connection: CheckedConnection, tenant_id: UUID) -> list[Duplicate]:
    """Go through every record of the tenant; those that still have another's value."""
    async with _transaction(connection, tenant_id) as tx:
        entities = await applied_entities(tx.connection, tenant_id=tenant_id)
    left: list[Duplicate] = []
    for entity in entities.values():
        duplicates = await _refill(connection, tenant_id, entity.id)
        if duplicates:  # a wrong copy of a later record may have been in the way
            duplicates = await _refill(connection, tenant_id, entity.id)
        left += duplicates
        async with _transaction(connection, tenant_id) as tx:
            await finish_fill(tx.connection, tenant_id=tenant_id, entity_id=entity.id)
    return left


async def _refill(
    connection: CheckedConnection, tenant_id: UUID, entity_id: UUID
) -> list[Duplicate]:
    """One pass over the records of an entity, a portion at a time."""
    duplicates: list[Duplicate] = []
    after: UUID | None = UUID(int=0)
    while after is not None:
        async with _transaction(connection, tenant_id) as tx:
            portion = await refill_portion(
                tx.connection, tenant_id=tenant_id, entity_id=entity_id, after=after
            )
        duplicates += portion.duplicates
        after = portion.last
    return duplicates


@asynccontextmanager
async def _transaction(
    connection: CheckedConnection, tenant_id: UUID
) -> AsyncIterator[EngineTransaction]:
    async with connection.transaction():
        yield EngineTransaction(connection, tenant_id=tenant_id)
