"""Entity metadata to SQLAlchemy Core tables (issue #365, ADR 0013).

The entity YAML is the single source of a module's schema: this module turns
it into a :class:`sqlalchemy.MetaData` holding the module's tables, from
which ``erp db revision`` generates the migrations. It is pure (no database)
and deterministic: the same metadata gives the same tables, in the same
order, with the same names.

Entities, ledger balance caches and tables without an entity all arrive as a
:class:`~erp_core.schema.specs.TableSpec`. Documents get the standard shape
(:mod:`erp_core.kernel.schema.standard`). Fields (:mod:`erp_core.schema.fields`) add
their column, NOT NULL and default, a CHECK for ``options.choices``, one that
refuses NaN and Infinity in every ``numeric``, a unique index for ``unique``
and a composite foreign key for a link (:mod:`erp_core.schema.links`). What
fields cannot say, ``internal_columns``, ``checks`` and ``indexes`` do.

Some indexes are *not* here, because they are managed while the system
runs, not by migrations: the ``(tenant_id, <field>, id)`` indexes of list and
filter fields, those for the lists of one status or owner, and the per-tenant
custom-field indexes (:mod:`erp_core.metadata.indexes`).
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import sqlalchemy as sa

from erp_core.kernel.schema.names import MAX_IDENTIFIER_BYTES, bounded_identifier
from erp_core.kernel.schema.standard import (
    add_plain_key,
    add_standard_indexes,
    plain_columns,
    standard_columns,
)
from erp_core.kernel.sync import load_kernel_metadata
from erp_core.metadata.indexes import field_index_name, list_index_name
from erp_core.metadata.sync import load_module_metadata
from erp_core.modules.manifest import ModuleManifest
from erp_core.schema.constraints import (
    IDENTIFIER,
    checked_expression,
    explicit_name,
    index_part,
)
from erp_core.schema.errors import SchemaError
from erp_core.schema.fields import column_default, column_type, field_choices
from erp_core.schema.links import check_not_child, classify_link
from erp_core.schema.specs import ColumnSpec, TableShape, TableSpec, is_entity, module_table_specs
from erp_core.schema.sql import (
    quote_identifier,
    quote_literal,
    raw_sql,
)
from erp_core.schema.tables import load_module_tables

__all__ = [
    "SchemaCatalog",
    "compile_added_column",
    "compile_module_schema",
    "compile_table",
    "compile_tables",
    "load_schema_catalog",
]

#: Entity key (``crm.Customer``) to its YAML definition, for every module of
#: the build and the kernel, and ``schema.table`` to the declaration of every
#: module table without an entity.
type SchemaCatalog = Mapping[str, Mapping[str, Any]]

_ON_DELETE: Final = {"restrict": "RESTRICT", "cascade": "CASCADE", "set_null": "SET NULL"}


def load_schema_catalog(repo_root: Path, modules: Sequence[str]) -> dict[str, dict[str, Any]]:
    """The validated entities and declared tables of ``modules``, and the kernel's entities."""
    loaded = [load_module_metadata(name, repo_root=repo_root) for name in modules]
    loaded.append(load_kernel_metadata(repo_root=repo_root))
    catalog = {
        entity.key: json.loads(entity.definition)
        for metadata in loaded
        for entity in metadata.entities
    }
    for name in modules:
        module_dir = repo_root / "modules" / name
        catalog.update(load_module_tables(name, module_dir, schemas_dir=repo_root / "schemas"))
    return catalog


def compile_module_schema(manifest: ModuleManifest, catalog: SchemaCatalog) -> sa.MetaData:
    """Every table of one module, as ``MetaData(schema=<module>)``.

    Tables of other modules that a foreign key references appear as stubs
    (their key columns only) under their own schema. Raises
    :class:`SchemaError` for metadata that has no valid schema.
    """
    metadata = sa.MetaData(schema=manifest.name)
    compile_tables(manifest, catalog, metadata)
    return metadata


def compile_tables(manifest: ModuleManifest, catalog: SchemaCatalog, metadata: sa.MetaData) -> None:
    """Add every table of one module to ``metadata``."""
    own = {
        key: definition
        for key, definition in sorted(catalog.items())
        if key.partition(".")[0] == manifest.name
    }
    specs = sorted(module_table_specs(own), key=lambda spec: spec.key)
    owners: dict[str, str] = {}
    for spec in specs:
        other = owners.setdefault(spec.table, spec.key)
        if other != spec.key:
            raise SchemaError(f"table {spec.table!r} is declared by both {other} and {spec.key}")
    for spec in specs:
        _TableCompiler(manifest, catalog, metadata, spec).build()
    _refuse_duplicate_indexes(metadata, manifest.name)


def compile_table(manifest: ModuleManifest, catalog: SchemaCatalog, spec: TableSpec) -> sa.Table:
    """One table alone; whatever its foreign keys reference is a stub in its metadata."""
    metadata = sa.MetaData(schema=manifest.name)
    _TableCompiler(manifest, catalog, metadata, spec, builds_module=False).build()
    return metadata.tables[spec.table]


