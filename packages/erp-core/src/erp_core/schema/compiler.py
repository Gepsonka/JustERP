"""Entity metadata to SQLAlchemy Core tables (issue #365, ADR 0013).

The entity YAML is the single source of a module's schema: this module turns
it into a :class:`sqlalchemy.MetaData` holding the module's tables, from
which ``erp db revision`` generates the migrations. It is pure (no database)
and deterministic: the same metadata gives the same tables, in the same
order, with the same names.

Every entity table gets the standard shape (:mod:`erp_core.schema.standard`).
Fields (:mod:`erp_core.schema.fields`) add their column, NOT NULL and default,
a CHECK for ``options.choices``, a unique index for ``unique`` and a composite
foreign key for a link (:mod:`erp_core.schema.links`). What fields cannot say,
the entity's ``checks`` and ``indexes`` blocks do.

Two kinds of index are *not* here, because they are managed while the system
runs, not by migrations: the ``(tenant_id, <field>, id)`` indexes of list and
filter fields and the per-tenant custom-field indexes
(:mod:`erp_core.metadata.indexes`).
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import sqlalchemy as sa
import sqlglot
from sqlalchemy.sql.elements import ColumnElement
from sqlglot import exp

from erp_core.kernel.sync import load_kernel_metadata
from erp_core.metadata.indexes import (
    MAX_IDENTIFIER_BYTES,
    bounded_identifier,
    field_index_name,
)
from erp_core.metadata.sync import load_module_metadata
from erp_core.modules.manifest import ModuleManifest
from erp_core.schema.errors import SchemaError
from erp_core.schema.fields import COLUMN_TYPES, column_default, field_choices, is_stored
from erp_core.schema.links import check_child_table, child_tables, classify_link
from erp_core.schema.sql import (
    quote_identifier,
    quote_literal,
    raw_sql,
    refuse_control_characters,
)
from erp_core.schema.standard import add_standard_indexes, standard_columns

__all__ = ["EntityCatalog", "compile_module_schema", "load_entity_catalog"]

#: Entity key (``crm.Customer``) to its YAML definition, for every module of
#: the build and the kernel.
type EntityCatalog = Mapping[str, Mapping[str, Any]]

_ON_DELETE: Final = {"restrict": "RESTRICT", "cascade": "CASCADE", "set_null": "SET NULL"}

_IDENTIFIER: Final = re.compile(r"^[a-z_][a-z0-9_]*$")


def load_entity_catalog(repo_root: Path, modules: Sequence[str]) -> dict[str, dict[str, Any]]:
    """The validated entity definitions of ``modules`` and the kernel, by entity key."""
    loaded = [load_module_metadata(name, repo_root=repo_root) for name in modules]
    loaded.append(load_kernel_metadata(repo_root=repo_root))
    return {
        entity.key: json.loads(entity.definition)
        for metadata in loaded
        for entity in metadata.entities
    }


def compile_module_schema(manifest: ModuleManifest, catalog: EntityCatalog) -> sa.MetaData:
    """Every table of one module, as ``MetaData(schema=<module>)``.

    Tables of other modules that a foreign key references appear as stubs
    (their key columns only) under their own schema. Raises
    :class:`SchemaError` for metadata that has no valid schema.
    """
    metadata = sa.MetaData(schema=manifest.name)
    own = {
        key: definition
        for key, definition in sorted(catalog.items())
        if key.partition(".")[0] == manifest.name
    }
    parents = _child_parents(own)
    for key, definition in own.items():
        _EntityCompiler(manifest, catalog, metadata, key, definition, parents.get(key, ())).build()
    _refuse_duplicate_indexes(metadata, manifest.name)
    return metadata


def _child_parents(own: EntityCatalog) -> dict[str, tuple[str, ...]]:
    """The parent entities of every child entity of the module."""
    parents: dict[str, set[str]] = {}
    for key, definition in own.items():
        for field, target in child_tables(definition):
            check_child_table(key, field, target)
            parents.setdefault(target, set()).add(key)
    return {child: tuple(sorted(keys)) for child, keys in parents.items()}


def _refuse_duplicate_indexes(metadata: sa.MetaData, schema: str) -> None:
    """Index names are unique per Postgres schema, not per table."""
    seen: dict[str, str] = {}
    for table in metadata.sorted_tables:
        if table.schema != schema:
            continue
        for index in table.indexes:
            other = seen.setdefault(str(index.name), table.name)
            if other != table.name:
                raise SchemaError(
                    f"index name {index.name!r} is used by both {schema}.{other} and"
                    f" {schema}.{table.name}: names are unique within a schema"
                )


def _split_table(key: str, definition: Mapping[str, Any]) -> tuple[str, str]:
    """``(schema, table)`` of an entity; the schema must be its module's."""
    schema, _, table = str(definition["table"]).partition(".")
    if len(table) > MAX_IDENTIFIER_BYTES:
        raise SchemaError(
            f"{key}: table name {table!r} is longer than {MAX_IDENTIFIER_BYTES} characters"
        )
    if schema != key.partition(".")[0] or not _IDENTIFIER.match(table):
        raise SchemaError(
            f"{key}: 'table' must be '{key.partition('.')[0]}.<snake_case name>',"
            f" got {definition['table']!r}"
        )
    return schema, table


