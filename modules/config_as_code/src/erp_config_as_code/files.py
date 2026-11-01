"""Export-directory layout for configuration as code (issue #106 §1).

One directory per tenant export: ``config.yaml`` (format version, tenant,
export time, the per-entity compiled-metadata hash and the kinds present)
plus one file per kind, so diffs stay reviewable file by file. Every file
is written deterministically (items sorted by identifier, mapping keys
sorted), every read goes through the bomb guards in
:mod:`erp_core.config_kinds.safety`, and only registry-known file names are
ever opened (path-traversal safe).
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final

from erp_core import errors
from erp_core.config_kinds import (
    ConfigFileError,
    dump_yaml,
    get_config_kind,
    iter_config_kinds,
    read_kind_dir,
)

from erp_config_as_code.engine import TenantConfig, parse_desired
from erp_config_as_code.model import FORMAT_VERSION

__all__ = ["CONFIG_FILE", "export_to_dir", "load_from_dir", "to_document"]

#: The manifest file inside every export directory.
CONFIG_FILE: Final = "config.yaml"


def to_document(config: TenantConfig) -> dict[str, Any]:
    """Merge a :class:`TenantConfig` into one plain mapping (API/JSON shape)."""
    kinds: dict[str, list[dict[str, Any]]] = {}
    for kind_name, _kind in iter_config_kinds():
        items = sorted(config.kinds.get(kind_name, ()), key=lambda item: item.identifier)
        kinds[kind_name] = [
            {
                "identifier": item.identifier,
                "fingerprint": item.fingerprint,
                "data": dict(item.data),
            }
            for item in items
        ]
    document: dict[str, Any] = {
        "format_version": config.format_version,
        "kinds": kinds,
        "metadata_hash": dict(config.metadata_hash),
    }
    if config.tenant_slug is not None:
        document["tenant"] = config.tenant_slug
    if config.exported_at is not None:
        document["exported_at"] = config.exported_at
    if config.combined_hash is not None:
        document["combined_hash"] = config.combined_hash
    present = [kind_name for kind_name, _kind in iter_config_kinds() if kinds[kind_name]]
    document["kinds_present"] = present
    return document


def export_to_dir(config: TenantConfig, directory: Path) -> list[str]:
    """Write an export directory; returns the written file names."""
    directory.mkdir(parents=True, exist_ok=True)
    document = to_document(config)
    manifest = {
        "format_version": FORMAT_VERSION,
        "tenant": document.get("tenant"),
        "exported_at": document.get("exported_at"),
        "metadata_hash": document.get("metadata_hash"),
        "combined_hash": document.get("combined_hash"),
        "kinds_present": document.get("kinds_present"),
    }
    written = [CONFIG_FILE]
    (directory / CONFIG_FILE).write_text(dump_yaml(manifest))
    for kind_name, _kind in iter_config_kinds():
        items = document["kinds"][kind_name]
        if not items:
            continue
        filename = get_config_kind(kind_name).file
        (directory / filename).write_text(dump_yaml(items))
        written.append(filename)
    return written


def load_from_dir(directory: Path) -> TenantConfig:
    """Read an export directory back into a :class:`TenantConfig`.

    Raises :class:`ConfigFileError` (file problems) or
    :class:`erp_core.errors.ValidationError` (shape problems): both are
    client errors, never 500s.
    """
    ordered = iter_config_kinds()
    allowed = frozenset([CONFIG_FILE, *(get_config_kind(name).file for name, _ in ordered)])
    try:
        documents = read_kind_dir(directory, allowed=allowed)
    except ConfigFileError:
        raise
    manifest = documents.get(CONFIG_FILE)
    if not isinstance(manifest, Mapping):
        raise errors.ValidationError(
            "config directory needs a config.yaml manifest mapping",
            field_errors=[{"field": "config.yaml", "message": "missing manifest"}],
        )
    file_for = {get_config_kind(name).file: name for name, _ in ordered}
    kinds: dict[str, Any] = {}
    for filename, document in documents.items():
        if filename == CONFIG_FILE:
            continue
        kinds[file_for[filename]] = document
    merged: dict[str, Any] = {
        "format_version": manifest.get("format_version"),
        "tenant": manifest.get("tenant"),
        "exported_at": manifest.get("exported_at"),
        "metadata_hash": manifest.get("metadata_hash") or {},
        "combined_hash": manifest.get("combined_hash"),
        "kinds": kinds,
    }
    return parse_desired(merged)


def round_trip_items(config: TenantConfig) -> TenantConfig:
    """Re-parse a config through its document shape (tests for determinism)."""
    return parse_desired(to_document(config))
