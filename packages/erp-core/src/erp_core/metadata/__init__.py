"""YAML metadata catalog (ARCHITECTURE.md §7, §9.5)."""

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
    "load_module_metadata",
    "sync_module_metadata",
]
