"""Kernel metadata sync (``ARCHITECTURE.md`` §9.11).

The kernel's own entities (Company, Comment, UserViewSettings, ...) live
in ``erp_core.kernel.metadata`` (package data), not in ``modules/``. This
module loads and syncs them into ``meta.*`` exactly like module metadata,
except it never touches ``meta.installed_module``: the kernel has no
manifest and is never counted among installed modules.

Idempotent: a repeat run with no YAML change applies nothing and reports
the current version.
"""

from __future__ import annotations

import os
from importlib import metadata as importlib_metadata
from pathlib import Path

import asyncpg

from erp_core.data.checked import CheckedConnection
from erp_core.data.publish import publishing_transaction
from erp_core.kernel import KERNEL_NAME
from erp_core.metadata.sync import (
    MetadataError,
    MetadataValidationError,
    ModuleMetadata,
    SyncResult,
    _entity_schema,
    _load_permission_rows,
    _normalize_entity,
    _normalize_field,
    _normalize_view,
    _normalize_workflow,
    _read_yaml,
    _sync_in_transaction,
    _validate_entity,
)

__all__ = [
    "KERNEL_VERSION",
    "kernel_metadata_dir",
    "load_kernel_metadata",
    "sync_kernel_metadata",
]

#: Version recorded for kernel metadata (the platform version when known).
KERNEL_VERSION = "0.1.0"


def kernel_metadata_dir() -> Path:
    """Directory holding the kernel's YAML (package data, source fallback)."""
    here = Path(__file__).resolve().parent / "metadata"
    if here.is_dir():
        return here
    return here


def _kernel_version() -> str:
    try:
        return importlib_metadata.version("erp-core")
    except Exception:
        return KERNEL_VERSION


def _repo_root_for_schemas(explicit: Path | None = None) -> Path:
    if explicit is not None:
        return explicit
    root = Path(__file__).resolve().parents[5]
    if (root / "schemas" / "entity.schema.json").is_file():
        return root
    return root


def load_kernel_metadata(
    metadata_dir: Path | None = None, *, repo_root: Path | None = None
) -> ModuleMetadata:
    """Load and validate the kernel's entities, views and grants (no DB)."""
    kernel_dir = metadata_dir if metadata_dir is not None else kernel_metadata_dir()
    if not kernel_dir.is_dir():
        raise MetadataError(f"no such kernel metadata dir: {kernel_dir}")
    root = _repo_root_for_schemas(repo_root)
    schema = _entity_schema(root)
    entities_dir = kernel_dir / "entities"
    entities: list = []  # type: ignore[type-arg]
    fields: list = []  # type: ignore[type-arg]
    if entities_dir.is_dir():
        for path in sorted(entities_dir.glob("*.yaml")):
            data = _read_yaml(path)
            _validate_entity(data, schema, str(path))
            entity = _normalize_entity(KERNEL_NAME, data)
            entities.append(entity)
            raw_fields = data.get("fields", [])
            assert isinstance(raw_fields, list)
            for item in raw_fields:
                assert isinstance(item, dict)
                fields.append(_normalize_field(entity.key, KERNEL_NAME, item))
    views: list = []  # type: ignore[type-arg]
    views_dir = kernel_dir / "views"
    if views_dir.is_dir():
        for path in sorted(views_dir.glob("*.yaml")):
            views.append(_normalize_view(KERNEL_NAME, _read_yaml(path), str(path)))
    entity_keys = {entity.key for entity in entities}
    for view in views:
        if view.entity_key not in entity_keys:
            raise MetadataValidationError(f"view {view.key!r}: unknown entity {view.entity_key!r}")
    workflows: list = []  # type: ignore[type-arg]
    workflows_dir = kernel_dir / "workflows"
    if workflows_dir.is_dir():
        for path in sorted(workflows_dir.glob("*.yaml")):
            workflows.append(
                _normalize_workflow(
                    KERNEL_NAME,
                    _read_yaml(path),
                    str(path),
                    {entity.key: entity.is_submittable for entity in entities},
                    root,
                )
            )
    # The kernel keeps ``permissions.yaml`` directly under its metadata
    # dir; point the module loader at the kernel dir's parent so its
    # ``metadata/`` lookup resolves here.
    permission_rows, record_rule_rows = _load_permission_rows(
        KERNEL_NAME,
        kernel_dir.parent,
        entity_keys,
        (
            ("permissions.yaml", "permissions.schema.json", "permissions"),
            ("record_rules.yaml", "record_rules.schema.json", "record_rules"),
        ),
        repo_root=root,
    )
    return ModuleMetadata(
        module=KERNEL_NAME,
        version=_kernel_version(),
        entities=tuple(entities),
        fields=tuple(fields),
        views=tuple(views),
        workflows=tuple(workflows),
        permissions=tuple(permission_rows),
        record_rules=tuple(record_rule_rows),
    )


async def sync_kernel_metadata(
    *,
    database_url: str | None = None,
    conn: asyncpg.Connection | None = None,
    metadata_dir: Path | None = None,
    repo_root: Path | None = None,
) -> SyncResult:
    """Upsert the kernel's YAML into ``meta.*`` in one transaction.

    Takes either an open ``conn`` (used as-is) or a ``database_url`` /
    ``DATABASE_URL`` to connect with. Never writes
    ``meta.installed_module``. Returns what was synced; ``changed`` is
    False on a repeat run.
    """
    metadata = load_kernel_metadata(metadata_dir, repo_root=repo_root)
    if conn is not None:
        async with publishing_transaction(conn):
            return await _sync_in_transaction(conn, metadata, update_installed=False)
    url = database_url or os.environ.get("DATABASE_URL", "")
    if not url:
        raise MetadataError("set DATABASE_URL or pass database_url / conn")
    owned = await asyncpg.connect(url, connection_class=CheckedConnection)
    try:
        async with publishing_transaction(owned):
            return await _sync_in_transaction(owned, metadata, update_installed=False)
    finally:
        await owned.close()