def compile_added_column(
    manifest: ModuleManifest,
    catalog: SchemaCatalog,
    target: str,
    field: Mapping[str, Any],
    *,
    where: str,
) -> sa.Table:
    """The column a patch of ``manifest``'s module adds to the entity ``target``.

    The result is the target's table reduced to its standard columns plus the
    new one, with the constraints and indexes of the new one only
    (:func:`~erp_core.schema.sql.added_column_ddl` renders them).
    """
    schema, name = _split_table(target, str(catalog[target]["table"]))
    is_child = bool(catalog[target].get("is_child", False))
    standard = [
        item for item in standard_columns(name, is_child=is_child) if isinstance(item, sa.Column)
    ]
    metadata = sa.MetaData()
    table = sa.Table(name, metadata, *standard, schema=schema)
    column = ColumnSpec(field, is_field=True)
    spec = TableSpec(key=where, table=f"{schema}.{name}", shape=TableShape.DOCUMENT, columns=())
    compiler = _TableCompiler(manifest, catalog, metadata, spec, builds_module=False)
    compiler.add_column(table, column)
    if not table.c[column.name].nullable and table.c[column.name].server_default is None:
        raise SchemaError(
            f"{where}.{column.name}: a column added to another module's table must be nullable or"
            " have a default, because that module inserts rows without it. Give the field a"
            " default, or 'column: {nullable: true}' (the form still requires it)"
        )
    if field["type"] == "link":
        compiler.add_link(table, column)
    return table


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


def _split_table(key: str, qualified: str) -> tuple[str, str]:
    """``(schema, table)`` of an entity; the schema must be its module's."""
    schema, _, table = qualified.partition(".")
    if len(table) > MAX_IDENTIFIER_BYTES:
        raise SchemaError(
            f"{key}: table name {table!r} is longer than {MAX_IDENTIFIER_BYTES} characters"
        )
    if schema != key.partition(".")[0] or not IDENTIFIER.match(table):
        raise SchemaError(
            f"{key}: 'table' must be '{key.partition('.')[0]}.<snake_case name>', got {qualified!r}"
        )
    return schema, table


