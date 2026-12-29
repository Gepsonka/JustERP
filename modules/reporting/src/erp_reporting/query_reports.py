"""Parameterized query reports (issue #53, ARCHITECTURE.md §18).

Module developers ship parameterized SQL in
``modules/<name>/metadata/reports/*.yaml`` — never tenants, never raw
user SQL. SECURITY IS THE POINT:

- The SQL is validated at load (``validate_query_report``): it must be a
  single ``SELECT``/``WITH`` statement (no ``;`` multi-statements, no
  write/DDL/transaction verbs), call only allowlisted functions, never
  reference the ``meta``, ``core``, ``audit`` or ``auth`` schemas, and
  provably scope rows by ``tenant_id``: with ``:name`` mapped to ``$n``
  the statement must pass :func:`erp_core.data.tenant_sql.analyze` (every
  tenant table anchored to ``:tenant_id``, the request tenant at ``$1``).
- At run time the SQL executes in the request transaction on the
  tenant-scoped connection exactly like every other query (engine role,
  tenant guard, no owner connections), with a statement timeout, a row
  cap and a read-only transaction. Parameters travel ONLY as bound values,
  type-checked against the declared types — never interpolated.
- Record rules wrap every row-scoped report (`` scope: rows``): the
  report declares the document-id column (``record_id_column``) of its
  entity, and the engine runs
  ``SELECT ... FROM (<report sql>) r
     WHERE r.<id> IN (SELECT id FROM <entity table>
                      WHERE <caller's record-rule predicate>)``
  so rows the caller cannot read never appear. Reports that return no
  document ids (pure aggregates over several entities) declare
  ``scope: aggregate`` and are refused for any caller an access rule (a
  record rule, an owner-only grant, a User Permission) may hide documents
  from, on ANY entity the report reads or, for a child type, on its
  parents. They require read permission on every declared entity.
  ``reads:`` declares the entities the SQL touches: every table reference
  must resolve to a declared entity's real table (or a same-statement
  CTE), checked against the AST — an undeclared table is rejected at
  registration.
- Field permission levels are NOT applied to query reports (record
  rules are): the author is responsible for what ``columns`` reveals,
  so every query report carries ``allowed_roles`` (YAML-declared,
  defaulting to Tenant Admin only) and only those roles may run it.
"""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from typing import Any
from uuid import UUID

import sqlglot
import yaml
from erp_core import errors
from erp_core.data.tenant_sql import analyze
from erp_core.definitions.errors import DefinitionError
from erp_core.definitions.loader import load_definitions, module_folders
from erp_core.sdk import EngineHandle, ensure_any_grant, permission_bundle
from erp_core.sdk.query import (
    check_identifier,
    qualified,
    read_spec,
    record_clause,
    sees_every_row,
)
from erp_core.time_zones import current_zone, iso_text, read_moment
from sqlglot import exp as _exp
from sqlglot.errors import SqlglotError

__all__ = [
    "QUERY_MAX_ROWS",
    "QUERY_TIMEOUT_MS",
    "QueryReport",
    "QueryReportError",
    "discover_query_reports",
    "load_query_report",
    "require_runnable",
    "run_query_report",
    "validate_query_report",
]

#: Hard bounds for every query report run (server-side, §18).
QUERY_MAX_ROWS = 5000
QUERY_TIMEOUT_MS = 10_000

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

_PARAM_TYPES: frozenset[str] = frozenset(_PG_TYPES)

_SCOPES: frozenset[str] = frozenset({"rows", "aggregate"})

#: Schemas a report may never reference (the declared entities' own
#: tables are matched separately and live outside these).
_FORBIDDEN_SCHEMAS: frozenset[str] = frozenset(
    {"meta", "core", "audit", "auth", "identity", "information_schema", "pg_catalog", "pg_toast"}
)

#: Postgres functions a report may call (lowercase). Everything else —
#: ``pg_sleep``, ``set_config``, ``dblink``, ``generate_series``, custom
#: functions — is rejected at registration. sqlglot parses several of
#: these to its own canonical node names (``string_agg`` arrives as
#: ``GROUP_CONCAT``); ``_AST_FUNC_ALIASES`` maps those back before the
#: membership check, so this set names Postgres functions only.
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

