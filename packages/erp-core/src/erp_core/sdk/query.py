"""SQL building blocks for module queries the generic list cannot express.

Aggregates, dashboards and report builders (``erp_reporting``, the CRM
customer summary) compose their own ``SELECT`` on ``tx.connection``; these
blocks keep such a query inside the engine's rules: tenant and record-rule
scope (:func:`record_clause`, :func:`compile_list_filter`,
:func:`sees_every_row`), field
permissions (:func:`readable_names`, :func:`strip_unreadable`), validated
identifiers from metadata only (:func:`read_spec`, :func:`split_table`,
:func:`check_identifier`) and bound values (:func:`offset_placeholders`).
Part of the module SDK (:mod:`erp_core.sdk`, issue #347); the engine
implements them (:class:`erp_core.sdk.backend.EngineBackend`).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from erp_core.data.pages import EVERYTHING, PagePart, Reached, page_sql
from erp_core.sdk.backend import AmountCurrency, ReadSpec, SortPlan, WriteSpec, engine_backend

if TYPE_CHECKING:
    from uuid import UUID

    from erp_core.db import EngineTransaction
    from erp_core.engine import EngineHandle
    from erp_core.filters import FilterField
    from erp_core.metadata.compiler import CompiledEntity
    from erp_core.permissions import PermissionBundle

__all__ = [
    "EVERYTHING",
    "OTHER_KEY",
    "AmountCurrency",
    "PagePart",
    "Reached",
    "aggregate_sql",
    "amount_currency",
    "check_identifier",
    "compile_list_filter",
    "date_groups",
    "filter_fields",
    "link_labels",
    "offset_placeholders",
    "page_sql",
    "places_sql",
    "qualified",
    "read_spec",
    "readable_names",
    "readable_standard_fields",
    "record_clause",
    "resolve_group_field",
    "resolve_link_column",
    "resolve_measure_field",
    "resolve_sort",
    "row_to_document",
    "sees_every_row",
    "split_table",
    "strip_unreadable",
    "text_label",
]

#: Reserved group key of the folded tail ("other") group in aggregates.
OTHER_KEY = "__other__"


async def read_spec(
    tx: EngineTransaction, tenant_id: UUID, entity_key: str, *, alias: str | None = None
) -> tuple[ReadSpec, str]:
    """Compiled spec of ``entity_key`` plus its readable ``SELECT`` column list.

    A query that renames the table (``FROM … AS "alias"``) says so here: the
    filters, sorts and link columns made for this spec then use that name. Pass
    ``table_alias=bundle.alias`` to :func:`record_clause`, which takes no spec.
    Metadata only: enforce grants yourself (:func:`erp_core.sdk.ensure_any_grant`).
    """
    return await engine_backend().read_spec(tx, tenant_id, entity_key, alias=alias)


def readable_standard_fields() -> frozenset[str]:
    """Standard columns every readable document carries (``id``, ``name``, ...)."""
    return engine_backend().readable_standard_fields()


def check_identifier(kind: str, value: str) -> str:
    """Validate a SQL identifier taken from metadata (``IntegrationError`` otherwise)."""
    return engine_backend().check_identifier(kind, value)


def split_table(table: str) -> tuple[str, str]:
    """``schema.table`` (from compiled metadata) into its validated parts."""
    return engine_backend().split_table(table)


def qualified(spec: ReadSpec) -> str:
    """What a statement reads a read spec's records ``FROM``; an alias may follow.

    The quoted ``"schema"."table"``, or a query in brackets for an entity made in
    the app. Name columns alone or by an alias, never by the table.
    """
    return engine_backend().qualified(spec)


def offset_placeholders(sql: str, offset: int) -> str:
    """Shift ``$n`` placeholders by ``offset`` to append a fragment to a query."""
    return engine_backend().offset_placeholders(sql, offset)


def filter_fields(spec: WriteSpec, *, table_alias: str | None = None) -> dict[str, FilterField]:
    """Filterable fields of an entity for :func:`erp_core.filters.compile_filter`."""
    return engine_backend().filter_fields(spec, table_alias=table_alias)


def row_to_document(row: Any, spec: WriteSpec) -> dict[str, Any]:
    """A fetched entity row as an API document (custom fields folded in).

    A stored custom value that does not fit its field's type is ``None``;
    ``spec`` tells the types (required since SDK 1.16.0).
    """
    return engine_backend().row_to_document(row, spec)


async def record_clause(
    engine: EngineHandle,
    bundle: PermissionBundle,
    spec: WriteSpec,
    entity_key: str,
    right: str,
    *,
    offset: int,
    table_alias: str | None = None,
    roles: Sequence[str] | None = None,
    user_id: UUID | str | None = None,
) -> tuple[str | None, list[Any]]:
    """Record-rule ``WHERE`` fragment for ``right`` and its values.

    ``None`` when no rule restricts the caller; placeholders start after
    ``offset`` so the fragment appends to a query with bound values.
    """
    return await engine_backend().record_clause(
        engine,
        bundle,
        spec,
        entity_key,
        right,
        offset=offset,
        table_alias=table_alias,
        roles=roles,
        user_id=user_id,
    )


async def sees_every_row(engine: EngineHandle, entity_key: str) -> bool:
    """Whether no access rule can hide a document of ``entity_key`` from the caller.

    Ask this before a query that cannot carry :func:`record_clause` (an
    aggregate over hand-written SQL) and refuse when it is ``False``. Rows of
    a child type count as hidden when documents of a parent type can be.
    """
    return await engine_backend().sees_every_row(engine, entity_key)


def readable_names(
    bundle: PermissionBundle,
    *,
    engine: EngineHandle,
    entity_key: str,
    spec: WriteSpec,
    compiled: CompiledEntity,
) -> set[str]:
    """Fields the caller may read on ``entity_key`` (field permissions applied)."""
    return engine_backend().readable_names(
        bundle, engine=engine, entity_key=entity_key, spec=spec, compiled=compiled
    )


def strip_unreadable(document: dict[str, Any], *, readable: set[str]) -> dict[str, Any]:
    """Drop fields outside ``readable`` (standard fields always stay)."""
    return engine_backend().strip_unreadable(document, readable=readable)


async def compile_list_filter(
    engine: EngineHandle, *, bundle: ReadSpec, grants: PermissionBundle, filters: str | None
) -> tuple[str | None, list[Any]]:
    """The list filter DSL (JSON) compiled to SQL with local ``$n`` placeholders."""
    return await engine_backend().compile_list_filter(
        engine, bundle=bundle, grants=grants, filters=filters
    )


async def resolve_sort(
    engine: EngineHandle, *, bundle: ReadSpec, grants: PermissionBundle, order_by: str | None
) -> SortPlan:
    """The ``order_by`` parameter (``field`` or ``-link.field``) as a sort plan."""
    return await engine_backend().resolve_sort(
        engine, bundle=bundle, grants=grants, order_by=order_by
    )


async def resolve_link_column(
    engine: EngineHandle, *, bundle: ReadSpec, grants: PermissionBundle, name: str
) -> tuple[str, list[Any]]:
    """The value of ``link.field`` as a SQL expression with local ``$n`` placeholders.

    Rights apply as in a filter by the same path. The value is ``NULL`` where
    the caller may not see the linked document.
    """
    return await engine_backend().resolve_link_column(
        engine, bundle=bundle, grants=grants, name=name
    )


async def amount_currency(
    engine: EngineHandle, *, bundle: ReadSpec, grants: PermissionBundle, name: str
) -> AmountCurrency | None:
    """In which currency the amounts of ``name`` are (since SDK 1.20.0).

    ``name`` is a field of ``bundle`` or ``link.field``; ``None`` when it holds
    no amounts. Whoever sums, averages, compares or sorts amounts groups by
    ``sql`` when ``kind`` is ``field``: amounts in two currencies have no sum.
    400 when the caller may not read the currency.
    """
    return await engine_backend().amount_currency(engine, bundle=bundle, grants=grants, name=name)


def places_sql(lines: str, *, by_date: bool, measure: str, split: bool) -> str:
    """Rank the groups of a query with one line per group and currency (since SDK 1.20.0).

    ``lines`` is a ``SELECT`` of ``gkey``, ``ccy``, ``v0`` (the first measure,
    made with ``measure``) and what else you need. The result has ``place``
    too, which all lines of a group share: the newest date is first, or the
    largest group. ``split`` says that ``v0`` is in the currency ``ccy``; then
    only amounts in one currency are compared, and the best place counts.
    """
    return engine_backend().places_sql(lines, by_date=by_date, measure=measure, split=split)


def aggregate_sql(measure: str, value_expr: str | None) -> tuple[str, str, str | None]:
    """``(group SELECT, total SELECT, HAVING)`` SQL for one measure."""
    return engine_backend().aggregate_sql(measure, value_expr)


def date_groups(*, rows: list[Any], bucket: str) -> list[dict[str, Any]]:
    """Chronological date groups from ``gkey``/``gval`` rows (NULL bucket last)."""
    return engine_backend().date_groups(rows=rows, bucket=bucket)


async def link_labels(engine: EngineHandle, *, target_key: str, keys: list[str]) -> dict[str, str]:
    """Display labels of the link targets in ``keys`` the caller may read."""
    return await engine_backend().link_labels(engine, target_key=target_key, keys=keys)


def resolve_group_field(
    *, entity_key: str, spec: WriteSpec, readable: set[str], group_by: str, bucket: str | None
) -> tuple[str, str, bool]:
    """Validate ``group_by``; return ``(expression, field type, is_date)``."""
    return engine_backend().resolve_group_field(
        entity_key=entity_key, spec=spec, readable=readable, group_by=group_by, bucket=bucket
    )


def resolve_measure_field(
    *, entity_key: str, spec: WriteSpec, readable: set[str], measure: str, field: str | None
) -> tuple[str, str] | None:
    """Validate ``measure``/``field``; ``(expression, field type)``, ``None`` for count."""
    return engine_backend().resolve_measure_field(
        entity_key=entity_key, spec=spec, readable=readable, measure=measure, field=field
    )


def text_label(*, field_type: str, key: str | None, link_names: dict[str, str]) -> str:
    """Display label of one group key (link targets through ``link_names``)."""
    return engine_backend().text_label(field_type=field_type, key=key, link_names=link_names)