@dataclass(slots=True)
class _TableCompiler:
    """Builds one table in ``metadata``."""

    manifest: ModuleManifest
    catalog: SchemaCatalog
    metadata: sa.MetaData
    spec: TableSpec
    #: Whether ``metadata`` gets every table of the module, so none needs a stub.
    builds_module: bool = True

    def build(self) -> None:
        """Compile the table: columns first, then what refers to them."""
        spec = self.spec
        _, name = _split_table(spec.key, spec.table)
        plain, child = spec.shape is TableShape.PLAIN, spec.shape is TableShape.CHILD
        table = sa.Table(
            name,
            self.metadata,
            *(
                plain_columns(own_key=bool(spec.primary_key))
                if plain
                else standard_columns(name, is_child=child)
            ),
            schema=self.manifest.name,
        )
        if not plain:
            add_standard_indexes(table, is_child=child, singleton=spec.singleton)
        for column in spec.columns:
            self.add_column(table, column)
        if plain:
            self._check_primary_key(table)
            add_plain_key(table, spec.primary_key)
        for check in spec.checks:
            self._add_check(table, check)
        for index in spec.indexes:
            self._add_index(table, index)
        for column in spec.columns:
            if column.definition["type"] == "link":
                self.add_link(table, column)
        if child and len(spec.parents) == 1:
            # A child of several parent entities has no single table to reference.
            self._add_foreign_key(table, "parent_id", spec.parents[0], "CASCADE")

    def _check_primary_key(self, table: sa.Table) -> None:
        for name in self.spec.primary_key:
            if name not in table.c or name == "tenant_id":
                raise SchemaError(
                    f"{self.spec.key}.primary_key: {name!r} is not one of its declared columns"
                )
            if table.c[name].nullable:
                raise SchemaError(f"{self.spec.key}.primary_key: {name!r} must be 'required'")

    # -- Columns ----------------------------------------------------------
    def add_column(self, table: sa.Table, column: ColumnSpec) -> None:
        """Add the column with its own checks and unique index."""
        name, field = column.name, column.definition
        where = f"{self.spec.key}.{name}"
        kind = column_type(field, where=where, declared=not column.is_field)
        if not IDENTIFIER.match(name) or len(name) > MAX_IDENTIFIER_BYTES:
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
                kind,
                nullable=nullable,
                server_default=None if default is None else raw_sql(default),
            )
        )
        self._add_choices_check(table, field, where)
        if isinstance(kind, sa.Numeric):
            self._add_finite_check(table, name)
        if field.get("unique", field.get("unique_field", False)):
            # Soft-deleted rows keep their values, so they leave the index.
            sa.Index(
                bounded_identifier(f"uq_{table.name}_tenant_id_{name}"),
                table.c.tenant_id,
                table.c[name],
                unique=True,
                postgresql_where=raw_sql("deleted_at IS NULL"),
            )

    def _add_finite_check(self, table: sa.Table, name: str) -> None:
        """No amount, quantity or rate is NaN or infinite.

        ``numeric`` holds all three, and they pass checks such as ``rate > 0``
        and make every sum they enter useless. NaN sorts above Infinity, so the
        upper bound refuses both.
        """
        column = quote_identifier(name)
        table.append_constraint(
            sa.CheckConstraint(
                raw_sql(f"{column} > '-Infinity' AND {column} < 'Infinity'"),
                name=bounded_identifier(f"ck_{table.name}_{name}_finite"),
            )
        )

    def _add_choices_check(self, table: sa.Table, field: Mapping[str, Any], where: str) -> None:
        choices = field_choices(field, where=where)
        if not choices:
            return
        name = str(field["name"])
        column = quote_identifier(name)
        options = ", ".join(quote_literal(choice, where=where) for choice in choices)
        condition = (
            f"{column} <@ ARRAY[{options}]::TEXT[]"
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
        where = f"{self.spec.key}.checks"
        name = explicit_name(check, ("ck_",), table.name, where)
        if name in {constraint.name for constraint in table.constraints}:
            raise SchemaError(f"{where}: {name!r} is defined twice")
        expression = checked_expression(table, check.get("expression"), f"{where}.{name}")
        table.append_constraint(sa.CheckConstraint(raw_sql(expression), name=name))

    def _add_index(self, table: sa.Table, index: Mapping[str, Any]) -> None:
        where = f"{self.spec.key}.indexes"
        unique = bool(index.get("unique", False))
        name = explicit_name(index, ("uq_", "ux_") if unique else ("ix_",), table.name, where)
        where = f"{where}.{name}"
        if name in {existing.name for existing in table.indexes}:
            raise SchemaError(f"{where}: the index already exists")
        if name in {
            engines_name(table.name, column.name)
            for column in table.columns
            for engines_name in (field_index_name, list_index_name)
        }:
            raise SchemaError(f"{where}: the name is reserved for the engine's field indexes")
        parts = index.get("columns")
        if not isinstance(parts, list) or not parts:
            raise SchemaError(f"{where}: 'columns' must list at least one column")
        predicate = index.get("where")
        options: dict[str, Any] = {}
        if predicate is not None:
            options["postgresql_where"] = raw_sql(checked_expression(table, predicate, where))
        sa.Index(
            name,
            table.c.tenant_id,
            *(index_part(table, part, where) for part in parts),
            unique=unique,
            **options,
        )

    # -- Foreign keys -------------------------------------------------------
    def add_link(self, table: sa.Table, column: ColumnSpec) -> None:
        """Add the foreign key of a link column, if its target has one, and the key's index."""
        name, target = column.name, str(column.definition.get("target") or "")
        where = f"{self.spec.key}.{name}"
        kind = classify_link(self.manifest, target, source=where)
        self._check_target(column, target, where)
        action = column.definition.get("on_delete")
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
        if not self._is_indexed(table, name):
            # Ending in id, it also serves filtering by the link and paging
            # through the matches: the index the engine would add for the
            # list and filter flags (erp_core.metadata.indexes).
            keys = [table.c.tenant_id, table.c[name]]
            if "id" in table.c:
                keys.append(table.c.id)
            sa.Index(bounded_identifier(f"ix_{table.name}_{name}_fk"), *keys)

    def _check_target(self, column: ColumnSpec, target: str, where: str) -> None:
        """No link names a child row, and a table without an entity is its module's business."""
        definition = self.catalog.get(target)
        check_not_child(where, target, definition)
        if definition is None or is_entity(definition):
            return
        if column.is_field:
            raise SchemaError(f"{where}: a link field needs an entity, {target!r} is a table")
        if target.partition(".")[0] != self.manifest.name:
            raise SchemaError(f"{where}: {target!r} is another module's internal table")

    def _is_indexed(self, table: sa.Table, name: str) -> bool:
        """Whether a declared index or the key serves the foreign key ``(tenant_id, <link>)``.

        The engine's field indexes do not count: they come and go with the
        list, filter and search flags, which must not need a migration.
        """
        if self.spec.singleton:
            return True  # one row per tenant, found through its tenant index
        if self.spec.primary_key[:1] == (name,):
            return True
        return any(
            list(index.expressions)[1:2] == [table.c[name]]
            and index.dialect_options["postgresql"]["where"] is None
            for index in table.indexes
        )

    def _add_foreign_key(self, table: sa.Table, column: str, target: str, ondelete: str) -> None:
        """A composite ``(tenant_id, <column>)`` key: never into another tenant."""
        referenced = self.catalog.get(target)
        if referenced is None:
            raise SchemaError(f"{self.spec.key}.{column}: unknown target entity {target!r}")
        if referenced.get("primary_key"):
            raise SchemaError(
                f"{self.spec.key}.{column}: {target!r} has its own 'primary_key' and no id to link"
            )
        schema, name = _split_table(target, str(referenced["table"]))
        is_built = self.builds_module and schema == self.manifest.name
        if not is_built and f"{schema}.{name}" not in self.metadata.tables:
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
