"""Database-error mapping and write validation for the resource package."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Final, NoReturn

import asyncpg
from erp_core import errors
from erp_core.custom_entities.names import is_custom
from erp_core.custom_entities.source import RecordSource
from erp_core.custom_values import fitting_values
from erp_core.error_text import error_message
from pydantic import TypeAdapter
from pydantic import ValidationError as PydanticValidationError

from erp_api.models import WriteSpec
from erp_api.resource.emptying import emptied_fields, refuse_empty

if TYPE_CHECKING:
    from erp_api.resource.compiled import CompiledRequest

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
    connection: Any, request: CompiledRequest
) -> dict[str, list[str | None]]:
    """Map unique index name → indexed columns for one table (``pg_index``).

    ``pg_index`` (not ``pg_constraint``) covers bare unique indexes such as
    the partial ``lower(email)`` index, whose expression columns surface as
    ``None``. Queried before the write: after a violation the transaction
    is aborted and no further SQL is possible.
    """
    if request.entity.source is not None:
        return await _shared_unique_columns(connection, request.entity.source)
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
        request.schema,
        request.table,
    )
    return {str(row["index_name"]): list(row["columns"]) for row in rows}


#: The unique indexes of the partitions of a shared table, which never change.
_partition_indexes: dict[str, dict[str, list[str | None]]] = {}


async def _shared_unique_columns(
    connection: Any, source: RecordSource
) -> dict[str, list[str | None]]:
    """The same for a shared table, with the field that a copy is of in its place.

    A violation names the index of the partition, not the one of the table.
    """
    if source.table not in _partition_indexes:
        rows = await connection.fetch(
            "SELECT i.relname AS index_name, array_agg(a.attname ORDER BY u.ord) AS columns"
            " FROM pg_partition_tree(to_regclass($1)) t"
            " JOIN pg_index x ON x.indrelid = t.relid AND x.indisunique"
            " JOIN pg_class i ON i.oid = x.indexrelid"
            " CROSS JOIN LATERAL unnest(x.indkey) WITH ORDINALITY AS u(attnum, ord)"
            " JOIN pg_attribute a ON a.attrelid = t.relid AND a.attnum = u.attnum"
            " GROUP BY i.relname",
            source.table,
        )
        _partition_indexes[source.table] = {
            str(row["index_name"]): list(row["columns"]) for row in rows
        }
    fields = dict(source.unique)
    return {
        index: [fields.get(column or "", column) for column in columns]
        for index, columns in _partition_indexes[source.table].items()
    }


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
    if is_custom(entity_key):  # the index is one that many entities share: it says nothing
        conflict.code = "duplicate" if field is not None else None
        conflict.params = {"field": field}
        if field is not None:
            conflict.details["field"] = field
        return conflict
    # A module may word the conflict of its own index, `<module>.conflict.<index>`
    # in its catalog; without one the title above stays.
    conflict.code = f"{entity_key.partition('.')[0]}.conflict.{constraint}"
    conflict.details["constraint"] = constraint
    if field is not None:
        conflict.details["field"] = field
    return conflict


def data_violation_error(
    entity_key: str, *, column: str | None, server_message: str | None = None
) -> errors.ValidationError:
    """Build the 400 for a database data-rule violation (pure: unit-testable).

    Only trigger messages explicitly prefixed with ``[user-facing]`` are
    surfaced (for example a locked statement line). All other trigger and
    constraint messages keep the safe generic text, so platform internals
    and tenant ids never leak.
    """
    detail = server_message or "rejected by the database"
    field = column if column is not None else "body"
    message = (
        f"Invalid {entity_key} value for {column!r}: {detail}"
        if column is not None
        else f"Invalid {entity_key} values: {detail}"
    )
    problem = {"field": field, "message": detail}
    if server_message:
        # Trigger-authored guidance must reach the user; do not attach the
        # generic "invalid" code, which the i18n layer would translate back
        # to "This value is not valid."
        return errors.ValidationError(
            message, field_errors=[problem], params={"entity": entity_key}
        )
    problem["code"] = "invalid"
    return errors.ValidationError(
        message, field_errors=[problem], code="invalid", params={"entity": entity_key}
    )


def reraise_db_error(
    entity_key: str,
    exc: BaseException,
    *,
    unique_columns: dict[str, list[str | None]],
    field_names: set[str],
) -> NoReturn:
    """Map a client-caused database error to 409/400; re-raise the rest.

    The error is logged server-side without row values; responses carry only
    the safe summary (no SQL, table internals, or parameter values).
    """
    constraint = getattr(exc, "constraint_name", None) or "unknown"
    if isinstance(exc, asyncpg.UniqueViolationError):
        logger.warning(
            "Unique violation on %s (%s): %s", entity_key, constraint, error_message(exc)
        )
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
            # Safety net (issue #277): any other data error — a value the
            # codecs or the server reject — is a client-caused 400, never
            # a 500. The coercion in :func:`coerce_column_values` names the
            # field first; this catches whatever it cannot see.
            asyncpg.DataError,
        ),
    ):
        logger.warning("Data violation on %s (%s): %s", entity_key, constraint, error_message(exc))
        column = getattr(exc, "column_name", None)
        raw_message = str(exc).split("\n")[0].strip() if isinstance(exc, asyncpg.RaiseError) else ""
        marker = "[user-facing] "
        server_message = (
            raw_message.removeprefix(marker) if raw_message.startswith(marker) else None
        )
        raise data_violation_error(
            entity_key,
            column=str(column) if column is not None else None,
            server_message=server_message or None,
        ) from exc
    raise exc


def validate_write_values(
    entity_key: str,
    spec: WriteSpec,
    body: dict[str, Any],
    *,
    exclude: set[str] | frozenset[str] = frozenset(),
    partial: bool = False,
    needs_value: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Validate a write body against the generated model (§7, §11 step 5).

    Unknown fields are rejected, read-only fields (standard columns and
    ``read_only`` metadata) fail with a read-only error, and everything else
    goes through the generated Pydantic model. ``exclude`` drops keys the
    caller handles itself (the ``version`` guard on PATCH). ``partial``
    validates only the fields present in ``body`` so PATCH can send the
    changed fields without resending required ones.

    A field sent as ``null`` comes back as ``None``, without its default; a
    required one is refused, and so is one of ``needs_value``
    (:mod:`erp_api.resource.emptying`).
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
    emptied = emptied_fields(spec, body)
    refuse_empty(spec, emptied & (spec.required | needs_value))
    candidate = {k: v for k, v in body.items() if k in spec.writable and k not in emptied}
    try:
        validated = model.model_validate(candidate)
    except PydanticValidationError as exc:
        problems = _field_errors_from_pydantic(exc)
        raise errors.ValidationError(
            f"Invalid {entity_key} document: {len(problems)} field problem(s)",
            field_errors=problems,
        ) from exc
    dumped: dict[str, Any] = validated.model_dump(mode="python", exclude_unset=partial)
    # Also what is stored as JSON: its text must mean the same in every time zone.
    moments = {
        name: _normalize_datetime(entity_key, name, value)
        for name, value in dumped.items()
        if isinstance(value, datetime)
    }
    return dumped | moments | dict.fromkeys(emptied)


#: Physical integer ranges per Postgres column type (issue #277). The
#: metadata ``int`` type maps onto ``integer`` columns, but module
#: migrations may use ``smallint`` or ``bigint``; Pydantic accepts
#: arbitrary precision, so the helper enforces the column's own range.
_INT_RANGES: Final[dict[str, tuple[int, int]]] = {
    "smallint": (-(2**15), 2**15 - 1),
    "integer": (-(2**31), 2**31 - 1),
    "bigint": (-(2**63), 2**63 - 1),
}

#: Postgres ``numeric`` limits: digits before and after the point (§6).
_NUMERIC_INT_DIGITS_MAX: Final = 131072
_NUMERIC_FRAC_DIGITS_MAX: Final = 16383

#: Timestamps bind as instants; Python datetimes only span years 1..9999.
_DATETIME_MIN_UTC: Final = datetime(1, 1, 1, tzinfo=UTC)
_DATETIME_MAX_UTC: Final = datetime(9999, 12, 31, 23, 59, 59, 999999, tzinfo=UTC)

#: Lone surrogates never survive UTF-8/JSON encoding (paired surrogates
#: cannot occur in a Python ``str``).
_SURROGATE_RE: Final = re.compile("[\ud800-\udfff]")

#: Deepest JSON container nesting ``_check_text_safe`` accepts (issue #285).
#: The recursive ``_jsonable`` in ``common.py`` (run from
#: ``_flush_hook_side_effects`` after the INSERT, so the transaction rolls
#: back) exhausts the interpreter stack around 1000 levels: 900 still
#: converts, 1001 already raises ``RecursionError`` (a 500). Capping here
#: rejects hostile nesting with a 400 naming the field before the write.
_JSON_MAX_DEPTH: Final = 1000

#: ``select`` values pass through unchecked: the write model enforces the
#: choices on changed values, but a choice removed from the metadata must
#: not break PATCHes of documents that still hold it (expand/contract).
_NO_COERCE_TYPES: Final = frozenset({"select"})

#: Per-annotation coercers, derived from the write model's own fields so
#: create and update share one semantics source (no second type table).
_coercer_cache: dict[Any, TypeAdapter[Any]] = {}

#: Physical column types per table, keyed ``(schema, table)`` with a DDL
#: fingerprint (issue #285). The metadata ETag bumps only when a catalog
#: sync changes something — not on a pure-DDL migration such as
#: ``ALTER COLUMN ... TYPE bigint`` — so keying on it alone goes stale
#: (fails closed until restart). The fingerprint (``pg_class.oid`` +
#: ``relfilenode`` + ordered ``pg_attribute`` types) moves on any rewrite,
#: add/drop or type change, so a structural change refetches while steady
#: state costs one cheap fingerprint row (issue #277, item 5).
_column_type_cache: dict[tuple[str, str], tuple[str, dict[str, str]]] = {}
_COLUMN_TYPE_CACHE_MAX_SIZE: Final = 256


async def _table_fingerprint(connection: Any, schema: str, table: str) -> str:
    """Fingerprint one table's physical shape for the column-type cache."""
    row = await connection.fetchrow(
        "SELECT c.oid::text AS oid, c.relfilenode::text AS filenode,"
        " COALESCE(string_agg(a.attname || ':' || a.atttypid::text"
        " || ':' || a.atttypmod::text, ',' ORDER BY a.attnum), '') AS attrs"
        " FROM pg_class c"
        " JOIN pg_namespace n ON n.oid = c.relnamespace"
        " LEFT JOIN pg_attribute a ON a.attrelid = c.oid"
        " AND a.attnum > 0 AND NOT a.attisdropped"
        " WHERE n.nspname = $1 AND c.relname = $2"
        " GROUP BY c.oid, c.relfilenode",
        schema,
        table,
    )
    if row is None:
        return ""
    return f"{row['oid']}:{row['filenode']}:{row['attrs']}"