#: sqlglot AST names that are not the Postgres spelling: mapped back to
#: the Postgres function before the allowlist check. Each value names a
#: real Postgres function from ``_ALLOWED_FUNCTIONS``.
_AST_FUNC_ALIASES: dict[str, str] = {
    "group_concat": "string_agg",
    "timestamp_trunc": "date_trunc",
    "time_to_str": "to_char",
    "str_to_date": "to_date",
    "str_to_time": "to_timestamp",
    "str_position": "position",
    "timestamp_from_parts": "make_timestamp",
    "j_s_o_n_array_agg": "json_agg",
}

#: AST nodes that end a report: writes, DDL, transactions, commands.
_READONLY_VIOLATIONS: tuple[type, ...] = (
    _exp.Delete,
    _exp.Update,
    _exp.Insert,
    _exp.Merge,
    _exp.Copy,
    _exp.Create,
    _exp.Drop,
    _exp.Alter,
    _exp.TruncateTable,
    _exp.Grant,
    _exp.Revoke,
    _exp.Command,
    _exp.Semicolon,
    _exp.Set,
    _exp.Transaction,
    _exp.Commit,
    _exp.Rollback,
    _exp.Analyze,
    _exp.Execute,
    _exp.Comment,
)

#: Table-function nodes: set-returning calls in FROM, never plain tables.
_TABLE_FUNCTION_NODES: tuple[type, ...] = (
    _exp.Unnest,
    _exp.ExplodingGenerateSeries,
    _exp.Lateral,
    _exp.TableFromRows,
)

#: Function nodes that are SQL syntax, not calls (operands still walk).
_SYNTAX_FUNC_NODES: tuple[type, ...] = (
    _exp.Cast,
    _exp.TryCast,
    _exp.Case,
    _exp.Exists,
    _exp.If,
    _exp.Connector,
    _exp.Not,
    _exp.JSONExtract,
    _exp.JSONExtractScalar,
)

_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_ENTITY_RE = re.compile(r"^[a-z][a-z0-9_]*\.[A-Z][A-Za-z0-9_]*$")
#: Column types PostgreSQL can't sort by, their arrays included: every built-in
#: type without an order (a test asks the database), and rows, which may hold one.
_UNSORTABLE_TYPES = frozenset(
    {
        "aclitem",
        "box",
        "cid",
        "circle",
        "gtsvector",
        "json",
        "jsonpath",
        "line",
        "lseg",
        "path",
        "pg_brin_bloom_summary",
        "pg_brin_minmax_multi_summary",
        "pg_ddl_command",
        "pg_snapshot",
        "point",
        "polygon",
        "record",
        "refcursor",
        "txid_snapshot",
        "void",
        "xid",
        "xml",
    }
)
#: ``:name`` placeholders in code segments (never inside literals or
#: comments — the rewrite walks the token stream, not the raw text).
#: A leading ``::`` is a cast, not a placeholder.
_PLACEHOLDER_RE = re.compile(r"(?<!:):([a-zA-Z][a-zA-Z0-9_]*)")
_DOLLAR_QUOTE_RE = re.compile(r"\$[A-Za-z_\x80-\U0010ffff][A-Za-z0-9_\x80-\U0010ffff]*\$|\$\$")
_ESTRING_RE = re.compile(r"\b[Ee]'")
_USTRING_RE = re.compile(r"\b[Uu]&['\"]")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0e-\x1f\x7f]")


class QueryReportError(errors.ValidationError):
    """A query report YAML or run request is invalid (HTTP 400)."""


def _fail(message: str) -> QueryReportError:
    return QueryReportError(message, field_errors=[{"field": "report", "message": message}])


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
    #: Whether the statement has an ``ORDER BY`` of its own.
    ordered: bool = False
    #: Roles that may run this report (YAML ``allowed_roles``, defaulting
    #: to Tenant Admin only). Field permission levels are NOT applied to
    #: query reports — the author is responsible for what ``columns``
    #: reveals — so the runnable-roles list is the access gate.
    allowed_roles: tuple[str, ...] = ("Tenant Admin",)
    #: Declared entities' real ``(schema, table)`` pairs, resolved from
    #: the entities' YAML at registration (parallel to ``reads``).
    resolved_tables: tuple[tuple[str, str], ...] = ()

    @property
    def key(self) -> str:
        """Registry key: ``<module>.<name>`` as stored on Report rows."""
        return f"{self.module}.{self.name}"


