"""Append-only ledger framework (``ARCHITECTURE.md`` §20, issue #46).

The kernel's mechanism for stock and general ledgers; the kernel itself
ships no ledger tables. A module declares a ledger in its entity YAML
(``ledger: {dimensions, amounts, allow_negative}``), wires the entry table
with ``core.apply_ledger_standards`` and creates the generated
``<table>_balance`` cache in its migration, then posts through this
module only. Ledgers whose rows carry voucher details beyond dimensions
and amounts (the general ledger's posting date, currency and party,\
issue #59) declare those as ordinary stored-column fields: they travel
on :class:`LedgerEntry` as ``extra``, ride the INSERT in the same
transaction, and are copied onto reversals — but they never enter the
balance cache, which sums the declared amounts per dimension only.

- :func:`post_entries` is the single write path: it validates dimensions
  and amounts, refuses postings that would drive a balance below zero
  (unless the entity sets ``allow_negative: true``), and updates the
  balance cache in the same transaction. Concurrent postings on one
  dimension are serialised with a per-dimension advisory lock.
- :func:`reverse_entries` cancels a source document by appending negated
  entries linked to the originals (``reversal_of``, ``is_reversal``),
  never UPDATE or DELETE. Reversing twice returns the existing reversal.
- :func:`rebuild_balances` recomputes every balance cache from its
  entries and reports drift (rows fixed). Balances are a cache: anything
  they hold can be rebuilt, exactly.

All three run inside the caller's transaction and never commit: the
trigger guard (migration ``0048``) rejects UPDATE/DELETE on ledger rows
for every role, and advisory locks are transaction-scoped, so a rollback
releases everything atomically. Every query is tenant-scoped; a source
document from another tenant reads as not found, never forbidden.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Final
from uuid import UUID

import asyncpg

from erp_core import errors
from erp_core.db import EngineConnection

__all__ = [
    "LedgerEntry",
    "LedgerRebuildResult",
    "LedgerReversal",
    "LedgerSpec",
    "RebuildReport",
    "post_entries",
    "rebuild_balances",
    "reverse_entries",
]

#: Amount fields must be numeric: the balance cache sums them.
_AMOUNT_TYPES: Final = frozenset({"int", "decimal", "currency", "percent", "quantity"})

#: Dimensions need a stored column to group and index on.
_NON_DIMENSION_TYPES: Final = frozenset({"table", "computed"})

#: Metadata field names are safe SQL identifiers when they match this.
_IDENTIFIER: Final = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

#: Columns the posting service manages (migration 0048 adds them).
_LINK_COLUMNS: Final = ("source_entity", "source_id", "reversal_of", "is_reversal")

#: SQL casts for voucher-detail (``extra``) columns by metadata field type
#: (issue #59): ``None`` params carry no type for asyncpg to infer, so
#: every extra placeholder is cast explicitly from the declared type.
_EXTRA_CASTS: Final = {
    "link": "uuid",
    "attachment": "uuid",
    "image": "uuid",
    "date": "date",
    "datetime": "timestamptz",
    "time": "time",
    "int": "bigint",
    "decimal": "numeric",
    "currency": "numeric",
    "percent": "numeric",
    "quantity": "numeric",
    "check": "boolean",
    "data": "text",
    "text": "text",
    "long_text": "text",
    "rich_text": "text",
    "select": "text",
    "multi_select": "text[]",
    "json": "jsonb",
}


@dataclass(frozen=True, slots=True)
class LedgerSpec:
    """One ledger entity resolved from the metadata catalog."""

    entity_key: str
    schema: str
    table: str
    balance_schema: str
    balance_table: str
    dimensions: tuple[str, ...]
    amounts: tuple[str, ...]
    allow_negative: bool
    extra_columns: tuple[str, ...] = ()
    extra_casts: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class LedgerEntry:
    """One posting line: dimension values plus amount values.

    ``extra`` carries voucher details (posting date, currency, party)
    for ledgers that declare stored-column fields beyond dimensions and
    amounts (issue #59): keys must name those fields, values ride the
    INSERT untouched. Ledgers without extra fields ignore it.
    """

    dimensions: Mapping[str, Any]
    amounts: Mapping[str, Any]
    extra: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class LedgerReversal:
    """One appended reversal row, linked to the entry it cancels."""

    id: UUID
    ledger_entity: str
    reversal_of: UUID
    dimensions: dict[str, Any]
    amounts: dict[str, Decimal]
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class LedgerRebuildResult:
    """Drift found and repaired for one ledger entity."""

    entity: str
    checked: int
    inserted: int
    updated: int
    deleted: int

    @property
    def fixed(self) -> int:
        """Rows written or removed to reproduce the cache exactly."""
        return self.inserted + self.updated + self.deleted


@dataclass(frozen=True, slots=True)
class RebuildReport:
    """Drift across every rebuilt ledger (empty when the cache is exact)."""

    entities: tuple[LedgerRebuildResult, ...] = field(default_factory=tuple)

    @property
    def fixed(self) -> int:
        """Total cache rows written or removed."""
        return sum(item.fixed for item in self.entities)


def _ident(name: str) -> str:
    """Quote a metadata field name as a SQL identifier (typo-safe DDL)."""
    if not _IDENTIFIER.match(name):
        raise errors.IntegrationError(f"ledger field {name!r} is not a valid column name")
    return f'"{name}"'


def _actor_expression() -> str:
    """Actor id for audit columns: the request user, or NULL for jobs."""
    return "nullif(current_setting('app.user_id', true), '')::uuid"


async def _take_locks(connection: EngineConnection, keys: Sequence[str]) -> None:
    """Hold transaction-scoped advisory locks, always in sorted order.

    Sorted acquisition keeps concurrent postings on overlapping dimension
    sets deadlock-free; ``pg_advisory_xact_lock`` releases everything on
    commit or rollback, so a failed posting never blocks the dimension.
    """
    for key in sorted(set(keys)):
        await connection.fetchval("SELECT pg_advisory_xact_lock(hashtextextended($1, 0))", key)


def _lock_keys(spec: LedgerSpec, tenant_id: UUID, combos: Sequence[Mapping[str, Any]]) -> list[str]:
    """Entity lock plus one sorted key per dimension combination."""
    keys = [f"ledger:{tenant_id}:{spec.entity_key}"]
    for combo in combos:
        keys.append(
            f"ledger:{tenant_id}:{spec.entity_key}:"
            + json.dumps(
                {name: str(combo[name]) for name in spec.dimensions},
                sort_keys=True,
                separators=(",", ":"),
                default=str,
            )
        )
    return keys


def _coerce_amount(value: Any, *, entity_key: str, field_name: str) -> Decimal:
    """Coerce a posted amount to Decimal, rejecting booleans and NaN."""
    if isinstance(value, bool):
        raise errors.ValidationError(
            f"{entity_key} amount {field_name!r} must be numeric, got {value!r}",
            field_errors=[{"field": field_name, "message": "must be numeric"}],
        )
    try:
        result = Decimal(str(value).strip())
    except (InvalidOperation, ValueError, AttributeError) as exc:
        raise errors.ValidationError(
            f"{entity_key} amount {field_name!r} must be numeric, got {value!r}",
            field_errors=[{"field": field_name, "message": "must be numeric"}],
        ) from exc
    if not result.is_finite():
        raise errors.ValidationError(
            f"{entity_key} amount {field_name!r} must be finite, got {value!r}",
            field_errors=[{"field": field_name, "message": "must be finite"}],
        )
    return result


def _check_entry(
    spec: LedgerSpec, entry: LedgerEntry, *, index: int
) -> tuple[dict[str, Any], dict[str, Decimal], dict[str, Any]]:
    """Validate one posting line: exact keys, present dimensions, Decimals."""
    entity_key = spec.entity_key
    dimensions = dict(entry.dimensions)
    amounts = dict(entry.amounts)
    extra = dict(entry.extra)
    missing = [name for name in spec.dimensions if name not in dimensions]
    unknown = sorted(set(dimensions) - set(spec.dimensions))
    if missing or unknown:
        raise errors.ValidationError(
            f"{entity_key} entry {index}: dimensions must be exactly"
            f" {list(spec.dimensions)} (missing {missing}, unknown {unknown})",
            field_errors=[{"field": "dimensions", "message": "must match the ledger dimensions"}],
        )
    for name in spec.dimensions:
        if dimensions[name] is None:
            raise errors.ValidationError(
                f"{entity_key} entry {index}: dimension {name!r} must have a value",
                field_errors=[{"field": name, "message": "this field is required"}],
            )
    missing_amounts = [name for name in spec.amounts if name not in amounts]
    unknown_amounts = sorted(set(amounts) - set(spec.amounts))
    if missing_amounts or unknown_amounts:
        raise errors.ValidationError(
            f"{entity_key} entry {index}: amounts must be exactly"
            f" {list(spec.amounts)} (missing {missing_amounts}, unknown {unknown_amounts})",
            field_errors=[{"field": "amounts", "message": "must match the ledger amounts"}],
        )
    coerced = {
        name: _coerce_amount(amounts[name], entity_key=entity_key, field_name=name)
        for name in spec.amounts
    }
    unknown_extra = sorted(set(extra) - set(spec.extra_columns))
    if unknown_extra:
        raise errors.ValidationError(
            f"{entity_key} entry {index}: extra fields must be among"
            f" {list(spec.extra_columns)} (unknown {unknown_extra})",
            field_errors=[{"field": "extra", "message": "unknown extra field"}],
        )
    for name in extra:
        _ident(name)
    return dimensions, coerced, extra


async def _resolve_spec(connection: EngineConnection, entity_key: str) -> LedgerSpec:
    """Load one ledger entity from the metadata catalog (base definition).

    Patch order and tenant customizations never move the ledger block
    (``sync._validate_ledger`` rejects those shapes), so the stored
    definition is authoritative for the write path.
    """
    row = await connection.fetchrow(
        "select table_name, definition, is_active from meta.entity where key = $1",
        entity_key,
    )
    if row is None or not bool(row["is_active"]):
        raise errors.NotFound(f"Unknown entity {entity_key!r}")
    definition = row["definition"]
    if isinstance(definition, str):
        definition = json.loads(definition)
    ledger = definition.get("ledger") if isinstance(definition, dict) else None
    if not isinstance(ledger, dict):
        raise errors.ValidationError(
            f"{entity_key!r} is not a ledger entity: post through the document write path",
            field_errors=[{"field": "ledger", "message": "entity has no ledger block"}],
        )
    dimensions = tuple(str(name) for name in ledger.get("dimensions", []))
    amounts = tuple(str(name) for name in ledger.get("amounts", []))
    if not dimensions or not amounts:
        raise errors.ValidationError(
            f"{entity_key!r} has an invalid ledger block: dimensions and amounts must be non-empty",
            field_errors=[{"field": "ledger", "message": "dimensions and amounts are required"}],
        )
    columns = {
        str(item["fieldname"]): item
        for item in await connection.fetch(
            "select fieldname, fieldtype, storage from meta.field"
            " where entity_key = $1 and is_active",
            entity_key,
        )
    }
    for name in dimensions:
        column = columns.get(name)
        if (
            column is None
            or str(column["storage"]) != "column"
            or str(column["fieldtype"]) in _NON_DIMENSION_TYPES
        ):
            raise errors.ValidationError(
                f"{entity_key!r} ledger dimension {name!r} is not a stored column field",
                field_errors=[{"field": name, "message": "dimension must be a stored column"}],
            )
    for name in amounts:
        column = columns.get(name)
        if (
            column is None
            or str(column["storage"]) != "column"
            or str(column["fieldtype"]) not in _AMOUNT_TYPES
        ):
            raise errors.ValidationError(
                f"{entity_key!r} ledger amount {name!r} is not a numeric column field",
                field_errors=[{"field": name, "message": "amount must be a numeric column"}],
            )
    table_name = str(row["table_name"])
    if "." not in table_name:
        raise errors.IntegrationError(
            f"{entity_key!r} has an invalid table name {table_name!r}: expected 'schema.table'"
        )
    schema, table = table_name.split(".", 1)
    # Voucher details (issue #59): declared stored-column fields that are
    # neither dimensions nor amounts ride the INSERT as `extra` without
    # entering the balance cache. Reserved posting links can never be
    # declared (sync rejects them), so excluding dims/amounts/links is
    # exact; `table`/`computed` fields have no column to write, and field
    # types without a known cast cannot ride a parametrised INSERT (NULL
    # params carry no type), so they fail here with a clear message.
    extras: list[tuple[str, str]] = []
    for name in sorted(columns):
        column = columns[name]
        if (
            str(column["storage"]) != "column"
            or name in dimensions
            or name in amounts
            or name in _LINK_COLUMNS
        ):
            continue
        cast = _EXTRA_CASTS.get(str(column["fieldtype"]))
        if cast is None:
            raise errors.IntegrationError(
                f"{entity_key!r} field {name!r} (type"
                f" {str(column['fieldtype'])!r}) cannot ride ledger postings:"
                " voucher-detail fields need a mappable column type"
            )
        extras.append((name, cast))
    return LedgerSpec(
        entity_key=entity_key,
        schema=schema,
        table=table,
        balance_schema=schema,
        balance_table=f"{table}_balance",
        dimensions=dimensions,
        amounts=amounts,
        allow_negative=bool(ledger.get("allow_negative", False)),
        extra_columns=tuple(name for name, _ in extras),
        extra_casts=tuple(cast for _, cast in extras),
    )


async def _list_specs(connection: EngineConnection, *, entity_key: str | None) -> list[LedgerSpec]:
    """Every active ledger entity, or exactly one when named."""
    if entity_key is not None:
        return [await _resolve_spec(connection, entity_key)]
    rows = await connection.fetch(
        "select key from meta.entity where is_active and definition ? 'ledger' order by key"
    )
    return [await _resolve_spec(connection, str(row["key"])) for row in rows]


def _entries_table(spec: LedgerSpec) -> str:
    return f"{_ident(spec.schema)}.{_ident(spec.table)}"


def _balance_table(spec: LedgerSpec) -> str:
    return f"{_ident(spec.balance_schema)}.{_ident(spec.balance_table)}"


def _combo_where(spec: LedgerSpec, start: int) -> tuple[str, int]:
    """``(dim = $n AND ...)`` fragment for one dimension combination."""
    parts = [f"{_ident(name)} = ${index}" for index, name in enumerate(spec.dimensions, start)]
    return " AND ".join(parts), start + len(spec.dimensions)


async def _read_balances(
    connection: EngineConnection,
    spec: LedgerSpec,
    tenant_id: UUID,
    combos: Sequence[Mapping[str, Any]],
) -> dict[tuple[Any, ...], dict[str, Decimal]]:
    """Current cached balances for the given combinations (missing as zero)."""
    try:
        columns = ", ".join([_ident(name) for name in (*spec.dimensions, *spec.amounts)])
        clauses: list[str] = []
        params: list[Any] = [tenant_id]
        for combo in combos:
            fragment, _ = _combo_where(spec, len(params) + 1)
            clauses.append(f"({fragment})")
            params.extend(combo[name] for name in spec.dimensions)
        rows = await connection.fetch(
            f"SELECT {columns} FROM {_balance_table(spec)}"
            f" WHERE tenant_id = $1 AND ({' OR '.join(clauses)})",
            *params,
        )
    except asyncpg.UndefinedTableError as exc:
        raise errors.IntegrationError(
            f"{spec.entity_key!r} balance table"
            f" {spec.balance_schema}.{spec.balance_table} does not exist: the module"
            " migration must create it (see the ledger authoring guide)"
        ) from exc
    found = {
        tuple(row[name] for name in spec.dimensions): {
            name: Decimal(str(row[name])) for name in spec.amounts
        }
        for row in rows
    }
    return {
        tuple(combo[name] for name in spec.dimensions): {
            name: found.get(tuple(combo[name] for name in spec.dimensions), {}).get(
                name, Decimal(0)
            )
            for name in spec.amounts
        }
        for combo in combos
    }


def _check_non_negative(
    spec: LedgerSpec,
    current: Mapping[str, Decimal],
    delta: Mapping[str, Decimal],
    combo: Mapping[str, Any],
) -> None:
    """Refuse a posting that would drive any balance below zero (§20)."""
    if spec.allow_negative:
        return
    for name in spec.amounts:
        projected = current[name] + delta[name]
        if projected < 0:
            raise errors.ValidationError(
                f"{spec.entity_key} posting refused: {name} balance would go negative"
                f" for {dict(combo)} (current {current[name]}, delta {delta[name]})",
                field_errors=[{"field": name, "message": "balance would go negative"}],
            )


def _balance_name(key: tuple[Any, ...]) -> str:
    """Deterministic balance-row name for one dimension combination."""
    canonical = json.dumps([str(part) for part in key], separators=(",", ":"))
    return "BAL-" + hashlib.sha256(canonical.encode()).hexdigest()[:16]


async def _apply_balance_deltas(
    connection: EngineConnection,
    spec: LedgerSpec,
    tenant_id: UUID,
    deltas: Mapping[tuple[Any, ...], dict[str, Decimal]],
) -> None:
    """Add per-combination deltas to the balance cache (upsert)."""
    if not deltas:
        return
    target = _balance_table(spec)
    assignments = ", ".join(
        f"{_ident(name)} = {target}.{_ident(name)} + EXCLUDED.{_ident(name)}"
        for name in spec.amounts
    )
    values: list[str] = []
    params: list[Any] = []
    for key, delta in sorted(deltas.items(), key=lambda item: [str(part) for part in item[0]]):
        placeholders = [f"${len(params) + 1}", f"${len(params) + 2}"]
        params.extend([tenant_id, _balance_name(key)])
        for _name, part in zip(spec.dimensions, key, strict=True):
            placeholders.append(f"${len(params) + 1}")
            params.append(part)
        for name in spec.amounts:
            placeholders.append(f"${len(params) + 1}")
            params.append(delta[name])
        values.append(f"({', '.join(placeholders)})")
    quoted = ", ".join(
        [_ident("tenant_id"), _ident("name"), *(_ident(name) for name in spec.dimensions)]
    )
    quoted_amounts = ", ".join(_ident(name) for name in spec.amounts)
    try:
        await connection.execute(
            f"INSERT INTO {_balance_table(spec)} ({quoted}, {quoted_amounts})"
            f" VALUES {', '.join(values)}"
            f" ON CONFLICT (tenant_id, {', '.join(_ident(name) for name in spec.dimensions)})"
            f" DO UPDATE SET {assignments}",
            *params,
        )
    except asyncpg.PostgresError as exc:
        if getattr(exc, "sqlstate", "") == "42P10":
            raise errors.IntegrationError(
                f"{spec.entity_key!r} balance table needs a unique constraint on"
                f" (tenant_id, {', '.join(spec.dimensions)}): the module migration"
                " must create it (see the ledger authoring guide)"
            ) from exc
        raise


async def post_entries(
    connection: EngineConnection,
    *,
    tenant_id: UUID,
    entity_key: str,
    source_entity: str,
    source_id: UUID,
    entries: Sequence[LedgerEntry],
) -> list[UUID]:
    """Append ledger entries and update the balance cache in one transaction.

    The single write path for ledger tables: validates every line against
    the entity's dimensions and amounts (plus the declared voucher-detail
    fields in ``extra``), serialises concurrent postings on the same
    dimension with an advisory lock, refuses negative balances (unless
    the entity allows them), then inserts the rows and upserts the
    cache. The caller commits; a rollback discards rows, cache changes
    and locks together.
    """
    spec = await _resolve_spec(connection, entity_key)
    if not entries:
        raise errors.ValidationError(
            f"{entity_key} posting needs at least one entry",
            field_errors=[{"field": "entries", "message": "at least one entry is required"}],
        )
    checked = [_check_entry(spec, entry, index=index) for index, entry in enumerate(entries)]
    combos = [dimensions for dimensions, _, _ in checked]
    await _take_locks(connection, _lock_keys(spec, tenant_id, combos))
    current = await _read_balances(connection, spec, tenant_id, combos)
    totals: dict[tuple[Any, ...], dict[str, Decimal]] = {}
    for dimensions, coerced, _ in checked:
        key = tuple(dimensions[name] for name in spec.dimensions)
        totals.setdefault(key, dict.fromkeys(spec.amounts, Decimal(0)))
        for name in spec.amounts:
            totals[key][name] += coerced[name]
    for key, delta in totals.items():
        combo = dict(zip(spec.dimensions, key, strict=True))
        _check_non_negative(spec, current[key], delta, combo)
    actor = _actor_expression()
    entry_columns = [
        "tenant_id",
        "name",
        "source_entity",
        "source_id",
        *spec.dimensions,
        *spec.amounts,
        *spec.extra_columns,
        "is_reversal",
        "created_by",
        "modified_by",
        "owner_id",
    ]
    quoted = ", ".join(_ident(name) for name in entry_columns)
    ids: list[UUID] = []
    value_count = len(spec.dimensions) + len(spec.amounts)
    value_placeholders = ", ".join(f"${index}" for index in range(5, 5 + value_count))
    extra_start = 5 + value_count
    extra_placeholders = ", ".join(
        f"${extra_start + index}::{cast}" for index, cast in enumerate(spec.extra_casts)
    )
    extra_tail = f", {extra_placeholders}" if spec.extra_columns else ""
    for (dimensions, coerced, extra), entry_name in zip(
        checked, (uuid.uuid4().hex for _ in checked), strict=True
    ):
        try:
            row = await connection.fetchrow(
                f"INSERT INTO {_entries_table(spec)} ({quoted})"
                f" VALUES ($1, $2, $3, $4, {value_placeholders}{extra_tail},"
                f" false, {actor}, {actor}, {actor}) RETURNING id",
                tenant_id,
                entry_name,
                source_entity,
                source_id,
                *(dimensions[name] for name in spec.dimensions),
                *(coerced[name] for name in spec.amounts),
                *(extra.get(name) for name in spec.extra_columns),
            )
        except asyncpg.UndefinedColumnError as exc:
            raise errors.IntegrationError(
                f"{spec.entity_key!r} entry table"
                f" {spec.schema}.{spec.table} is missing a declared column:"
                " the module migration must create every metadata field"
                " (see the ledger authoring guide)"
            ) from exc
        assert row is not None
        ids.append(UUID(str(row["id"])))
    await _apply_balance_deltas(connection, spec, tenant_id, totals)
    return ids


async def reverse_entries(
    connection: EngineConnection,
    *,
    tenant_id: UUID,
    source_entity: str,
    source_id: UUID,
) -> list[LedgerReversal]:
    """Append reversal entries for a cancelled source document (§20).

    Negates every original entry still without a reversal, links each new
    row (``reversal_of``, ``is_reversal``) and moves the balance cache by
    the negated deltas in the same transaction. Fully reversed sources
    return the existing reversals unchanged (idempotent); a source with no
    entries in this tenant reads as not found.
    """
    specs = await _list_specs(connection, entity_key=None)
    originals: list[tuple[LedgerSpec, dict[str, Any]]] = []
    for spec in specs:
        try:
            select_columns = ", ".join(
                _ident(name) for name in (*spec.dimensions, *spec.amounts, *spec.extra_columns)
            )
            rows = await connection.fetch(
                f"SELECT id, {select_columns} FROM {_entries_table(spec)}"
                " WHERE tenant_id = $1 AND source_entity = $2 AND source_id = $3"
                " AND is_reversal = false",
                tenant_id,
                source_entity,
                source_id,
            )
        except asyncpg.UndefinedTableError as exc:
            raise errors.IntegrationError(
                f"{spec.entity_key!r} entry table {spec.schema}.{spec.table} does not exist"
            ) from exc
        originals.extend((spec, dict(row)) for row in rows)
    if not originals:
        raise errors.NotFound(f"No ledger entries for {source_entity} {source_id} in this tenant")
    existing: dict[tuple[str, UUID], dict[str, Any]] = {}
    for spec in {spec for spec, _ in originals}:
        reversal_columns = ", ".join(
            _ident(name) for name in (*spec.dimensions, *spec.amounts, *spec.extra_columns)
        )
        rows = await connection.fetch(
            f"SELECT id, reversal_of, {reversal_columns} FROM {_entries_table(spec)}"
            " WHERE tenant_id = $1 AND source_entity = $2 AND source_id = $3"
            " AND is_reversal = true",
            tenant_id,
            source_entity,
            source_id,
        )
        for row in rows:
            if row["reversal_of"] is not None:
                existing[(spec.entity_key, UUID(str(row["reversal_of"])))] = dict(row)
    pending = [
        (spec, original)
        for spec, original in originals
        if (spec.entity_key, UUID(str(original["id"]))) not in existing
    ]
    if not pending:
        ordered = sorted(
            (
                LedgerReversal(
                    id=UUID(str(row["id"])),
                    ledger_entity=entity_key,
                    reversal_of=UUID(str(row["reversal_of"])),
                    dimensions={
                        name: row[name]
                        for name in next(
                            spec.dimensions
                            for spec, _ in originals
                            if spec.entity_key == entity_key
                        )
                    },
                    amounts={
                        name: Decimal(str(row[name]))
                        for name in next(
                            spec.amounts for spec, _ in originals if spec.entity_key == entity_key
                        )
                    },
                    extra={
                        name: row[name]
                        for name in next(
                            spec.extra_columns
                            for spec, _ in originals
                            if spec.entity_key == entity_key
                        )
                    },
                )
                for (entity_key, _), row in existing.items()
            ),
            key=lambda reversal: (reversal.ledger_entity, str(reversal.reversal_of)),
        )
        return ordered
    by_spec: dict[str, list[tuple[LedgerSpec, dict[str, Any]]]] = {}
    for spec, original in pending:
        by_spec.setdefault(spec.entity_key, []).append((spec, original))
    reversals: list[LedgerReversal] = []
    actor = _actor_expression()
    for entity_key in sorted(by_spec):
        group = by_spec[entity_key]
        spec = group[0][0]
        combos = [{name: original[name] for name in spec.dimensions} for _, original in group]
        await _take_locks(connection, _lock_keys(spec, tenant_id, combos))
        current = await _read_balances(connection, spec, tenant_id, combos)
        deltas: dict[tuple[Any, ...], dict[str, Decimal]] = {}
        for _, original in group:
            key = tuple(original[name] for name in spec.dimensions)
            negated = {name: -Decimal(str(original[name])) for name in spec.amounts}
            totals = deltas.setdefault(key, dict.fromkeys(spec.amounts, Decimal(0)))
            for name in spec.amounts:
                totals[name] += negated[name]
        for key, delta in deltas.items():
            combo = dict(zip(spec.dimensions, key, strict=True))
            _check_non_negative(spec, current[key], delta, combo)
        entry_columns = [
            "tenant_id",
            "name",
            "source_entity",
            "source_id",
            *spec.dimensions,
            *spec.amounts,
            *spec.extra_columns,
            "reversal_of",
            "is_reversal",
            "created_by",
            "modified_by",
            "owner_id",
        ]
        quoted = ", ".join(_ident(name) for name in entry_columns)
        names = (uuid.uuid4().hex for _ in group)
        for (_, original), reversal_name in zip(group, names, strict=True):
            value_start = 5
            value_end = value_start + len(spec.dimensions) + len(spec.amounts)
            value_placeholders = ", ".join(f"${i}" for i in range(value_start, value_end))
            extra_start = value_end
            extra_end = extra_start + len(spec.extra_columns)
            extra_placeholders = ", ".join(
                f"${i}::{cast}"
                for i, cast in zip(range(extra_start, extra_end), spec.extra_casts, strict=True)
            )
            extra_tail = f", {extra_placeholders}" if spec.extra_columns else ""
            row = await connection.fetchrow(
                f"INSERT INTO {_entries_table(spec)} ({quoted})"
                f" VALUES ($1, $2, $3, $4, {value_placeholders}{extra_tail},"
                f" ${extra_end}, true, {actor}, {actor}, {actor}) RETURNING id",
                tenant_id,
                reversal_name,
                source_entity,
                source_id,
                *(original[name] for name in spec.dimensions),
                *(-Decimal(str(original[name])) for name in spec.amounts),
                *(original[name] for name in spec.extra_columns),
                UUID(str(original["id"])),
            )
            assert row is not None
            reversal_id = UUID(str(row["id"]))
            reversals.append(
                LedgerReversal(
                    id=reversal_id,
                    ledger_entity=entity_key,
                    reversal_of=UUID(str(original["id"])),
                    dimensions={name: original[name] for name in spec.dimensions},
                    amounts={name: -Decimal(str(original[name])) for name in spec.amounts},
                    extra={name: original[name] for name in spec.extra_columns},
                )
            )
        await _apply_balance_deltas(connection, spec, tenant_id, deltas)
    return sorted(
        reversals, key=lambda reversal: (reversal.ledger_entity, str(reversal.reversal_of))
    )


async def rebuild_balances(
    connection: EngineConnection,
    *,
    tenant_id: UUID,
    entity_key: str | None = None,
) -> RebuildReport:
    """Recompute balance caches from entries and report drift (issue #46).

    Tenant-scoped and idempotent: aggregates each ledger's entries per
    dimension combination, writes missing rows, corrects changed ones and
    removes cache rows with no entries, then reports what changed. A
    second run reports zero drift. Optionally limited to one ledger.
    """
    specs = await _list_specs(connection, entity_key=entity_key)
    if entity_key is not None and not specs:
        raise errors.NotFound(f"Unknown entity {entity_key!r}")
    results: list[LedgerRebuildResult] = []
    for spec in specs:
        await _take_locks(connection, [f"ledger:{tenant_id}:{spec.entity_key}"])
        group_columns = ", ".join(_ident(name) for name in spec.dimensions)
        sums = ", ".join(
            f"COALESCE(SUM({_ident(name)}), 0) AS {_ident(name)}" for name in spec.amounts
        )
        group_positions = ", ".join(str(index) for index in range(1, len(spec.dimensions) + 1))
        try:
            expected_rows = await connection.fetch(
                f"SELECT {group_columns}, {sums} FROM {_entries_table(spec)}"
                " WHERE tenant_id = $1"
                f" GROUP BY {group_positions}",
                tenant_id,
            )
        except asyncpg.UndefinedTableError as exc:
            raise errors.IntegrationError(
                f"{spec.entity_key!r} entry table {spec.schema}.{spec.table} does not exist"
            ) from exc
        expected = {
            tuple(row[name] for name in spec.dimensions): {
                name: Decimal(str(row[name])) for name in spec.amounts
            }
            for row in expected_rows
        }
        try:
            cached_rows = await connection.fetch(
                f"SELECT {group_columns}, {', '.join(_ident(name) for name in spec.amounts)}"
                f" FROM {_balance_table(spec)} WHERE tenant_id = $1",
                tenant_id,
            )
        except asyncpg.UndefinedTableError as exc:
            raise errors.IntegrationError(
                f"{spec.entity_key!r} balance table"
                f" {spec.balance_schema}.{spec.balance_table} does not exist: the"
                " module migration must create it (see the ledger authoring guide)"
            ) from exc
        cached = {
            tuple(row[name] for name in spec.dimensions): {
                name: Decimal(str(row[name])) for name in spec.amounts
            }
            for row in cached_rows
        }
        inserted = updated = deleted = 0
        for key, amounts in expected.items():
            if key not in cached:
                await _set_balance(connection, spec, tenant_id, key, amounts)
                inserted += 1
            elif any(cached[key][name] != amounts[name] for name in spec.amounts):
                await _set_balance(connection, spec, tenant_id, key, amounts)
                updated += 1
        for key in cached:
            if key not in expected:
                await _delete_balance(connection, spec, tenant_id, key)
                deleted += 1
        results.append(
            LedgerRebuildResult(
                entity=spec.entity_key,
                checked=len(set(expected) | set(cached)),
                inserted=inserted,
                updated=updated,
                deleted=deleted,
            )
        )
    return RebuildReport(entities=tuple(results))


async def _set_balance(
    connection: EngineConnection,
    spec: LedgerSpec,
    tenant_id: UUID,
    key: tuple[Any, ...],
    amounts: Mapping[str, Decimal],
) -> None:
    """Write one cache row to its exact recomputed value (rebuild only)."""
    columns = ["tenant_id", "name", *spec.dimensions, *spec.amounts]
    quoted = ", ".join(_ident(name) for name in columns)
    placeholders = ", ".join(f"${index}" for index in range(1, len(columns) + 1))
    assignments = ", ".join(f"{_ident(name)} = EXCLUDED.{_ident(name)}" for name in spec.amounts)
    try:
        await connection.execute(
            f"INSERT INTO {_balance_table(spec)} ({quoted}) VALUES ({placeholders})"
            f" ON CONFLICT (tenant_id, {', '.join(_ident(name) for name in spec.dimensions)})"
            f" DO UPDATE SET {assignments}",
            tenant_id,
            _balance_name(key),
            *key,
            *(amounts[name] for name in spec.amounts),
        )
    except asyncpg.PostgresError as exc:
        if getattr(exc, "sqlstate", "") == "42P10":
            raise errors.IntegrationError(
                f"{spec.entity_key!r} balance table needs a unique constraint on"
                f" (tenant_id, {', '.join(spec.dimensions)}): the module migration"
                " must create it (see the ledger authoring guide)"
            ) from exc
        raise


async def _delete_balance(
    connection: EngineConnection,
    spec: LedgerSpec,
    tenant_id: UUID,
    key: tuple[Any, ...],
) -> None:
    """Remove a cache row with no entries behind it (rebuild only)."""
    fragment, _ = _combo_where(spec, 2)
    await connection.execute(
        f"DELETE FROM {_balance_table(spec)} WHERE tenant_id = $1 AND {fragment}",
        tenant_id,
        *key,
    )