async def _column_types(connection: Any, schema: str, table: str, *, etag: str) -> dict[str, str]:
    """Map one table's column name to its physical data type.

    Read beside :func:`_unique_index_columns` before the write (after a
    violation the transaction is aborted and no further SQL is possible).
    The helper needs the physical type to enforce each integer column's
    own range on the shared write path. ``pg_catalog`` (like the unique
    index lookup) instead of ``information_schema``; cached per table and
    validated against the DDL fingerprint, so pure-DDL migrations
    invalidate it. ``etag`` stays in the signature for caller
    compatibility but no longer keys the cache: physical types do not
    depend on metadata state.
    """
    del etag
    key = (schema, table)
    fingerprint = await _table_fingerprint(connection, schema, table)
    cached = _column_type_cache.get(key)
    if cached is not None and cached[0] == fingerprint:
        return cached[1]
    rows = await connection.fetch(
        "SELECT a.attname AS column_name,"
        " format_type(a.atttypid, a.atttypmod) AS data_type"
        " FROM pg_attribute a"
        " JOIN pg_class t ON t.oid = a.attrelid"
        " JOIN pg_namespace n ON n.oid = t.relnamespace"
        " WHERE n.nspname = $1 AND t.relname = $2"
        " AND a.attnum > 0 AND NOT a.attisdropped",
        schema,
        table,
    )
    types = {str(row["column_name"]): str(row["data_type"]) for row in rows}
    _column_type_cache[key] = (fingerprint, types)
    while len(_column_type_cache) > _COLUMN_TYPE_CACHE_MAX_SIZE:
        _column_type_cache.pop(next(iter(_column_type_cache)))
    return types


