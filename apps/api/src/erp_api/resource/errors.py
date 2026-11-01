"""Database-error mapping and write validation for the resource package."""

from __future__ import annotations

import logging
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any, NoReturn
from uuid import UUID

import asyncpg
from erp_core import errors
from pydantic import TypeAdapter
from pydantic import ValidationError as PydanticValidationError

from erp_api.models import WriteSpec

logger = logging.getLogger(__name__)


def _field_errors_from_pydantic(exc: PydanticValidationError) -> list[dict[str, str]]:
    problems: list[dict[str, str]] = []
    for item in exc.errors(include_url=False):
        loc = ".".join(str(part) for part in item["loc"]) or "body"
        # Missing values are "required", everything else "invalid": the
        # API localizes both through the catalog (issue #254).
        code = "required" if item["type"] == "missing" else "invalid"
        problems.append({"field": loc, "code": code, "message": item["msg"]})
    return problems


# ---------------------------------------------------------------------------
# Database-error mapping: client-caused SQL failures are 400/409, never 500
# ---------------------------------------------------------------------------
async def _unique_index_columns(
    connection: Any, schema: str, table: str
) -> dict[str, list[str | None]]:
    """Map unique index name → indexed columns for one table (``pg_index``).

    ``pg_index`` (not ``pg_constraint``) covers bare unique indexes such as
    the partial ``lower(email)`` index, whose expression columns surface as
    ``None``. Queried before the write: after a violation the transaction
    is aborted and no further SQL is possible.
    """
    rows = await connection.fetch(
        "SELECT i.relname AS index_name,"
        " array_agg(a.attname ORDER BY u.ord) AS columns"
        " FROM pg_index x"
        " JOIN pg_class i ON i.oid = x.indexrelid"
        " JOIN pg_class t ON t.oid = x.indrelid"
        " JOIN pg_namespace n ON n.oid = t.relnamespace"
        " LEFT JOIN LATERAL unnest(x.indkey) WITH ORDINALITY AS u(attnum, ord) ON true"
        " LEFT JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = u.attnum"
        " WHERE n.nspname = $1 AND t.relname = $2 AND x.indisunique"
        " GROUP BY i.relname",
        schema,
        table,
    )
    return {str(row["index_name"]): list(row["columns"]) for row in rows}


def _duplicate_field(
    constraint: str, columns: list[str | None], field_names: set[str]
) -> str | None:
    """Name the single field behind a unique violation, if it is tellable.

    Prefers the catalog columns (minus the tenant discriminator); for
    expression indexes (``lower(email)``) whose columns are opaque, falls
    back to the trailing ``..._<field>`` token of conventional index names
    such as ``uq_customer_tenant_id_email``. Anything else is generic.
    """
    known = [name for name in columns if name in field_names and name != "tenant_id"]
    if len(known) == 1:
        return known[0]
    stem = constraint
    for prefix in ("uq_", "unique_", "uidx_"):
        if stem.startswith(prefix):
            stem = stem[len(prefix) :]
            break
    for suffix in ("_key", "_idx", "_index"):
        if stem.endswith(suffix):
            stem = stem[: -len(suffix)]
            break
    parts = [part for part in stem.split("_") if part and part not in {"tenant", "id"}]
    for width in range(len(parts), 0, -1):
        candidate = "_".join(parts[-width:])
        if candidate in field_names:
            return candidate
    return None


def unique_conflict_error(
    entity_key: str,
    constraint: str,
    columns: list[str | None],
    field_names: set[str],
) -> errors.ConflictError:
    """Build the 409 for a unique violation (pure: unit-testable)."""
    field = _duplicate_field(constraint, columns, field_names)
    if field is None:
        title = f"Duplicate {entity_key}: a record with these values already exists"
    else:
        title = f"Duplicate {entity_key}: {field} already exists"
    conflict = errors.ConflictError(
        title,
        field_errors=(
            [{"field": field, "code": "duplicate", "message": "already exists"}]
            if field is not None
            else []
        ),
    )
    conflict.details["constraint"] = constraint
    if field is not None:
        conflict.details["field"] = field
    return conflict


def data_violation_error(entity_key: str, *, column: str | None) -> errors.ValidationError:
    """Build the 400 for a database data-rule violation (pure: unit-testable)."""
    if column is not None:
        message = f"Invalid {entity_key} value for {column!r}: rejected by the database"
        problems = [{"field": column, "code": "invalid", "message": "rejected by the database"}]
    else:
        message = f"Invalid {entity_key} values: rejected by the database"
        problems = [{"field": "body", "code": "invalid", "message": "rejected by the database"}]
    return errors.ValidationError(
        message,
        field_errors=problems,
        code="invalid",
        params={"entity": entity_key},
    )


