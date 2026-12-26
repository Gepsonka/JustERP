"""Find documents whose ``docstatus`` and ``workflow_state`` disagree (issue #410).

``erp metadata workflow-states`` compares every document of an entity with an
active workflow against that workflow, per tenant. It only reads. Disagreement
comes from a workflow that was added or changed while documents existed, or
from a write that went past the workflow.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import asyncpg
import typer
from erp_core import errors
from erp_core.db import CheckedConnection, EngineTransaction, resolve_database_url
from erp_core.metadata.compiler import CompiledEntity, get_compiled_entity
from erp_core.metadata.patches import PatchError
from erp_core.metadata.workflows import cancels_by_transition
from erp_core.schema import quote_identifier

__all__ = ["Disagreement", "find_disagreements", "workflow_states"]

#: What the engine does with a document in this position, per ``docstatus``.
_EFFECT = {
    0: "treated as in the workflow's initial state",
    1: "only the workflow's cancelling actions are open",
    2: "read-only; an amendment starts the workflow from the beginning",
}
#: A submitted document whose workflow has no cancelled state.
_PLAIN_CANCEL = "only the plain cancel is open, with the cancel right"


@dataclass(frozen=True, slots=True)
class Disagreement:
    """One document whose lifecycle state the workflow does not know."""

    tenant: str
    entity: str
    document_id: UUID
    name: str
    docstatus: int
    workflow_state: str | None
    #: Whether the workflow has cancelling transitions of its own.
    workflow_cancels: bool

    def render(self) -> str:
        """One report line."""
        state = "no state" if self.workflow_state is None else f"state {self.workflow_state!r}"
        plain = self.docstatus == 1 and not self.workflow_cancels
        effect = _PLAIN_CANCEL if plain else _EFFECT[self.docstatus]
        return (
            f"{self.tenant}: {self.entity} {self.name} ({self.document_id}):"
            f" docstatus {self.docstatus} with {state}; {effect}"
        )


def workflow_states(
    tenant: str = typer.Option("", "--tenant", help="Only check the tenant with this slug"),
    database_url: str = typer.Option(
        "", "--database-url", envvar="DATABASE_URL", help="Postgres URL (platform owner)"
    ),
) -> None:
    """List documents whose docstatus and workflow state disagree (read-only).

    Exits with 0 when every document agrees, 1 when some disagree or an
    entity's metadata does not compile, and 2 for an unknown tenant.
    """
    url = resolve_database_url(database_url)
    try:
        found, broken = asyncio.run(find_disagreements(url, tenant or None))
    except errors.NotFound as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    for line in broken:
        typer.echo(f"FAIL {line}")
    for item in found:
        typer.echo(item.render())
    if found:
        typer.echo(f"{len(found)} document(s) disagree with their workflow")
    if broken:
        typer.echo(f"{len(broken)} entity definition(s) do not compile and were not checked")
    if found or broken:
        raise typer.Exit(code=1)
    typer.echo("every document agrees with its workflow")


async def find_disagreements(
    database_url: str, tenant_slug: str | None = None
) -> tuple[list[Disagreement], list[str]]:
    """The disagreeing documents, and the entities whose metadata does not compile."""
    connection = await asyncpg.connect(database_url, connection_class=CheckedConnection)
    try:
        async with connection.transaction(isolation="repeatable_read", readonly=True):
            tenants = await connection.fetch(
                "SELECT id, slug FROM core.tenant WHERE $1::text IS NULL OR slug = $1"
                " ORDER BY slug",
                tenant_slug,
            )
            if tenant_slug is not None and not tenants:
                raise errors.NotFound(f"no tenant with the slug {tenant_slug!r}")
            found: list[Disagreement] = []
            broken: list[str] = []
            for tenant in tenants:
                tx = EngineTransaction(connection, tenant_id=tenant["id"])
                await _check_tenant(tx, str(tenant["slug"]), found, broken)
            return found, broken
    finally:
        await connection.close()


async def _check_tenant(
    tx: EngineTransaction, slug: str, found: list[Disagreement], broken: list[str]
) -> None:
    entities = await tx.connection.fetch(
        "SELECT e.key FROM meta.entity e WHERE e.is_active AND NOT coalesce(e.is_child, false)"
        " AND (EXISTS (SELECT 1 FROM meta.workflow w WHERE w.entity_key = e.key AND w.is_active)"
        " OR EXISTS (SELECT 1 FROM meta.customization c WHERE c.tenant_id = $1"
        " AND c.target = e.key AND c.kind = 'workflow')) ORDER BY e.key",
        tx.tenant_id,
    )
    for row in entities:
        key = str(row["key"])
        try:
            entity, _ = await get_compiled_entity(tx, tenant_id=tx.tenant_id, entity_key=key)
        except (errors.ValidationError, PatchError) as exc:
            broken.append(f"{slug}: {key}: {exc}")
            continue
        if entity.workflow_problem is not None:
            broken.append(f"{slug}: {key}: approvals blocked: {entity.workflow_problem}")
        elif entity.workflow:
            found.extend(await _check_entity(tx, slug, entity, entity.workflow))


async def _check_entity(
    tx: EngineTransaction, slug: str, entity: CompiledEntity, workflow: Mapping[str, Any]
) -> list[Disagreement]:
    """The documents of one entity that sit in none of the workflow's states.

    No state is right for a draft (it starts in the initial state) and for a
    ``docstatus`` the workflow has no state for (a plain cancel).
    """
    states = [(str(state["name"]), int(state["docstatus"])) for state in workflow["states"]]
    schema, _, table = entity.table.partition(".")
    rows = await tx.connection.fetch(
        "SELECT d.id, d.name, d.docstatus, d.workflow_state"  # noqa: S608 quoted, from the catalog
        f" FROM {quote_identifier(schema)}.{quote_identifier(table)} d"
        " WHERE d.tenant_id = $1 AND d.deleted_at IS NULL AND NOT CASE"
        " WHEN d.workflow_state IS NULL"
        " THEN d.docstatus = 0 OR NOT (d.docstatus = ANY($3::int[]))"
        " ELSE EXISTS (SELECT 1 FROM unnest($2::text[], $3::int[]) AS s(state, docstatus)"
        " WHERE s.state = d.workflow_state AND s.docstatus = d.docstatus) END"
        " ORDER BY d.name",
        tx.tenant_id,
        [name for name, _ in states],
        [docstatus for _, docstatus in states],
    )
    return [
        Disagreement(
            tenant=slug,
            entity=entity.key,
            document_id=row["id"],
            name=str(row["name"]),
            docstatus=row["docstatus"],
            workflow_state=row["workflow_state"],
            workflow_cancels=cancels_by_transition(workflow),
        )
        for row in rows
    ]
