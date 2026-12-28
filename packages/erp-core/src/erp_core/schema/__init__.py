"""Database schemas, generated from metadata and definitions (issue #365, ADR 0013).

- :mod:`erp_core.schema.links`: which foreign key a link field gets, by the
  dependency between the two modules.
- :mod:`erp_core.schema.compiler`: entity YAML to SQLAlchemy Core tables, on top
  of ``specs`` (which tables: entities, ``ledgers`` and their balance caches,
  ``tables`` without an entity), ``fields`` (one field's column),
  :mod:`erp_core.kernel.schema.standard` (what every table has),
  ``constraints`` and ``sql`` (rendering).
- :mod:`erp_core.schema.kernel`: the kernel's tables, from
  :mod:`erp_core.kernel.schema` and the kernel's entities.
- :mod:`erp_core.schema.named`: a module ships the entities its manifest names.
- :mod:`erp_core.schema.patches`: the columns a module adds to another's table.
- :mod:`erp_core.schema.snapshot`: a Postgres schema as comparable data, for
  the drift check and the tests.

The ``erp`` CLI builds on them: ``erp db revision`` writes the next migration
and ``erp db check`` fails when metadata and migrations disagree. Nothing here
runs in the API or the worker.
"""

from __future__ import annotations

from erp_core.schema.compiler import SchemaCatalog, compile_module_schema, load_schema_catalog
from erp_core.schema.errors import SchemaError
from erp_core.schema.kernel import KERNEL_MANIFEST, compile_kernel_schema
from erp_core.schema.links import LinkKind, check_module_links, classify_link
from erp_core.schema.named import check_named_entities, named_entities
from erp_core.schema.patches import (
    PatchColumn,
    check_modules,
    load_patch_columns,
    load_patches,
    patched_columns,
)
from erp_core.schema.snapshot import (
    SchemaSnapshot,
    diff_snapshots,
    read_all_schemas,
    read_index_columns,
    read_schema,
)
from erp_core.schema.sql import DIALECT, owned_schemas, quote_identifier, schema_ddl
from erp_core.schema.tables import load_module_tables

__all__ = [
    "DIALECT",
    "KERNEL_MANIFEST",
    "LinkKind",
    "PatchColumn",
    "SchemaCatalog",
    "SchemaError",
    "SchemaSnapshot",
    "check_module_links",
    "check_modules",
    "check_named_entities",
    "classify_link",
    "compile_kernel_schema",
    "compile_module_schema",
    "diff_snapshots",
    "load_module_tables",
    "load_patch_columns",
    "load_patches",
    "load_schema_catalog",
    "named_entities",
    "owned_schemas",
    "patched_columns",
    "quote_identifier",
    "read_all_schemas",
    "read_index_columns",
    "read_schema",
    "schema_ddl",
]