def _coerce_value(raw: Any, type: str, name: str) -> Any:
    """Type-check one parameter value (400 on mismatch, never coerce blindly)."""
    if raw is None:
        return None
    if isinstance(raw, str) and "\x00" in raw:
        raise _fail(f"Invalid parameter {name!r}: must not contain NUL bytes")
    try:
        if type == "text":
            if not isinstance(raw, str):
                raise ValueError("must be a string")
            return raw
        if type == "int":
            if isinstance(raw, bool) or not isinstance(raw, int):
                raise ValueError("must be an integer")
            if not -(2**63) <= raw < 2**63:
                raise ValueError("must fit in a bigint")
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
            return read_moment(raw)
        if type == "uuid":
            if not isinstance(raw, str):
                raise ValueError("must be a UUID string")
            return UUID(raw)
    except (ValueError, InvalidOperation) as exc:
        raise _fail(f"Invalid parameter {name!r}: {exc}") from exc
    raise _fail(f"Invalid parameter {name!r}: unknown type {type!r}")  # pragma: no cover


def validate_query_report(
    data: Any, *, module: str, source: str, repo_root: Path | None = None
) -> QueryReport:
    """Validate one ``metadata/reports/*.yaml`` document (raises 400).

    This is the registration gate: adversarial SQL (writes, stacked
    statements, quote-confusion smuggling, ``pg_sleep``/``set_config``
    calls, cross-schema reads, undeclared parameters) is rejected here,
    never at run time. A statement the validator cannot parse is
    rejected, never accepted.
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
        check_identifier("record_id_column", record_id_column)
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
        if not isinstance(pname, str) or _NAME_RE.match(pname) is None:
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
    sql = data.get("sql")
    if not isinstance(sql, str) or not sql.strip():
        raise _fail(f"{source}: 'sql' is required")
    raw_roles = data.get("allowed_roles", ["Tenant Admin"])
    if (
        not isinstance(raw_roles, list)
        or not raw_roles
        or not all(isinstance(role, str) and role.strip() for role in raw_roles)
    ):
        raise _fail(f"{source}: 'allowed_roles' must be a non-empty list of role names")
    root = repo_root or _repo_root()
    tables = _resolve_entity_tables(root, [str(item) for item in reads], source=source)
    expected_columns = [str(column) for column in raw_columns]
    if scope == "rows" and record_id_column not in raw_columns:
        raise _fail(f"{source}: 'columns' must include the record_id_column")
    used, ordered = _validate_sql(
        sql, source=source, tables=tables, expected_columns=expected_columns
    )
    declared = {param.name for param in parameters}
    # NOTE: tenant scoping always uses the engine-provided ``:tenant_id``
    # binding, never a declared parameter.
    undeclared = sorted(used - declared - {"tenant_id"})
    if undeclared:
        raise _fail(f"{source}: undeclared parameter {undeclared[0]!r} in sql")
    _check_tenant_scope(sql, source=source, types={param.name: param.type for param in parameters})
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
        ordered=ordered,
        allowed_roles=tuple(str(role) for role in raw_roles),
        resolved_tables=tuple(tables[str(item)] for item in reads),
    )


def _lex_sql(sql: str, *, source: str) -> list[tuple[str, str]]:
    r"""Split SQL into ``(kind, text)`` segments (quote-aware, no regex).

    Kinds are ``code``, ``string`` (``'...'``), ``quoted`` (``\"...\"``),
    ``linecomment`` and ``blockcomment``. The old scrubbing regex paired
    apostrophes living inside double-quoted identifiers and deleted the
    code between them — quote confusion that hid hostile calls — so this
    scanner walks the text once and rejects anything exotic that two
    parsers could read differently: dollar quoting, ``E``/``U&`` strings,
    nested block comments, unterminated literals, quotes inside quoted
    identifiers, semicolons in code, and non-ASCII whitespace or control
    characters. Report authors never need any of these.
    """
    if _CONTROL_RE.search(sql):
        raise _fail(f"{source}: sql must not contain control characters")
    for char in sql:
        if char.isspace() and char not in " \t\n\r\f":
            raise _fail(f"{source}: sql must not contain non-ASCII whitespace")
    if _DOLLAR_QUOTE_RE.search(sql):
        raise _fail(f"{source}: sql must not use dollar quoting")
    if _ESTRING_RE.search(sql):
        raise _fail(f"{source}: sql must not use E-strings")
    if _USTRING_RE.search(sql):
        raise _fail(f"{source}: sql must not use U& strings")
    segments: list[tuple[str, str]] = []
    buf: list[str] = []
    i = 0
    end = len(sql)

    def flush_code() -> None:
        if buf:
            segments.append(("code", "".join(buf)))
            buf.clear()

    while i < end:
        char = sql[i]
        pair = sql[i : i + 2]
        if char == "-" and pair == "--":
            flush_code()
            stop = sql.find("\n", i)
            stop = end if stop < 0 else stop
            segments.append(("linecomment", sql[i:stop]))
            i = stop
        elif char == "/" and pair == "/*":
            flush_code()
            depth = 0
            j = i
            while j < end:
                if sql[j : j + 2] == "/*":
                    depth += 1
                    if depth > 1:
                        raise _fail(f"{source}: sql must not nest block comments")
                    j += 2
                elif sql[j : j + 2] == "*/":
                    depth -= 1
                    j += 2
                    break
                else:
                    j += 1
            if depth != 0:
                raise _fail(f"{source}: sql has an unterminated block comment")
            segments.append(("blockcomment", sql[i:j]))
            i = j
        elif char == "'":
            flush_code()
            j = i + 1
            while j < end:
                if sql[j] == "'":
                    if sql[j + 1 : j + 2] == "'":
                        j += 2
                    else:
                        j += 1
                        break
                else:
                    j += 1
            else:
                raise _fail(f"{source}: sql has an unterminated string literal")
            segments.append(("string", sql[i:j]))
            i = j
        elif char == '"':
            flush_code()
            j = i + 1
            while j < end:
                if sql[j] == '"':
                    if sql[j + 1 : j + 2] == '"':
                        j += 2
                    else:
                        j += 1
                        break
                else:
                    j += 1
            else:
                raise _fail(f"{source}: sql has an unterminated quoted identifier")
            identifier = sql[i:j]
            if "'" in identifier or "\\" in identifier or "\x00" in identifier:
                raise _fail(f"{source}: sql quoted identifiers must not contain quotes")
            segments.append(("quoted", identifier))
            i = j
        else:
            buf.append(char)
            i += 1
    flush_code()
    for kind, text in segments:
        if kind == "code" and ";" in text:
            raise _fail(f"{source}: sql must be a single statement (no ';')")
        if kind == "code" and re.search(r"\$[0-9]", text):
            raise _fail(f"{source}: sql must use :name parameters, not $n placeholders")
    return segments


@lru_cache(maxsize=128)
def _module_tables(repo_root: Path, module: str) -> Mapping[str, str]:
    """The table of each entity of a module, by key; read once, a build never changes them."""
    shipped = load_definitions(module_folders(module, repo_root / "modules" / module)).entities
    return {item.definition.key: item.definition.to_json()["table"] for item in shipped}


def _resolve_entity_tables(
    repo_root: Path, reads: list[str], *, source: str
) -> dict[str, tuple[str, str]]:
    """Map declared entities to their real ``(schema, table)`` pairs.

    Read from the definitions the modules ship (the metadata sync builds
    tables from them), so the table gate needs no database and no tenant:
    an unknown entity is rejected here.
    """
    tables: dict[str, tuple[str, str]] = {}
    for entity_key in reads:
        try:
            table = _module_tables(repo_root, entity_key.partition(".")[0]).get(entity_key)
        except DefinitionError as error:
            raise _fail(f"{source}: {error}") from error
        if table is None:
            raise _fail(f"{source}: unknown entity {entity_key!r} in 'reads'")
        schema, _, name = table.partition(".")
        tables[entity_key] = (schema, name)
    return tables


def _func_call_name(node: Any) -> str:
    """Final identifier of a function call (lowercase, quotes folded)."""
    this = node.this
    if isinstance(this, str):
        return this.lower()
    if isinstance(this, _exp.Dot):
        right = this.right
        return (right.name if hasattr(right, "name") else str(right)).lower()
    if isinstance(this, _exp.Identifier):
        return this.name.lower()
    return ""


def _validate_sql(
    sql: str,
    *,
    source: str,
    tables: dict[str, tuple[str, str]],
    expected_columns: list[str],
) -> tuple[set[str], bool]:
    """Validate report SQL through its AST (raises 400 on anything exotic).

    The lexical pre-check rejects encodings two parsers could read
    differently; ``sqlglot`` (Postgres dialect) then parses the single
    statement and the walk enforces the contract: a ``Select``/``Union``
    root only, no DML/DDL/transaction/locking nodes anywhere (including
    data-modifying CTEs), every function call allowlisted by its final
    identifier (quoted, case-folded and schema-qualified spellings all
    resolve to the same call), every table reference a declared
    entity's real table or a same-statement CTE, and tenant scoping.
    A statement sqlglot cannot parse is REJECTED, never accepted.
    Returns the ``:name`` placeholders the AST carries, and whether the
    statement has an ``ORDER BY``.
    """
    _lex_sql(sql, source=source)
    try:
        statements = sqlglot.parse(sql, read="postgres")
    except SqlglotError as exc:
        raise _fail(f"{source}: sql could not be parsed ({exc})") from exc
    statements = [item for item in statements if item is not None]
    if len(statements) != 1:
        raise _fail(f"{source}: sql must be a single SELECT statement")
    root = statements[0]
    if isinstance(root, _exp.Union):
        branches = list(_union_branches(root))
        if not branches:
            raise _fail(f"{source}: sql must be a SELECT statement")
    elif isinstance(root, _exp.Select):
        branches = [root]
    else:
        raise _fail(f"{source}: sql must be a SELECT statement")
    # The engine completes the order at the end of the text, where these follow it.
    if root.args.get("limit") or root.args.get("offset"):
        raise _fail(
            f"{source}: LIMIT, OFFSET and FETCH can't end a report; use them in a subquery"
            " and order outside it"
        )
    ordered = root.args.get("order") is not None
    distinct = root.args.get("distinct")  # ``True`` or ``False`` on a UNION
    if isinstance(distinct, _exp.Distinct) and distinct.args.get("on") and not ordered:
        raise _fail(f"{source}: DISTINCT ON needs an ORDER BY")
    ctes = {cte.alias.lower() for cte in root.find_all(_exp.CTE) if cte.alias}
    declared = {(schema, name) for schema, name in tables.values()}
    placeholders: set[str] = set()
    for node in root.walk():
        if isinstance(node, _exp.Placeholder):
            placeholders.add(node.name)
            continue
        if isinstance(node, _exp.Parameter):
            raise _fail(f"{source}: sql must use :name parameters, not $n placeholders")
        if isinstance(node, (_exp.Into, _exp.Lock, _exp.LockingStatement)):
            raise _fail(f"{source}: sql must not lock rows or select into")
        if isinstance(node, _READONLY_VIOLATIONS):
            raise _fail(f"{source}: sql must be a read-only SELECT")
        if isinstance(node, _TABLE_FUNCTION_NODES):
            raise _fail(f"{source}: sql must not call table functions")
        # NOTE: boolean connectors (AND/OR/NOT), CASE/IF, EXISTS, casts
        # and the ``->``/``->>`` extraction operators are syntax, not
        # calls — their operands still walk.
        if isinstance(node, _exp.Func) and not isinstance(node, _SYNTAX_FUNC_NODES):
            if isinstance(node, _exp.Anonymous):
                name = _func_call_name(node)
            else:
                name = _AST_FUNC_ALIASES.get(node.sql_name().lower(), node.sql_name().lower())
            if name not in _ALLOWED_FUNCTIONS:
                raise _fail(f"{source}: sql calls forbidden function {name!r}")
        if isinstance(node, _exp.Table):
            schema = (node.db or "").lower()
            name = (node.name or "").lower()
            if not name:
                raise _fail(f"{source}: sql must not call table functions")
            if schema == "" and name in ctes:
                continue
            if schema in _FORBIDDEN_SCHEMAS:
                raise _fail(f"{source}: sql must not reference schema {schema!r}")
            if (schema, name) not in declared:
                raise _fail(
                    f"{source}: sql reads undeclared table"
                    f" {f'{schema}.' if schema else ''}{name!r} (declare it in 'reads')"
                )
    # NOTE: the tenant scope is a bound ``:tenant_id`` predicate, not a
    # substring: selecting a column merely named ``tenant_id`` without
    # filtering on it is rejected (``_check_tenant_scope`` then proves
    # every table reference is anchored to it).
    if "tenant_id" not in placeholders:
        raise _fail(f"{source}: sql must scope rows by tenant_id")
    _check_produced_columns(branches, expected_columns, source=source)
    return placeholders, ordered


def _union_branches(root: Any) -> Any:
    """Top-level SELECT branches of a UNION (nested unions flattened)."""
    from sqlglot import exp as _exp

    for side in (root.args.get("this"), root.args.get("expression")):
        if isinstance(side, _exp.Union):
            yield from _union_branches(side)
        elif isinstance(side, _exp.Select):
            yield side


def _check_produced_columns(
    branches: list[Any], expected_columns: list[str], *, source: str
) -> None:
    """Every branch must produce the declared result columns.

    A ``record_id_column`` or ``columns`` entry the SQL never selects
    would fail at run time with a raw database error; it fails here
    instead. ``SELECT *`` branches cannot be proven statically and are
    left to the run (explicit columns are preferred).
    """
    for branch in branches:
        produced = {name.lower() for name in branch.named_selects}
        if "*" in produced:
            continue
        missing = [column for column in expected_columns if column.lower() not in produced]
        if missing:
            raise _fail(
                f"{source}: sql does not produce column {missing[0]!r}"
                " (it must select every declared column)"
            )


def _repo_root() -> Path:
    """Repository root above this file (absent when installed as a wheel).

    Found by walking up to the first directory that holds the ``modules/``
    tree next to ``pyproject.toml`` — never by a fixed depth, which
    breaks the moment the file moves.
    """
    here = Path(__file__).resolve()
    for parent in (here.parent, *here.parents):
        if (parent / "modules").is_dir() and (parent / "pyproject.toml").is_file():
            return parent
    return here.parents[4]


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
            report = validate_query_report(data, module=module, source=str(path), repo_root=root)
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
    # The rewrite walks the token stream (``_lex_sql``): a ``:name``
    # inside a string literal or a comment is text, never a placeholder.
    sql, order = _positional_sql(
        report.sql,
        source=f"report {report.key}",
        types={param.name: param.type for param in report.parameters},
    )
    return sql, [None, *(values[name] for name in order[1:])]


def _positional_sql(sql: str, *, source: str, types: dict[str, str]) -> tuple[str, list[str]]:
    """Rewrite ``:name`` placeholders to ``CAST($n AS type)`` (the executed text).

    ``:tenant_id`` is always ``$1``; every other name takes the next
    position on first use (``:status`` twice is still ``$2`` twice).
    Returns the text and the parameter names in position order. Used both
    to run a report and to prove its tenant scope at registration, so the
    proven text is exactly the executed text.
    """
    positions: dict[str, int] = {"tenant_id": 1}
    casts: dict[str, str] = {"tenant_id": "uuid"}
    order: list[str] = ["tenant_id"]
    for name, type_ in types.items():
        casts[name] = _PG_TYPES[type_]

    def _replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in positions:
            order.append(name)
            positions[name] = len(order)
        return f"CAST(${positions[name]} AS {casts[name]})"

    # NOTE: comments are dropped from the executed text (strings and
    # quoted identifiers are kept): a trailing ``-- comment`` would
    # otherwise swallow the record-rule wrapper the engine appends.
    # Comments never change semantics, so validated SQL still runs as
    # validated — only without its commentary.
    parts: list[str] = []
    for kind, text in _lex_sql(sql, source=source):
        if kind == "code":
            parts.append(_PLACEHOLDER_RE.sub(_replace, text))
        elif kind in ("string", "quoted"):
            parts.append(text)
    return "".join(parts), order


def _with_tie_breakers(sql: str, ordinals: list[int], *, ordered: bool) -> str:
    """``sql`` with the result columns at ``ordinals`` added to the end of its own order.

    Rows the report's ``ORDER BY`` leaves tied (all of them, without one) are
    then sorted by what they show, so they come out the same each time. ``sql``
    is the executed text, without comments, and nothing follows its order:
    :func:`_validate_sql` refuses an outermost ``LIMIT``, ``OFFSET`` and ``FETCH``.
    """
    if not ordinals:
        return sql
    keys = ", ".join(str(ordinal) for ordinal in ordinals)
    return f"{sql}{',' if ordered else ' ORDER BY'} {keys}"


def _check_tenant_scope(sql: str, *, source: str, types: dict[str, str]) -> None:
    """Reject report SQL whose tenant scope the engine cannot prove.

    Tenant isolation lives in the engine (issue #343): the executed text
    (``:name`` mapped to ``$n``) must pass
    :func:`erp_core.data.tenant_sql.analyze` — every tenant table anchored
    by ``alias.tenant_id = :tenant_id`` or a join on ``tenant_id`` to an
    anchored table — and every tenant anchor must be ``:tenant_id`` itself,
    never a caller-supplied parameter.
    """
    text, order = _positional_sql(sql, source=source, types=types)
    analysis = analyze(text)
    if analysis.violations:
        raise _fail(
            f"{source}: sql is not provably tenant-scoped: {analysis.violations[0]}"
            " (anchor every table with <alias>.tenant_id = :tenant_id, or join it on"
            " tenant_id to an anchored table)"
        )
    foreign = sorted(position for position in analysis.tenant_params if position != 1)
    if foreign:
        raise _fail(
            f"{source}: sql scopes tenant_id by parameter {order[foreign[0] - 1]!r};"
            " tenant predicates must use :tenant_id"
        )


async def _assert_tables_match(engine: EngineHandle, report: QueryReport) -> None:
    """Refuse runs whose declared tables drifted from compiled metadata.

    Registration resolves ``reads:`` to real ``(schema, table)`` pairs
    from the entities' YAML; the run re-checks them against the
    tenant-compiled metadata so a report can never execute against a
    table it did not declare.
    """
    from erp_core.metadata.compiler import get_compiled_entity

    for entity_key, (schema, name) in zip(report.reads, report.resolved_tables, strict=True):
        try:
            compiled, _ = await get_compiled_entity(
                engine.tx, tenant_id=engine.tenant_id, entity_key=entity_key
            )
        except errors.NotFound:
            raise errors.ValidationError(
                f"Query report {report.key!r} reads unknown entity {entity_key!r}",
                field_errors=[{"field": "report", "message": "unknown entity"}],
            ) from None
        actual_schema, _, actual_name = compiled.table.partition(".")
        if (actual_schema.lower(), actual_name.lower()) != (schema, name):
            raise errors.ValidationError(
                f"Query report {report.key!r} table drift for {entity_key!r}",
                field_errors=[{"field": "report", "message": "table drift"}],
            )


async def require_runnable(engine: EngineHandle, report: QueryReport) -> None:
    """Refuse callers the report is not for (role list, read grants, hidden rows)."""
    entity_grants = await permission_bundle(engine, report.entity)
    await ensure_any_grant(entity_grants, engine=engine, entity_key=report.entity, right="read")
    # NOTE: field permission levels are NOT applied to query reports —
    # columns are the author's responsibility — so the runnable-roles
    # list is the access gate (unknown roles read 404, never 403).
    if set(engine.roles).isdisjoint(report.allowed_roles):
        raise errors.NotFound(
            f"Unknown query report {report.key!r}",
            code="not_found",
            params={"report": report.key},
        )
    await _assert_tables_match(engine, report)
    if report.scope != "aggregate":
        return
    for entity_key in report.reads:
        grants = await permission_bundle(engine, entity_key)
        await ensure_any_grant(grants, engine=engine, entity_key=entity_key, right="read")
        if not await sees_every_row(engine, entity_key):
            raise errors.PermissionDenied(
                f"Query report {report.key!r} needs row-level access:"
                f" you cannot see every {entity_key} document",
                code="forbidden",
                params={"report": report.key, "entity": entity_key},
            )


async def run_query_report(
    engine: EngineHandle, report: QueryReport, params: Any
) -> dict[str, Any]:
    """Run a validated query report as the caller (record rules apply)."""
    await engine.tx.connection.execute(f"SET LOCAL statement_timeout = '{QUERY_TIMEOUT_MS}ms'")
    # NOTE: the read-only flag is transaction-scoped, and the worker
    # marks the run row in the SAME transaction afterwards — so the
    # report executes inside a savepoint whose release undoes the flag
    # (a mid-transaction toggle back is rejected by Postgres).
    async with engine.tx.connection.transaction():
        await engine.tx.connection.execute("SET LOCAL transaction_read_only = ON")
        sql, bound = _bind_parameters(report, params)
        bound[0] = engine.tenant_id
        entity_bundle, _ = await read_spec(engine.tx, engine.tenant_id, report.entity)
        await require_runnable(engine, report)
        async with _own_time_zone(engine):
            if report.scope == "aggregate":
                return await _run_aggregate_scope(engine, report, sql, bound)
            return await _run_rows_scope(engine, report, sql, bound, entity_bundle=entity_bundle)


@asynccontextmanager
async def _own_time_zone(engine: EngineHandle) -> AsyncIterator[None]:
    """``current_date``, ``date_trunc`` and casts to a date count the caller's days.

    After an error the savepoint around the report puts the setting back.
    """
    set_zone = "SELECT set_config('TimeZone', $1, true)"
    before = await engine.tx.connection.fetchval("SELECT current_setting('TimeZone')")
    await engine.tx.connection.execute(set_zone, current_zone().key)
    yield
    await engine.tx.connection.execute(set_zone, before)


async def _in_fixed_order(engine: EngineHandle, report: QueryReport, sql: str) -> str:
    """The report's SQL with its order completed (:func:`_with_tie_breakers`).

    The database names the result columns: a report may select ``*``.
    """
    statement = await engine.tx.connection.prepare(sql)
    return _with_tie_breakers(
        sql,
        [
            ordinal
            for ordinal, attribute in enumerate(statement.get_attributes(), start=1)
            if attribute.type.name.removesuffix("[]") not in _UNSORTABLE_TYPES  # arrays too
            and attribute.type.kind != "composite"
        ],
        ordered=report.ordered,
    )


async def _run_rows_scope(
    engine: EngineHandle, report: QueryReport, sql: str, bound: list[Any], *, entity_bundle: Any
) -> dict[str, Any]:
    """Wrap the report SQL in the caller's record-rule predicate."""
    assert report.record_id_column is not None
    column = check_identifier("record_id_column", report.record_id_column)
    # NOTE: the wrapper's tenant predicate reuses the report's ``$1``
    # (``:tenant_id``, the request tenant); the record predicate takes the
    # positions after the report's bound values, then the row cap.
    clause, record_params = await record_clause(
        engine,
        await permission_bundle(engine, report.entity),
        entity_bundle.spec,
        report.entity,
        "read",
        offset=len(bound),
    )
    inner_where = "deleted_at IS NULL"
    inner_params: list[Any] = []
    if clause is not None:
        inner_where += f" AND {clause}"
        inner_params.extend(record_params)
    # NOTE: the wrapper references only quoted identifiers from validated
    # metadata; report values stay bound parameters. Rows whose document
    # id the caller's record rules hide never leave the database.
    # The page must keep the report's order, which PostgreSQL doesn't promise
    # through a join: an ``IN`` may be planned as one that reorders the rows. An
    # ``EXISTS`` inside ``IS TRUE`` never is one, so it only filters the sorted
    # rows, and the row cap stops early. PostgreSQL may look up the rows one by
    # one or hash the documents once. The count needs no order and keeps the ``IN``.
    visible = (
        f"SELECT r.* FROM ({await _in_fixed_order(engine, report, sql)}) r WHERE (EXISTS ("
        f"SELECT 1 FROM {qualified(entity_bundle)} e"
        f' WHERE e.tenant_id = $1 AND e.id = r."{column}" AND {inner_where})) IS TRUE'
    )
    counted = (
        f"SELECT r.* FROM ({sql}) r"
        f' WHERE r."{column}" IN ('
        f"SELECT e.id FROM {qualified(entity_bundle)} e"
        f" WHERE e.tenant_id = $1 AND {inner_where})"
    )
    return await _first_rows(engine, report, visible, counted, [*bound, *inner_params])


async def _run_aggregate_scope(
    engine: EngineHandle, report: QueryReport, sql: str, bound: list[Any]
) -> dict[str, Any]:
    """Run a pure-aggregate report (:func:`require_runnable` saw to the hidden documents)."""
    ordered = await _in_fixed_order(engine, report, sql)
    return await _first_rows(
        engine, report, f"SELECT r.* FROM ({ordered}) r", f"SELECT r.* FROM ({sql}) r", bound
    )


async def _first_rows(
    engine: EngineHandle, report: QueryReport, query: str, counted: str, bound: list[Any]
) -> dict[str, Any]:
    """The rows of ``query`` up to the cap, and how many there are in all (``counted``).

    Callers pass the whole statements: `tools/ci/check_tenant_sql.py` can't read
    one that is put together from parts.
    """
    rows = await engine.tx.connection.fetch(
        f"SELECT * FROM ({query}) shown LIMIT ${len(bound) + 1}", *bound, QUERY_MAX_ROWS + 1
    )
    overflow = len(rows) > QUERY_MAX_ROWS
    page = rows[:QUERY_MAX_ROWS]
    total_rows = len(page)
    if overflow:
        total_rows = await engine.tx.connection.fetchval(
            f"SELECT COUNT(*) FROM ({counted}) counted", *bound
        )
    return {
        "report": report.key,
        "columns": [{"name": name, "label": name} for name in report.columns],
        "rows": [{key: cell_value(value) for key, value in dict(row).items()} for row in page],
        "truncated": overflow,
        "total": len(page),
        "total_rows": total_rows,
    }


def cell_value(value: Any) -> Any:
    """A database value as plain data; a ``Decimal`` stays one until it is written."""
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime) and value.tzinfo is not None:
        return iso_text(value)
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, memoryview):
        return bytes(value).hex()
    return json.loads(json.dumps(value, default=str)) if isinstance(value, dict | list) else value
