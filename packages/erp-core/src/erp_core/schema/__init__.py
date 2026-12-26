"""Module database schemas, generated from entity metadata (issue #365, ADR 0013).

- :mod:`erp_core.schema.links`: which foreign key a link field gets, by the
  dependency between the two modules.
- :mod:`erp_core.schema.compiler`: entity YAML to SQLAlchemy Core tables, on top
  of ``specs`` (which tables: entities, ``ledgers`` and their balance caches,
  ``tables`` without an entity), ``fields`` (one field's column), ``standard``
  (what every table has), ``constraints`` and ``sql`` (rendering).
- :mod:`erp_core.schema.snapshot`: a Postgres schema as comparable data, for
  the drift check and the tests.

The ``erp`` CLI builds on them: ``erp db revision`` writes a module's next
migration and ``erp db check`` fails when metadata and migrations disagree.
Nothing here runs in the API or the worker.
"""

from __future__ import annotations

from erp_core.schema.compiler import EntityCatalog, compile_module_schema, load_entity_catalog
from erp_core.schema.errors import SchemaError
from erp_core.schema.links import LinkKind, check_module_links, classify_link
from erp_core.schema.snapshot import (
    SchemaSnapshot,
    diff_snapshots,
    read_all_schemas,
    read_schema,
)
from erp_core.schema.sql import DIALECT, quote_identifier, schema_ddl
from erp_core.schema.tables import load_module_tables

__all__ = [
    "DIALECT",
    "EntityCatalog",
    "LinkKind",
    "SchemaError",
    "SchemaSnapshot",
    "check_module_links",
    "classify_link",
    "compile_module_schema",
    "diff_snapshots",
    "load_entity_catalog",
    "load_module_tables",
    "quote_identifier",
    "read_all_schemas",
    "read_schema",
    "schema_ddl",
]