def _invalid_field(entity_key: str, field: str, message: str) -> errors.ValidationError:
    """Build the 400 for one rejected value (never includes the value)."""
    return errors.ValidationError(
        f"Invalid {entity_key} document: field {field!r} is invalid: {message}",
        field_errors=[{"field": field, "code": "invalid", "message": message}],
        code="invalid",
        params={"entity": entity_key},
    )


def _coercer_for(fieldtype: str | None, annotation: Any) -> TypeAdapter[Any] | None:
    """Return the write model's own annotation coercer for one field."""
    if fieldtype in _NO_COERCE_TYPES or annotation is None:
        return None
    adapter = _coercer_cache.get(annotation)
    if adapter is None:
        adapter = TypeAdapter(annotation)
        _coercer_cache[annotation] = adapter
    return adapter


def _check_text_safe(entity_key: str, field: str, value: Any) -> None:
    """Reject NUL bytes, lone surrogates and hostile nesting (400).

    Postgres rejects NUL bytes and lone surrogates in ``text`` and
    ``jsonb``; without this check a stored or hook-supplied string would
    escape as a 500. Containers are scanned iteratively (an explicit
    stack, so hostile nesting cannot exhaust the interpreter stack),
    including mapping keys. Nesting deeper than :data:`_JSON_MAX_DEPTH`
    is a 400 naming the field: it would exhaust the recursive
    ``_jsonable`` in ``common.py`` after the INSERT (rolling the
    transaction back as a 500).
    """
    stack: list[tuple[Any, int]] = [(value, 0)]
    while stack:
        item, depth = stack.pop()
        if isinstance(item, str):
            if "\x00" in item:
                raise _invalid_field(entity_key, field, "must not contain NUL bytes")
            if _SURROGATE_RE.search(item) is not None:
                raise _invalid_field(entity_key, field, "must not contain lone surrogates")
        elif isinstance(item, dict):
            if depth + 1 > _JSON_MAX_DEPTH:
                raise _invalid_field(
                    entity_key, field, f"is too deeply nested (max {_JSON_MAX_DEPTH} levels)"
                )
            for map_key, map_value in item.items():
                stack.append((map_key, depth + 1))
                stack.append((map_value, depth + 1))
        elif isinstance(item, list):
            if depth + 1 > _JSON_MAX_DEPTH:
                raise _invalid_field(
                    entity_key, field, f"is too deeply nested (max {_JSON_MAX_DEPTH} levels)"
                )
            for entry in item:
                stack.append((entry, depth + 1))


