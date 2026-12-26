"""The kernel's whole schema, for its migrations and the drift check (ADR 0013).

The kernel owns five Postgres schemas. Most of its tables are SQLAlchemy
definitions (:mod:`erp_core.kernel.schema`); its entities are YAML and go
through the same compiler as a module's.
"""

from __future__ import annotations

from typing import Final

import sqlalchemy as sa

from erp_core.kernel import KERNEL_NAME
from erp_core.kernel.schema import KERNEL_METADATA, KERNEL_SCHEMAS, UUID_V7_SQL
from erp_core.modules.manifest import ModuleManifest
from erp_core.schema.compiler import SchemaCatalog, compile_tables

__all__ = ["KERNEL_MANIFEST", "compile_kernel_schema"]

#: The kernel as the compiler sees a module: it depends on nothing.
KERNEL_MANIFEST: Final = ModuleManifest(name=KERNEL_NAME, version="0")


def compile_kernel_schema(catalog: SchemaCatalog) -> sa.MetaData:
    """Every table of the kernel, entities included."""
    metadata = sa.MetaData(info={"schemas": KERNEL_SCHEMAS, "functions": (UUID_V7_SQL,)})
    for table in KERNEL_METADATA.tables.values():
        table.to_metadata(metadata)
    compile_tables(KERNEL_MANIFEST, catalog, metadata)
    return metadata
