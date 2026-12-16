"""Unit-of-measure services: conversion within a category.

Conversions form a directed graph per category: one stored direction is
enough, because the lookup derives the inverse and chains through
intermediate units (kg → g → t). Units of different categories never
convert — mixing mass and length is a data error, not a factor of one
(``ARCHITECTURE.md`` §20, issue #45).
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Mapping
from decimal import Decimal
from typing import TYPE_CHECKING, Final
from uuid import UUID

from erp_masterdata.errors import (
    MissingConversionError,
    UnknownUomError,
    UomCategoryError,
)

if TYPE_CHECKING:
    import asyncpg

__all__ = [
    "UOM_SERVICE",
    "UomService",
    "active_uom_symbols",
    "convert_uom",
    "resolve_factor",
]

#: Service name other modules ask the registry for (``ARCHITECTURE.md`` §10.7).
UOM_SERVICE: Final = "masterdata.uom"

#: One graph node: the unit's category plus ``(neighbour, factor)`` edges.
GraphNode = tuple[str, tuple[tuple[UUID, Decimal], ...]]

#: Conversion graph: unit id → (category, outgoing edges).
ConversionGraph = Mapping[UUID, GraphNode]


def resolve_factor(graph: ConversionGraph, *, from_uom: UUID, to_uom: UUID) -> Decimal:
    """Multiply a ``from_uom`` quantity by this to get ``to_uom``.

    Breadth-first over the stored directions (each edge also walks
    backwards with the inverse factor) while staying inside the source
    unit's category. Cycles terminate through the visited set; a target in
    another category raises :class:`UomCategoryError`, an unreachable
    target :class:`MissingConversionError`.
    """
    if from_uom == to_uom:
        return Decimal(1)
    source = graph.get(from_uom)
    if source is None:
        raise UnknownUomError(f"Unknown unit {from_uom} for this tenant.")
    category = source[0]
    target = graph.get(to_uom)
    if target is not None and target[0] != category:
        raise UomCategoryError("Units live in different categories and never convert.")
    adjacency: dict[UUID, list[tuple[UUID, Decimal]]] = {}
    for unit_id, (_, edges) in graph.items():
        for neighbour, factor in edges:
            adjacency.setdefault(unit_id, []).append((neighbour, factor))
            adjacency.setdefault(neighbour, []).append((unit_id, Decimal(1) / factor))
    queue: deque[tuple[UUID, Decimal]] = deque([(from_uom, Decimal(1))])
    visited = {from_uom}
    while queue:
        current, factor = queue.popleft()
        if current == to_uom:
            return factor
        for neighbour, edge in adjacency.get(current, ()):
            if neighbour in visited:
                continue
            node = graph.get(neighbour)
            if node is not None and node[0] != category:
                continue
            visited.add(neighbour)
            queue.append((neighbour, factor * edge))
    if target is None:
        raise UnknownUomError(f"Unknown unit {to_uom} for this tenant.")
    raise MissingConversionError("No conversion path connects these units.")


async def convert_uom(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    quantity: Decimal | str | int,
    from_uom: UUID,
    to_uom: UUID,
) -> Decimal:
    """Convert ``quantity`` between two units of the same category.

    Loads the tenant's active conversions once, then resolves through
    :func:`resolve_factor`. Quantities stay :class:`~decimal.Decimal`;
    a float argument is rejected like in :mod:`erp_masterdata.money`.
    """
    if isinstance(quantity, float):
        raise MissingConversionError(
            f"Invalid quantity {quantity!r}: float arithmetic loses precision,"
            " pass Decimal instead."
        )
    amount = quantity if isinstance(quantity, Decimal) else Decimal(str(quantity))
    if from_uom == to_uom:
        return amount
    rows = await connection.fetch(
        "select c.from_uom, c.to_uom, c.factor, f.category as from_category,"
        " t.category as to_category from masterdata.uom_conversion c"
        " join masterdata.uom f on f.id = c.from_uom"
        " and f.tenant_id = c.tenant_id and f.deleted_at is null"
        " join masterdata.uom t on t.id = c.to_uom"
        " and t.tenant_id = c.tenant_id and t.deleted_at is null"
        " where c.tenant_id = $1 and c.deleted_at is null",
        tenant_id,
    )
    units = await connection.fetch(
        "select id, category from masterdata.uom where tenant_id = $1 and deleted_at is null",
        tenant_id,
    )
    graph: dict[UUID, GraphNode] = {
        UUID(str(row["id"])): (str(row["category"]), ()) for row in units
    }
    for row in rows:
        if str(row["from_category"]) != str(row["to_category"]):
            raise UomCategoryError("A stored conversion connects two categories; fix the data.")
        source = UUID(str(row["from_uom"]))
        node = graph.get(source)
        if node is None:  # pragma: no cover - join keeps rows consistent
            continue
        graph[source] = (
            node[0],
            (*node[1], (UUID(str(row["to_uom"])), Decimal(row["factor"]))),
        )
    if from_uom not in graph:
        raise UnknownUomError(f"Unknown unit {from_uom} for this tenant.")
    if to_uom not in graph:
        raise UnknownUomError(f"Unknown unit {to_uom} for this tenant.")
    return amount * resolve_factor(graph, from_uom=from_uom, to_uom=to_uom)


async def active_uom_symbols(
    connection: asyncpg.Connection, *, tenant_id: UUID, symbols: Iterable[str]
) -> frozenset[str]:
    """The subset of ``symbols`` that name an active unit, in one query."""
    wanted = sorted({str(symbol) for symbol in symbols if symbol})
    if not wanted:
        return frozenset()
    rows = await connection.fetch(
        "select symbol from masterdata.uom"
        " where tenant_id = $1 and symbol = any($2::text[]) and active and deleted_at is null",
        tenant_id,
        wanted,
    )
    return frozenset(str(row["symbol"]) for row in rows)


class UomService:
    """Registry service behind ``masterdata.uom`` (``ARCHITECTURE.md`` §10.7).

    Thin async facade over :func:`convert_uom` and
    :func:`active_uom_symbols` so other modules call one named service
    instead of querying ``masterdata`` tables. An internal service: it
    answers validation and conversion questions, never returns records to
    a user.
    """

    async def active_symbols(
        self, connection: asyncpg.Connection, *, tenant_id: UUID, symbols: Iterable[str]
    ) -> frozenset[str]:
        """Which ``symbols`` are active units (see :func:`active_uom_symbols`)."""
        return await active_uom_symbols(connection, tenant_id=tenant_id, symbols=symbols)

    async def convert(
        self,
        connection: asyncpg.Connection,
        *,
        tenant_id: UUID,
        quantity: Decimal | str | int,
        from_uom: UUID,
        to_uom: UUID,
    ) -> Decimal:
        """Convert ``quantity`` between units (see :func:`convert_uom`)."""
        return await convert_uom(
            connection,
            tenant_id=tenant_id,
            quantity=quantity,
            from_uom=from_uom,
            to_uom=to_uom,
        )
