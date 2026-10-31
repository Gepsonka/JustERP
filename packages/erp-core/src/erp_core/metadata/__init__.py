"""Metadata catalog layers (``ARCHITECTURE.md`` §7, §8, §10).

Submodules:

- :mod:`erp_core.metadata.sync`: the install-time YAML sync that upserts
  module entities, fields and views into ``meta.*`` (§7.3, §9.5).
- :mod:`erp_core.metadata.indexes`: index management for sorts, keyset
  paging and custom-field filters (issue #173, ADR 0006).
- :mod:`erp_core.metadata.patches`: the pure entity/view patch engine used
  for module patches (§10.1, §10.2) and tenant ``view_patch`` customizations
  (§8). It applies patches to plain ``dict`` structures loaded from YAML and
  never touches the database.
"""

from erp_core.metadata import compiler, patches
from erp_core.metadata.sync import (
    MetadataError,
    MetadataValidationError,
    ModuleMetadata,
    SyncResult,
    load_module_metadata,
    sync_module_metadata,
)

__all__ = [
    "MetadataError",
    "MetadataValidationError",
    "ModuleMetadata",
    "SyncResult",
    "compiler",
    "load_module_metadata",
    "patches",
    "sync_module_metadata",
]