def check_text_values(entity_key: str, values: Mapping[str, Any]) -> None:
    """Reject NUL bytes and lone surrogates in one field mapping (400).

    Applied to the custom-JSON payload the column coercion does not see:
    custom text travels through ``json.dumps`` into the ``custom`` column,
    where Postgres would reject it with a 500.
    """
    for field, value in values.items():
        _check_text_safe(entity_key, field, value)


def check_custom_values(entity_key: str, spec: WriteSpec, values: Mapping[str, Any]) -> None:
    """Refuse a custom value its own field could not show again (400 naming the field)."""
    check_text_values(entity_key, values)
    for field, value in fitting_values(values, spec.field_types).items():
        if value is None and values[field] is not None:
            raise _invalid_field(entity_key, field, "is out of range or not of the field's type")


def _check_decimal(entity_key: str, field: str, value: Decimal) -> None:
    """Reject non-finite and out-of-range decimals (400 naming the field)."""
    if not value.is_finite():
        raise _invalid_field(entity_key, field, "must be a finite number")
    digits = value.as_tuple()
    exponent = digits.exponent
    # ``is_finite`` excludes NaN/Infinity, whose exponent is a string;
    # the guard below keeps the type checker honest about that invariant.
    if not isinstance(exponent, int):
        raise _invalid_field(entity_key, field, "must be a finite number")
    if exponent >= 0:
        int_digits = len(digits.digits) + exponent
        frac_digits = 0
    else:
        int_digits = max(len(digits.digits) + exponent, 0)
        frac_digits = -exponent
    if int_digits > _NUMERIC_INT_DIGITS_MAX or frac_digits > _NUMERIC_FRAC_DIGITS_MAX:
        raise _invalid_field(entity_key, field, "is out of range for a numeric column")


def _normalize_datetime(entity_key: str, field: str, value: datetime) -> datetime:
    """Interpret naive timestamps as UTC and reject out-of-range instants.

    Naive datetimes bind in the session timezone, so the same date-only
    value lands on different instants per host. Normalising to UTC keeps
    create, update and every host identical; instants outside years
    1..9999 cannot bind and are a 400 naming the field.
    """
    moment: datetime
    try:
        moment = value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    except (OverflowError, ValueError) as exc:
        # Shifting the instant out of years 1..9999 overflows (issue #277).
        raise _invalid_field(entity_key, field, "is out of range for a timestamp column") from exc
    if not _DATETIME_MIN_UTC <= moment <= _DATETIME_MAX_UTC:
        raise _invalid_field(entity_key, field, "is out of range for a timestamp column")
    return moment