@dataclass(slots=True)
class _EntityCompiler:
    """Builds one entity's table in ``metadata``."""

    manifest: ModuleManifest
    catalog: EntityCatalog
    metadata: sa.MetaData
    key: str
    definition: Mapping[str, Any]
    parents: tuple[str, ...]

    def build(self) -> sa.Table:
        """Compile the entity: columns first, then what refers to them."""
        _, name = _split_table(self.key, self.definition)
        if self.definition.get("ledger") is not None:
            raise SchemaError(
                f"{self.key}: ledger tables are not generated yet (issue #365, part 2). Write"
                f" this module's migrations by hand and add {self.manifest.name!r} to"
                " HAND_WRITTEN_MODULES in tools/erp-cli/src/erp_cli/schema.py"
            )
        table = sa.Table(name, self.metadata, *standard_columns(name, is_child=self._is_child))
        add_standard_indexes(table, is_child=self._is_child)
        if self.definition.get("singleton", False):
            sa.Index(
                bounded_identifier(f"ux_{name}_singleton_tenant"), table.c.tenant_id, unique=True
            )
        fields = [f for f in self.definition.get("fields", []) if is_stored(f)]
        for field in fields:
            self._add_field(table, field)
        for check in self.definition.get("checks", []):
            self._add_check(table, check)
        for index in self.definition.get("indexes", []):
            self._add_index(table, index)
        for field in fields:
            if field["type"] == "link":
                self._add_link(table, field)
        if self._is_child and len(self.parents) == 1:
            # A child of several parent entities has no single table to reference.
            self._add_foreign_key(table, "parent_id", self.parents[0], "CASCADE")
        return table

    @property
    def _is_child(self) -> bool:
        return bool(self.definition.get("is_child", False))

    # -- Fields -----------------------------------------------------------
    def _add_field(self, table: sa.Table, field: Mapping[str, Any]) -> None:
        name, kind, where = str(field["name"]), str(field["type"]), f"{self.key}.{field['name']}"
        if kind not in COLUMN_TYPES:
            raise SchemaError(f"{where}: unknown field type {kind!r}")
        if not _IDENTIFIER.match(name) or len(name) > MAX_IDENTIFIER_BYTES:
            raise SchemaError(f"{where}: a field name must be a snake_case identifier")
        if name in table.c:
            raise SchemaError(f"{where}: the column already exists (standard column or duplicate)")
        default = column_default(field, where=where)
        nullable = (field.get("column") or {}).get(
            "nullable", not field.get("required", False) and default is None
        )
        table.append_column(
            sa.Column(
                name,
                COLUMN_TYPES[kind](),
                nullable=nullable,
                server_default=None if default is None else raw_sql(default),
            )
        )
        self._add_choices_check(table, field, where)
        if field.get("unique", field.get("unique_field", False)):
            # Soft-deleted rows keep their values, so they leave the index.
            sa.Index(
                bounded_identifier(f"uq_{table.name}_tenant_id_{name}"),
                table.c.tenant_id,
                table.c[name],
                unique=True,
                postgresql_where=raw_sql("deleted_at IS NULL"),
            )

    def _add_choices_check(self, table: sa.Table, field: Mapping[str, Any], where: str) -> None:
        choices = field_choices(field, where=where)
        if not choices:
            return
        name = str(field["name"])
        column = quote_identifier(name)
        options = ", ".join(quote_literal(choice, where=where) for choice in choices)
        condition = (
            f"{column} <@ ARRAY[{options}]::text[]"
            if field["type"] == "multi_select"
            else f"{column} IN ({options})"
        )
        if table.c[name].nullable:
            condition = f"{column} IS NULL OR {condition}"
        table.append_constraint(
            sa.CheckConstraint(
                raw_sql(condition), name=bounded_identifier(f"ck_{table.name}_{name}")
            )
        )

    # -- Entity-level constraints and indexes -------------------------------
    def _add_check(self, table: sa.Table, check: Mapping[str, Any]) -> None:
        where = f"{self.key}.checks"
        name = self._explicit_name(check, ("ck_",), where)
        if name in {constraint.name for constraint in table.constraints}:
            raise SchemaError(f"{where}: {name!r} is defined twice")
        expression = self._expression(table, check.get("expression"), f"{where}.{name}")
        table.append_constraint(sa.CheckConstraint(raw_sql(expression), name=name))

    def _add_index(self, table: sa.Table, index: Mapping[str, Any]) -> None:
        where = f"{self.key}.indexes"
        unique = bool(index.get("unique", False))
        name = self._explicit_name(index, ("uq_", "ux_") if unique else ("ix_",), where)
        where = f"{where}.{name}"
        if name in {existing.name for existing in table.indexes}:
            raise SchemaError(f"{where}: the index already exists")
        if name in {field_index_name(table.name, column.name) for column in table.columns}:
            raise SchemaError(f"{where}: the name is reserved for the engine's field indexes")
        parts = index.get("columns")
        if not isinstance(parts, list) or not parts:
            raise SchemaError(f"{where}: 'columns' must list at least one column")
        predicate = index.get("where")
        options: dict[str, Any] = {}
        if predicate is not None:
            options["postgresql_where"] = raw_sql(self._expression(table, predicate, where))
        sa.Index(
            name,
            table.c.tenant_id,
            *(self._index_part(table, part, where) for part in parts),
            unique=unique,
            **options,
        )

    def _index_part(self, table: sa.Table, part: object, where: str) -> ColumnElement[Any]:
        """One key of an index: a column name, or a mapping with a column or an expression."""
        spec: Mapping[str, Any] = part if isinstance(part, Mapping) else {"column": part}
        if ("column" in spec) == ("expression" in spec):
            raise SchemaError(f"{where}: an index key is either a 'column' or an 'expression'")
        element: ColumnElement[Any]
        if "column" in spec:
            column = str(spec["column"])
            if column not in table.c:
                raise SchemaError(f"{where}: unknown column {column!r}")
            if column == "tenant_id":
                raise SchemaError(f"{where}: tenant_id is always the first key, leave it out")
            element = table.c[column]
        else:
            sql = self._expression(table, spec["expression"], where)
            element = raw_sql(f"({sql})")
        return element.desc() if spec.get("descending", False) else element

    def _explicit_name(
        self, block: Mapping[str, Any], prefixes: tuple[str, ...], where: str
    ) -> str:
        name = block.get("name")
        if (
            not isinstance(name, str)
            or not _IDENTIFIER.match(name)
            or not name.startswith(prefixes)
            or len(name) > MAX_IDENTIFIER_BYTES
        ):
            raise SchemaError(
                f"{where}: 'name' must be a snake_case identifier of at most"
                f" {MAX_IDENTIFIER_BYTES} bytes starting with {' or '.join(prefixes)},"
                f" got {name!r}"
            )
        return name

    def _expression(self, table: sa.Table, sql: object, where: str) -> str:
        """Check a hand-written SQL condition: this row's columns and built-ins only."""
        if not isinstance(sql, str) or not sql.strip():
            raise SchemaError(f"{where}: the expression must be a non-empty string")
        refuse_control_characters(sql, where=where, allow_newline=True)
        try:
            tree = sqlglot.parse_one(sql, read="postgres")
        except sqlglot.errors.SqlglotError as exc:
            raise SchemaError(f"{where}: cannot parse {sql!r}: {exc}") from exc
        if not isinstance(tree, exp.Condition) or tree.find(exp.Query) is not None:
            raise SchemaError(f"{where}: {sql!r} must be one expression over the row's columns")
        if tree.find(exp.Dot) is not None:
            raise SchemaError(
                f"{where}: {sql!r} uses a qualified name; a constraint may not call a"
                " database function, write the condition out"
            )
        for literal in tree.find_all(exp.Literal):
            refuse_control_characters(str(literal.this), where=where)
        for column in tree.find_all(exp.Column):
            if column.table or column.name not in table.c:
                raise SchemaError(f"{where}: unknown column {column.sql()!r} in {sql!r}")
        return sql.strip()

    # -- Foreign keys -------------------------------------------------------
    def _add_link(self, table: sa.Table, field: Mapping[str, Any]) -> None:
        name, target = str(field["name"]), str(field.get("target") or "")
        where = f"{self.key}.{name}"
        kind = classify_link(self.manifest, target, source=where)
        action = field.get("on_delete")
        if action is not None and action not in _ON_DELETE:
            raise SchemaError(
                f"{where}: 'on_delete' must be one of {sorted(_ON_DELETE)}, got {action!r}"
            )
        if not kind.has_foreign_key:
            if action is not None:
                raise SchemaError(
                    f"{where}: 'on_delete' needs a foreign key, and a link to the optional"
                    f" module of {target!r} has none"
                )
            return
        ondelete = _ON_DELETE[action or "restrict"]
        if action == "set_null":
            if not table.c[name].nullable:
                raise SchemaError(f"{where}: 'on_delete: set_null' needs a nullable column")
            # tenant_id is part of the key and must keep its value.
            ondelete = f"SET NULL ({quote_identifier(name)})"
        self._add_foreign_key(table, name, target, ondelete)
        if not self._is_indexed(table, field):
            sa.Index(
                bounded_identifier(f"ix_{table.name}_{name}_fk"), table.c.tenant_id, table.c[name]
            )

    def _is_indexed(self, table: sa.Table, field: Mapping[str, Any]) -> bool:
        """Whether an index of the migrations serves the foreign key ``(tenant_id, <field>)``.

        The engine's field indexes do not count: they come and go with the
        list, filter and search flags, which must not need a migration.
        """
        name = str(field["name"])
        if self.definition.get("singleton", False):
            return True  # one row per tenant, found through its tenant index
        return any(
            list(index.expressions)[1:2] == [table.c[name]]
            and index.dialect_options["postgresql"]["where"] is None
            for index in table.indexes
        )

    def _add_foreign_key(self, table: sa.Table, column: str, target: str, ondelete: str) -> None:
        """A composite ``(tenant_id, <column>)`` key: never into another tenant."""
        referenced = self.catalog.get(target)
        if referenced is None:
            raise SchemaError(f"{self.key}.{column}: unknown target entity {target!r}")
        schema, name = _split_table(target, referenced)
        if schema != self.manifest.name and f"{schema}.{name}" not in self.metadata.tables:
            sa.Table(
                name,
                self.metadata,
                sa.Column("tenant_id", sa.Uuid, nullable=False),
                sa.Column("id", sa.Uuid, nullable=False),
                schema=schema,
            )
        table.append_constraint(
            sa.ForeignKeyConstraint(
                ["tenant_id", column],
                [f"{schema}.{name}.tenant_id", f"{schema}.{name}.id"],
                name=bounded_identifier(f"fk_{table.name}_{column}"),
                ondelete=ondelete,
                # Added after every table exists: links may form cycles.
                use_alter=True,
            )
        )
