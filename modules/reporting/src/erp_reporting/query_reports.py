"""Parameterized query reports (issue #53, ARCHITECTURE.md §18).

Module developers ship parameterized SQL in
``modules/<name>/metadata/reports/*.yaml`` — never tenants, never raw
user SQL. SECURITY IS THE POINT:

- The SQL is validated at load (``validate_query_report``): it must be a
  single ``SELECT``/``WITH`` statement (no ``;`` multi-statements, no
  write/DDL/transaction verbs), call only allowlisted functions, never
  reference the ``meta``, ``core``, ``audit`` or ``auth`` schemas, and
  scope rows by ``tenant_id``.
- At run time the SQL executes in the request transaction with the
  tenant context and RLS exactly like every other query (engine role,
  no owner connections), with a statement timeout, a row cap and a
  read-only transaction. Parameters travel ONLY as bound values,
  type-checked against the declared types — never interpolated.
- Record rules wrap every row-scoped report (`` scope: rows``): the
  report declares the document-id column (``record_id_column``) of its
  entity, and the engine runs
  ``SELECT ... FROM (<report sql>) r
     WHERE r.<id> IN (SELECT id FROM <entity table>
                      WHERE <caller's record-rule predicate>)``
  so rows the caller cannot read never appear. Reports that return no
  document ids (pure aggregates over several entities) declare
  ``scope: aggregate`` and are refused for any caller who has a record
  rule on ANY entity the report reads, and require read permission on
  every declared entity. ``reads:`` declares the entities the SQL
  touches; a report that touches an undeclared table cannot be detected
  statically (covered by the schema/function allowlists plus RLS).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from uuid import UUID

import yaml
from erp_api.resource.common import _check_identifier
from erp_api.resource.compiled import (
    EngineHandle,
    _bundle_for,
    _ensure_any_grant,
    _qualified,
    _read_spec,
    _record_clause,
)
from erp_core import errors
from erp_core.permissions import record_filter

__all__ = [
    "QUERY_MAX_ROWS",
    "QUERY_TIMEOUT_MS",
    "QueryReport",
    "QueryReportError",
    "discover_query_reports",
    "load_query_report",
    "run_query_report",
    "validate_query_report",
]

#: Hard bounds for every query report run (server-side, §18).
QUERY_MAX_ROWS = 5000
QUERY_TIMEOUT_MS = 10_000

_PARAM_TYPES: frozenset[str] = frozenset(
    {"text", "int", "decimal", "boolean", "date", "datetime", "uuid"}
)

#: Declared parameter types to Postgres casts for bound values.
_PG_TYPES: dict[str, str] = {
    "text": "text",
    "int": "bigint",
    "decimal": "numeric",
    "boolean": "boolean",
    "date": "date",
    "datetime": "timestamptz",
    "uuid": "uuid",
}

_SCOPES: frozenset[str] = frozenset({"rows", "aggregate"})

#: Statement verbs that never appear in a read-only report (word match,
#: case-insensitive, comments and string literals stripped first).
_FORBIDDEN_VERBS: frozenset[str] = frozenset(
    {
        "insert",
        "update",
        "delete",
        "merge",
        "copy",
        "create",
        "drop",
        "alter",
        "truncate",
        "grant",
        "revoke",
        "vacuum",
        "analyze",
        "call",
        "do",
        "handler",
        "listen",
        "notify",
        "unlisten",
        "checkpoint",
        "cluster",
        "discard",
        "prepare",
        "deallocate",
        "reindex",
        "refresh",
        "lock",
        "comment",
        "security",
        "start",
        "commit",
        "rollback",
        "abort",
        "begin",
        "savepoint",
        "declare",
        "fetch",
        "move",
        "close",
        "into",
    }
)

#: Schemas a report may never reference (except the declared entities'
#: own tables, which live outside these).
_FORBIDDEN_SCHEMAS: frozenset[str] = frozenset(
    {"meta", "core", "audit", "auth", "information_schema", "pg_catalog", "pg_toast"}
)

#: Functions a report may call (lowercase ``name(`` matches). Everything
#: else — ``pg_sleep``, ``set_config``, ``dblink``, ``generate_series``,
#: custom functions — is rejected at registration.
_ALLOWED_FUNCTIONS: frozenset[str] = frozenset(
    {
        "count",
        "sum",
        "avg",
        "min",
        "max",
        "coalesce",
        "nullif",
        "greatest",
        "least",
        "upper",
        "lower",
        "trim",
        "btrim",
        "ltrim",
        "rtrim",
        "length",
        "char_length",
        "character_length",
        "substring",
        "substr",
        "position",
        "strpos",
        "replace",
        "concat",
        "concat_ws",
        "split_part",
        "date_trunc",
        "date_part",
        "extract",
        "now",
        "current_date",
        "current_time",
        "current_timestamp",
        "to_char",
        "to_date",
        "to_timestamp",
        "round",
        "ceil",
        "ceiling",
        "floor",
        "abs",
        "sign",
        "cast",
        "timezone",
        "age",
        "justify_days",
        "justify_hours",
        "make_date",
        "make_timestamp",
        "overlay",
        "repeat",
        "reverse",
        "left",
        "right",
        "initcap",
        "md5",
        "row_number",
        "rank",
        "dense_rank",
        "lag",
        "lead",
        "first_value",
        "last_value",
        "nth_value",
        "count_if",
        "percentile_cont",
        "percentile_disc",
        "string_agg",
        "array_agg",
        "json_agg",
        "jsonb_agg",
        "json_build_object",
        "jsonb_build_object",
    }
)

#: Keywords that look like ``name(`` to the function scanner (``AND (``, ``IN (``,
#: ``CASE (``) but are SQL syntax, never calls.
_SQL_KEYWORDS: frozenset[str] = frozenset(
    {
        "and",
        "or",
        "not",
        "in",
        "is",
        "isnull",
        "notnull",
        "like",
        "ilike",
        "between",
        "case",
        "when",
        "then",
        "else",
        "end",
        "exists",
        "select",
        "from",
        "where",
        "group",
        "order",
        "having",
        "limit",
        "offset",
        "cast",
        "as",
        "on",
        "join",
        "full",
        "inner",
        "outer",
        "cross",
        "union",
        "all",
        "distinct",
        "over",
        "partition",
        "by",
        "rows",
        "range",
        "filter",
        "within",
    }
)

_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_ENTITY_RE = re.compile(r"^[a-z][a-z0-9_]*\.[A-Z][A-Za-z0-9_]*$")
_TYPE_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_PLACEHOLDER_RE = re.compile(r":([a-zA-Z][a-zA-Z0-9_]*)")
_FUNC_RE = re.compile(r"([a-zA-Z_][a-zA-Z0-9_]*)\s*\(")
_QUALIFIER_RE = re.compile(r"([a-zA-Z_][a-zA-Z0-9_]*)\s*\.\s*[a-zA-Z_]")
_STRING_RE = re.compile(r"'(?:''|[^'])*'")
_LINE_COMMENT_RE = re.compile(r"--[^\n]*")
_BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_WORD_RE = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]*")


class QueryReportError(errors.ValidationError):
    """A query report YAML or run request is invalid (HTTP 400)."""


def _fail(message: str) -> QueryReportError:
    return QueryReportError(message, field_errors=[{"field": "report", "message": message}])


def _strip_sql_noise(sql: str) -> str:
    """Remove string literals and comments so keyword scans see code only."""
    text = _STRING_RE.sub("''", sql)
    text = _BLOCK_COMMENT_RE.sub(" ", text)
    text = _LINE_COMMENT_RE.sub(" ", text)
    return text


@dataclass(frozen=True, slots=True)
class QueryParameter:
    """One declared report parameter (bound value, never interpolated)."""

    name: str
    type: str
    required: bool = False
    default: Any = None


@dataclass(slots=True)
class QueryReport:
    """A validated query report ready to run."""

    name: str
    title: str
    module: str
    entity: str
    scope: str = "rows"
    record_id_column: str | None = None
    reads: tuple[str, ...] = ()
    description: str = ""
    parameters: tuple[QueryParameter, ...] = ()
    columns: tuple[str, ...] = ()
    sql: str = ""

    @property
    def key(self) -> str:
        """Registry key: ``<module>.<name>`` as stored on Report rows."""
        return f"{self.module}.{self.name}"


def _coerce_value(raw: Any, type: str, name: str) -> Any:
    """Type-check one parameter value (400 on mismatch, never coerce blindly)."""
    if raw is None:
        return None
    try:
        if type == "text":
            if not isinstance(raw, str):
                raise ValueError("must be a string")
            return raw
        if type == "int":
            if isinstance(raw, bool) or not isinstance(raw, int):
                raise ValueError("must be an integer")
            return raw
        if type == "decimal":
            if isinstance(raw, bool) or not isinstance(raw, int | float | str):
                raise ValueError("must be a number")
            return Decimal(str(raw))
        if type == "boolean":
            if not isinstance(raw, bool):
                raise ValueError("must be a boolean")
            return raw
        if type == "date":
            if not isinstance(raw, str):
                raise ValueError("must be an ISO date string")
            return date.fromisoformat(raw)
        if type == "datetime":
            if not isinstance(raw, str):
                raise ValueError("must be an ISO datetime string")
            return datetime.fromisoformat(raw)
        if type == "uuid":
            if not isinstance(raw, str):
                raise ValueError("must be a UUID string")
            return UUID(raw)
    except (ValueError, InvalidOperation) as exc:
        raise _fail(f"Invalid parameter {name!r}: {exc}") from exc
    raise _fail(f"Invalid parameter {name!r}: unknown type {type!r}")  # pragma: no cover


def validate_query_report(data: Any, *, module: str, source: str) -> QueryReport:
    """Validate one ``metadata/reports/*.yaml`` document (raises 400).

    This is the registration gate: adversarial SQL (writes, stacked
    statements, ``pg_sleep``/``set_config`` smuggling, cross-schema
    reads, undeclared parameters) is rejected here, never at run time.
    """
    if not isinstance(data, dict):
        raise _fail(f"{source}: report must be a mapping")
    name = data.get("name")
    if not isinstance(name, str) or _NAME_RE.match(name) is None:
        raise _fail(f"{source}: 'name' must be like 'customers_by_status'")
    if Path(source).stem != name:
        raise _fail(f"{source}: file name must match report name {name!r}")
    title = data.get("title")
    if not isinstance(title, str) or not title.strip():
        raise _fail(f"{source}: 'title' is required")
    entity = data.get("entity")
    if not isinstance(entity, str) or _ENTITY_RE.match(entity) is None:
        raise _fail(f"{source}: 'entity' must be like 'crm.Customer'")
    scope = data.get("scope", "rows")
    if scope not in _SCOPES:
        raise _fail(f"{source}: 'scope' must be one of rows, aggregate")
    record_id_column = data.get("record_id_column")
    if scope == "rows":
        if not isinstance(record_id_column, str) or not record_id_column:
            raise _fail(f"{source}: row reports need 'record_id_column'")
        _check_identifier("record_id_column", record_id_column)
    elif record_id_column is not None:
        raise _fail(f"{source}: aggregate reports must not set 'record_id_column'")
    reads = data.get("reads", [entity])
    if (
        not isinstance(reads, list)
        or not reads
        or not all(isinstance(item, str) and _ENTITY_RE.match(item) for item in reads)
    ):
        raise _fail(f"{source}: 'reads' must be a non-empty list like ['crm.Customer']")
    if entity not in reads:
        raise _fail(f"{source}: 'reads' must include the report entity {entity!r}")
    raw_params = data.get("parameters", [])
    if not isinstance(raw_params, list):
        raise _fail(f"{source}: 'parameters' must be a list")
    parameters: list[QueryParameter] = []
    seen_params: set[str] = set()
    for item in raw_params:
        if not isinstance(item, dict):
            raise _fail(f"{source}: parameters must be objects")
        pname = item.get("name")
        ptype = item.get("type")
        if not isinstance(pname, str) or _TYPE_RE.match(pname) is None:
            raise _fail(f"{source}: parameter names must be identifiers")
        if pname in seen_params:
            raise _fail(f"{source}: duplicate parameter {pname!r}")
        seen_params.add(pname)
        if ptype not in _PARAM_TYPES:
            raise _fail(f"{source}: parameter {pname!r} has unknown type {ptype!r}")
        parameters.append(
            QueryParameter(
                name=pname,
                type=str(ptype),
                required=bool(item.get("required", False)),
                default=item.get("default"),
            )
        )
    raw_columns = data.get("columns")
    if (
        not isinstance(raw_columns, list)
        or not raw_columns
        or not all(isinstance(item, str) and item for item in raw_columns)
    ):
        raise _fail(f"{source}: 'columns' must be a non-empty list of result columns")
    if scope == "rows" and record_id_column not in raw_columns:
        raise _fail(f"{source}: 'columns' must include the record_id_column")
    sql = data.get("sql")
    if not isinstance(sql, str) or not sql.strip():
        raise _fail(f"{source}: 'sql' is required")
    _validate_sql(sql, source=source)
    declared = {param.name for param in parameters}
    used = set(_PLACEHOLDER_RE.findall(sql))
    # NOTE: ``::type`` casts look like placeholders to the scanner; a
    # cast target (``text``, ``numeric``, ...) is never a declared
    # parameter, so casts surface here as undeclared parameters and the
    # report must write them with a space (``:: numeric`` is not valid
    # SQL either — use CAST instead). Tenant scoping always uses the
    # engine-provided ``:tenant_id`` binding, never a declared parameter.
    undeclared = sorted(used - declared - {"tenant_id"})
    if undeclared:
        raise _fail(f"{source}: undeclared parameter {undeclared[0]!r} in sql")
    return QueryReport(
        name=name,
        title=title.strip(),
        module=module,
        entity=entity,
        scope=scope,
        record_id_column=record_id_column if scope == "rows" else None,
        reads=tuple(reads),
        description=str(data.get("description", "")),
        parameters=tuple(parameters),
        columns=tuple(str(column) for column in raw_columns),
        sql=sql.strip(),
    )


def _validate_sql(sql: str, *, source: str) -> None:
    """Reject anything that is not one read-only SELECT/WITH statement."""
    code = _strip_sql_noise(sql)
    if ";" in code:
        raise _fail(f"{source}: sql must be a single statement (no ';')")
    lowered = code.strip().lower()
    if not lowered.startswith("select") and not lowered.startswith("with"):
        raise _fail(f"{source}: sql must start with SELECT or WITH")
    words = {word.lower() for word in _WORD_RE.findall(code)}
    bad = sorted(words & set(_FORBIDDEN_VERBS))
    if bad:
        raise _fail(f"{source}: sql must not use {bad[0]!r}")
    compact = re.sub(r"\s+", " ", code.lower())
    if re.search(r"\bfor\s+(update|share)\b", compact):
        raise _fail(f"{source}: sql must not use row locking (FOR UPDATE / FOR SHARE)")
    for qualifier in _QUALIFIER_RE.findall(code):
        if qualifier.lower() in _FORBIDDEN_SCHEMAS:
            raise _fail(f"{source}: sql must not reference schema {qualifier.lower()!r}")
    for function in _FUNC_RE.findall(code):
        lowered_function = function.lower()
        if lowered_function in _SQL_KEYWORDS:
            continue
        if lowered_function not in _ALLOWED_FUNCTIONS:
            raise _fail(f"{source}: sql calls forbidden function {lowered_function!r}")
    if "tenant_id" not in code.lower():
        raise _fail(f"{source}: sql must scope rows by tenant_id")
    if re.search(r"\$[0-9]", code):
        raise _fail(f"{source}: sql must use :name parameters, not $n placeholders")
    if "%(" in code or "?" in code:
        raise _fail(f"{source}: sql must use :name parameters")


def _repo_root() -> Path:
    """Repository root above this file (absent when installed as a wheel)."""
    return Path(__file__).resolve().parents[5]


def discover_query_reports(
    *, repo_root: Path | None = None, modules: list[str] | None = None
) -> dict[str, QueryReport]:
    """Load and validate every ``metadata/reports/*.yaml`` in the repo.

    Invalid reports fail LOUDLY (``QueryReportError``): registration is
    the gate, so a hostile report breaks the install instead of running.
    """
    root = repo_root or _repo_root()
    modules_dir = root / "modules"
    found: dict[str, QueryReport] = {}
    if not modules_dir.is_dir():
        return found
    names = (
        modules
        if modules is not None
        else sorted(path.name for path in modules_dir.iterdir() if path.is_dir())
    )
    for module in names:
        reports_dir = modules_dir / module / "metadata" / "reports"
        if not reports_dir.is_dir():
            continue
        for path in sorted(reports_dir.glob("*.yaml")):
            with open(path, encoding="utf-8") as handle:
                data = yaml.safe_load(handle)
            report = validate_query_report(data, module=module, source=str(path))
            if report.key in found:
                raise QueryReportError(
                    f"{path}: duplicate query report {report.key!r}",
                    field_errors=[{"field": "report", "message": "duplicate query report"}],
                )
            found[report.key] = report
    return found


def load_query_report(key: str, *, repo_root: Path | None = None) -> QueryReport:
    """Load one query report by ``<module>.<name>`` (404 when unknown)."""
    reports = discover_query_reports(repo_root=repo_root)
    report = reports.get(key)
    if report is None:
        raise errors.NotFound(
            f"Unknown query report {key!r}",
            code="not_found",
            params={"report": key},
        )
    return report


def _bind_parameters(report: QueryReport, params: Any) -> tuple[str, list[Any]]:
    """Type-check caller parameters and rewrite ``:name`` to ``$n``.

    Every value travels as a bound parameter in declaration order
    (``:tenant_id`` first); nothing is ever interpolated into the SQL.
    """
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise _fail("Report parameters must be an object")
    unknown = sorted(name for name in params if name not in {p.name for p in report.parameters})
    if unknown:
        raise _fail(f"Unknown parameter {unknown[0]!r}")
    # NOTE: ``:tenant_id`` is engine-provided (the request's tenant, bound
    # at ``$1``), so a caller can never smuggle another tenant's rows
    # through a parameter — and the placeholder scan in validation already
    # forces every other ``:name`` to be a declared, type-checked
    # parameter. Nothing is ever interpolated: every value below travels
    # as a bound parameter.
    values: dict[str, Any] = {}
    for param in report.parameters:
        if param.name in params:
            values[param.name] = _coerce_value(params[param.name], param.type, param.name)
        elif param.required and param.default is None:
            raise _fail(f"Missing required parameter {param.name!r}")
        else:
            values[param.name] = _coerce_value(param.default, param.type, param.name)
    # NOTE: one placeholder per NAME (``:status`` twice is still ``$2``
    # twice), wrapped in an explicit CAST from the declared type.
    # Postgres cannot infer a parameter's type through ``OR``/``IS NULL``
    # branches (``($2 IS NULL OR status = $2)`` reads as ambiguous), so
    # the declared type rides in the SQL and ``None`` binds cleanly.
    # Values still travel only as bound parameters — never interpolated.
    positions: dict[str, int] = {"tenant_id": 1}
    casts: dict[str, str] = {"tenant_id": "uuid"}
    bound: list[Any] = [None]
    for param in report.parameters:
        casts[param.name] = _PG_TYPES[param.type]

    def _replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in positions:
            bound.append(values[name])
            positions[name] = len(bound)
        return f"CAST(${positions[name]} AS {casts[name]})"

    rewritten = _PLACEHOLDER_RE.sub(_replace, report.sql)
    return rewritten, bound


async def run_query_report(
    engine: EngineHandle, report: QueryReport, params: Any
) -> dict[str, Any]:
    """Run a validated query report as the caller (record rules apply)."""
    await engine.tx.connection.execute(f"SET LOCAL statement_timeout = '{QUERY_TIMEOUT_MS}ms'")
    await engine.tx.connection.execute("SET LOCAL transaction_read_only = ON")
    sql, bound = _bind_parameters(report, params)
    bound[0] = engine.tenant_id
    entity_bundle, _ = await _read_spec(engine.tx, engine.tenant_id, report.entity)
    entity_grants = await _bundle_for(engine, report.entity)
    await _ensure_any_grant(entity_grants, engine=engine, entity_key=report.entity, right="read")
    if report.scope == "aggregate":
        return await _run_aggregate_scope(engine, report, sql, bound)
    return await _run_rows_scope(engine, report, sql, bound, entity_bundle=entity_bundle)


async def _run_rows_scope(
    engine: EngineHandle, report: QueryReport, sql: str, bound: list[Any], *, entity_bundle: Any
) -> dict[str, Any]:
    """Wrap the report SQL in the caller's record-rule predicate."""
    assert report.record_id_column is not None
    column = _check_identifier("record_id_column", report.record_id_column)
    # NOTE: positional placeholders do not care that the wrapper's tenant
    # predicate textually follows the report SQL: the inner tenant takes
    # the next position after the report's bound values, then the record
    # predicate, then the row cap.
    inner_tenant_pos = len(bound) + 1
    record_clause, record_params = await _record_clause(
        engine,
        await _bundle_for(engine, report.entity),
        entity_bundle.spec,
        report.entity,
        "read",
        offset=len(bound) + 1,
    )
    inner_where = f"tenant_id = ${inner_tenant_pos} AND deleted_at IS NULL"
    inner_params: list[Any] = [engine.tenant_id]
    if record_clause is not None:
        inner_where += f" AND {record_clause}"
        inner_params.extend(record_params)
    limit_pos = len(bound) + len(inner_params) + 1
    # NOTE: the wrapper references only quoted identifiers from validated
    # metadata; report values stay bound parameters. Rows whose document
    # id the caller's record rules hide never leave the database.
    query = (
        f"SELECT r.* FROM ({sql}) r"
        f' WHERE r."{column}" IN ('
        f"SELECT id FROM {_qualified(entity_bundle)}"
        f" WHERE {inner_where}"
        f") LIMIT ${limit_pos}"
    )
    rows = await engine.tx.connection.fetch(query, *bound, *inner_params, QUERY_MAX_ROWS + 1)
    overflow = len(rows) > QUERY_MAX_ROWS
    page = rows[:QUERY_MAX_ROWS]
    return {
        "report": report.key,
        "columns": [{"name": name, "label": name} for name in report.columns],
        "rows": [{key: _jsonable(value) for key, value in dict(row).items()} for row in page],
        "truncated": overflow,
        "total": len(page),
    }


async def _run_aggregate_scope(
    engine: EngineHandle, report: QueryReport, sql: str, bound: list[Any]
) -> dict[str, Any]:
    """Run a pure-aggregate report: read grants everywhere, no record rules."""
    for entity_key in report.reads:
        grants = await _bundle_for(engine, entity_key)
        await _ensure_any_grant(grants, engine=engine, entity_key=entity_key, right="read")
        node = record_filter(
            grants,
            roles=engine.roles,
            user_id=str(engine.user_id),
            tenant_id=str(engine.tenant_id),
            entity_key=entity_key,
            right="read",
        )
        if node is not None:
            raise errors.PermissionDenied(
                f"Query report {report.key!r} needs row-level access:"
                f" {entity_key} has a record rule for your roles",
                code="forbidden",
                params={"report": report.key, "entity": entity_key},
            )
    rows = await engine.tx.connection.fetch(
        f"SELECT * FROM ({sql}) r LIMIT ${len(bound) + 1}", *bound, QUERY_MAX_ROWS + 1
    )
    overflow = len(rows) > QUERY_MAX_ROWS
    page = rows[:QUERY_MAX_ROWS]
    return {
        "report": report.key,
        "columns": [{"name": name, "label": name} for name in report.columns],
        "rows": [{key: _jsonable(value) for key, value in dict(row).items()} for row in page],
        "truncated": overflow,
        "total": len(page),
    }


def _jsonable(value: Any) -> Any:
    """Serialize numerics as strings where the REST API does (§20)."""
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, memoryview):
        return bytes(value).hex()
    return json.loads(json.dumps(value, default=str)) if isinstance(value, dict | list) else value