def coerce_column_values(
    entity_key: str,
    spec: WriteSpec,
    values: dict[str, Any],
    *,
    column_types: Mapping[str, str],
) -> dict[str, Any]:
    """Coerce merged writable values back to database-bindable objects.

    PATCH merges the validated changes over the serialized current document
    and rewrites every physical column, so unchanged typed columns arrive as
    the strings reads produce (``"2026-03-01"`` for a date). Each value
    goes through the write model's own annotation — the same semantics
    create uses — and the database limits Pydantic does not know (integer
    ranges per column type, numeric precision, timestamp range after UTC
    normalisation, JSON containers, NUL bytes and lone surrogates) are a
    400 naming the field. ``None`` passes through as SQL NULL. Anything
    unparseable — a corrupt read or a hook mutation — is a 400 naming the
    field; the ``DataError`` safety net in :func:`reraise_db_error` keeps
    any residual encoding failure a 400 as well. The input mapping is not
    mutated.
    """
    coerced = dict(values)
    for name, value in values.items():
        if value is None:
            continue
        fieldtype = spec.field_types.get(name)
        model_field = spec.partial_model.model_fields.get(name)
        annotation = model_field.annotation if model_field is not None else None
        adapter = _coercer_for(fieldtype, annotation)
        try:
            new = adapter.validate_python(value) if adapter is not None else value
        except PydanticValidationError as exc:
            if annotation is int and isinstance(value, str):
                # ``int`` on a ``numeric`` column (issue #285): asyncpg
                # returns trailing-zero values as ``3.0E+9``, which
                # ``TypeAdapter(int)`` rejects, so any unrelated PATCH of
                # such a document 400s. Decimal-parsable integral strings
                # are the same value reads produce, so accept them.
                try:
                    parsed_decimal = Decimal(value.strip())
                except Exception:
                    parsed_decimal = None
                if (
                    parsed_decimal is not None
                    and parsed_decimal.is_finite()
                    and parsed_decimal == parsed_decimal.to_integral_value()
                ):
                    # Guard the ``int()`` against hostile exponents
                    # (``"1e999999"``): without it the conversion
                    # allocates a million-digit integer before the range
                    # check below can reject it.
                    tup = parsed_decimal.as_tuple()
                    exp = tup.exponent
                    int_digits = (
                        len(tup.digits) + exp
                        if isinstance(exp, int) and exp >= 0
                        else max(len(tup.digits) + exp, 0)
                        if isinstance(exp, int)
                        else 0
                    )
                    if int_digits > _NUMERIC_INT_DIGITS_MAX:
                        raise _invalid_field(
                            entity_key, name, "is out of range for this column"
                        ) from exc
                    new = int(parsed_decimal)
                else:
                    details = exc.errors(include_url=False)
                    message = (
                        str(details[0].get("msg", "invalid value")) if details else "invalid value"
                    )
                    raise _invalid_field(entity_key, name, message) from exc
            else:
                details = exc.errors(include_url=False)
                message = (
                    str(details[0].get("msg", "invalid value")) if details else "invalid value"
                )
                raise _invalid_field(entity_key, name, message) from exc
        if annotation is int:
            # Unknown physical types get no range check (the database and
            # the ``DataError`` net decide); an ``int`` field on a
            # ``numeric`` column follows the numeric limits instead of the
            # int4 range, so legitimate larger values keep working.
            column_type = column_types.get(name)
            if column_type in _INT_RANGES:
                low, high = _INT_RANGES[column_type]
                if not low <= new <= high:
                    raise _invalid_field(entity_key, name, "is out of range for this column")
            elif column_type is not None and column_type.startswith("numeric"):
                _check_decimal(entity_key, name, Decimal(new))
        elif annotation is Decimal:
            _check_decimal(entity_key, name, new)
        elif annotation is datetime:
            new = _normalize_datetime(entity_key, name, new)
        elif annotation is str or fieldtype == "select":
            _check_text_safe(entity_key, name, new)
        elif fieldtype == "json":
            if isinstance(new, str):
                # Stored JSON arrives as text: validate it, but bind the
                # original string back. Parsing and re-serialising would
                # rewrite numbers through ``float`` (``12.50`` -> ``12.5``),
                # and stored scalars/``null`` must survive an unrelated
                # PATCH exactly as the read produced them (issue #277).
                try:
                    parsed = json.loads(new)
                except (ValueError, RecursionError) as exc:
                    raise _invalid_field(entity_key, name, "must be valid JSON") from exc
                _check_text_safe(entity_key, name, parsed)
            else:
                # Values from the request must be containers; scalars are
                # a 400 naming the field (issue #277).
                if not isinstance(new, dict | list):
                    raise _invalid_field(entity_key, name, "must be a JSON object or array")
                _check_text_safe(entity_key, name, new)
        elif fieldtype == "multi_select":
            # Free-form string lists: only the encoding is enforced. A tuple
            # binds as a Postgres array, a list would become JSON text.
            _check_text_safe(entity_key, name, new)
            if isinstance(new, list) and column_types.get(name, "").endswith("[]"):
                new = tuple(new)
        coerced[name] = new
    return coerced