def reraise_db_error(
    entity_key: str,
    exc: BaseException,
    *,
    unique_columns: dict[str, list[str | None]],
    field_names: set[str],
) -> NoReturn:
    """Map a client-caused database error to 409/400; re-raise the rest.

    The full error is logged server-side; responses carry only the safe
    summary (no SQL, table internals, or parameter values).
    """
    constraint = getattr(exc, "constraint_name", None) or "unknown"
    if isinstance(exc, asyncpg.UniqueViolationError):
        logger.warning("Unique violation on %s (%s): %s", entity_key, constraint, exc)
        raise unique_conflict_error(
            entity_key, str(constraint), unique_columns.get(str(constraint), []), field_names
        ) from exc
    if isinstance(
        exc,
        (
            asyncpg.CheckViolationError,
            asyncpg.NotNullViolationError,
            asyncpg.StringDataRightTruncationError,
            asyncpg.NumericValueOutOfRangeError,
            asyncpg.ForeignKeyViolationError,
            asyncpg.RaiseError,
        ),
    ):
        logger.warning("Data violation on %s (%s): %s", entity_key, constraint, exc)
        column = getattr(exc, "column_name", None)
        raise data_violation_error(
            entity_key, column=str(column) if column is not None else None
        ) from exc
    raise exc


def validate_write_values(
    entity_key: str,
    spec: WriteSpec,
    body: dict[str, Any],
    *,
    exclude: set[str] | frozenset[str] = frozenset(),
    partial: bool = False,
) -> dict[str, Any]:
    """Validate a write body against the generated model (§7, §11 step 5).

    Unknown fields are rejected, read-only fields (standard columns and
    ``read_only`` metadata) fail with a read-only error, and everything else
    goes through the generated Pydantic model. ``exclude`` drops keys the
    caller handles itself (the ``version`` guard on PATCH). ``partial``
    validates only the fields present in ``body`` so PATCH can send the
    changed fields without resending required ones.
    """
    model = spec.partial_model if partial else spec.model
    unknown = sorted(k for k in body if k not in spec.writable and k not in spec.read_only)
    denied = sorted(k for k in body if k in spec.read_only and k not in exclude)
    problems = [{"field": k, "code": "invalid", "message": f"unknown field {k!r}"} for k in unknown]
    problems += [
        {"field": k, "code": "invalid", "message": f"field {k!r} is read-only"} for k in denied
    ]
    if problems:
        raise errors.ValidationError(
            f"Invalid {entity_key} document: {len(problems)} field problem(s)",
            field_errors=problems,
            code="invalid",
            params={"entity": entity_key},
        )
    candidate = {k: v for k, v in body.items() if k in spec.writable}
    try:
        validated = model.model_validate(candidate)
    except PydanticValidationError as exc:
        problems = _field_errors_from_pydantic(exc)
        raise errors.ValidationError(
            f"Invalid {entity_key} document: {len(problems)} field problem(s)",
            field_errors=problems,
        ) from exc
    dumped: dict[str, Any] = validated.model_dump(mode="python", exclude_none=partial)
    return dumped


#: Physical column coercion per field type, shared by create and update.
#: The generated write models coerce request bodies through these same
#: Pydantic annotations, so PATCH reuses the identical semantics here for
#: values the read path serialized (ISO strings for dates, UUIDs and
#: decimals). Text-like types need no coercion and stay untouched.
_COLUMN_COERCERS: dict[str, TypeAdapter[Any]] = {
    "int": TypeAdapter(int),
    "decimal": TypeAdapter(Decimal),
    "currency": TypeAdapter(Decimal),
    "percent": TypeAdapter(Decimal),
    "quantity": TypeAdapter(Decimal),
    "check": TypeAdapter(bool),
    "date": TypeAdapter(date),
    "datetime": TypeAdapter(datetime),
    "time": TypeAdapter(time),
    "link": TypeAdapter(UUID),
    "dynamic_link": TypeAdapter(UUID),
}


def coerce_column_values(
    entity_key: str,
    spec: WriteSpec,
    values: dict[str, Any],
) -> dict[str, Any]:
    """Coerce merged writable values back to database-bindable objects.

    PATCH merges the validated changes over the serialized current document
    and rewrites every physical column, so unchanged typed columns arrive as
    the strings reads produce (``"2026-03-01"`` for a date) — which asyncpg
    rejects with ``DataError`` (500). Each value goes through the same
    Pydantic annotation the write model uses on create (a date-only value
    for a timestamp column lands on midnight, decimal strings parse, UUID
    strings resolve); ``None`` passes through as SQL NULL. Anything
    unparseable — a corrupt read or a hook mutation — is a 400 naming the
    field, never a 500. The input mapping is not mutated.
    """
    coerced = dict(values)
    for name, value in values.items():
        if value is None:
            continue
        adapter = _COLUMN_COERCERS.get(spec.field_types.get(name, ""))
        if adapter is None:
            continue
        try:
            coerced[name] = adapter.validate_python(value)
        except PydanticValidationError as exc:
            details = exc.errors(include_url=False)
            message = str(details[0].get("msg", "invalid value")) if details else "invalid value"
            raise errors.ValidationError(
                f"Invalid {entity_key} document: field {name!r} holds {value!r}",
                field_errors=[{"field": name, "code": "invalid", "message": message}],
                code="invalid",
                params={"entity": entity_key},
            ) from exc
    return coerced
