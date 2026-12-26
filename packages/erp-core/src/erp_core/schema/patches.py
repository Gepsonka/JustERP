"""Columns a module adds to another module's tables: ``metadata/patches/*.yaml`` (§10.1).

The patching module's migration adds them, and ``erp db check`` compares them
with what is compiled here, so a patch column follows the same rules as the
owner's own: type, NOT NULL, default, checks, finite numbers and foreign keys.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from erp_core.kernel.schema.field_types import is_stored
from erp_core.modules.manifest import ModuleManifest
from erp_core.schema.compiler import SchemaCatalog, compile_added_column
from erp_core.schema.errors import SchemaError
from erp_core.schema.links import LinkKind, classify_link
from erp_core.schema.specs import module_table_specs
from erp_core.schema.sql import added_column_ddl

__all__ = ["PatchColumn", "load_patch_columns"]


@dataclass(frozen=True, slots=True)
class PatchColumn:
    """One column a module's patch adds to a table of another module."""

    schema: str
    table: str
    name: str
    #: The statements that add it, with its checks, index and foreign key.
    ddl: tuple[str, ...]

    @property
    def key(self) -> str:
        """``schema.table.column``."""
        return f"{self.schema}.{self.table}.{self.name}"


def load_patch_columns(
    manifest: ModuleManifest, module_dir: Path, catalog: SchemaCatalog
) -> list[PatchColumn]:
    """The columns the module's patches add, compiled; :class:`SchemaError` names a bad file."""
    columns: dict[str, PatchColumn] = {}
    for path in sorted((module_dir / "metadata" / "patches").glob("*.yaml")):
        file = f"modules/{manifest.name}/{path.relative_to(module_dir)}"
        for column in _file_columns(manifest, path, file, catalog):
            if column.key in columns:
                raise SchemaError(f"{file}: {column.key} is added twice")
            columns[column.key] = column
    return [columns[key] for key in sorted(columns)]


def _file_columns(
    manifest: ModuleManifest, path: Path, file: str, catalog: SchemaCatalog
) -> Iterator[PatchColumn]:
    patch = _read_patch(path, file)
    for field in patch.get("add_fields") or []:
        if not isinstance(field, dict) or not isinstance(field.get("name"), str):
            raise SchemaError(f"{file}: every entry of 'add_fields' needs a 'name'")
        if not isinstance(field.get("type"), str):
            raise SchemaError(f"{file}: {field['name']}: the field needs a 'type'")
        if not is_stored(field):
            continue
        target = str(patch.get("target"))
        definition = catalog.get(target)
        if definition is None or "entity" not in definition:
            raise SchemaError(f"{file}: unknown target entity {target!r}")
        _check_target(manifest, target, file)
        name = field["name"]
        if name in _own_columns(target, catalog):
            raise SchemaError(f"{file}: {target} already has a field or column {name!r}")
        table = compile_added_column(manifest, catalog, target, field, where=f"{file}: {target}")
        yield PatchColumn(str(table.schema), table.name, name, tuple(added_column_ddl(table, name)))


def _check_target(manifest: ModuleManifest, target: str, file: str) -> None:
    """The patched table must exist wherever the patching module's migration runs."""
    kind = classify_link(manifest, target, source=file)
    if kind is LinkKind.OWN:
        raise SchemaError(f"{file}: {target!r} is the module's own entity; add the field there")
    if kind is LinkKind.USES:
        owner = target.partition(".")[0]
        raise SchemaError(
            f"{file}: adds a column to {target!r}, but {manifest.name!r} only uses {owner!r},"
            f" so the table may not exist. Add {owner!r} to 'depends'"
        )


def _own_columns(target: str, catalog: SchemaCatalog) -> set[str]:
    owner = target.partition(".")[0]
    own = {key: value for key, value in catalog.items() if key.partition(".")[0] == owner}
    table = catalog[target]["table"]
    return {
        column.name
        for spec in module_table_specs(own)
        if spec.table == table
        for column in spec.columns
    }


def _read_patch(path: Path, file: str) -> Mapping[str, Any]:
    try:
        patch = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise SchemaError(f"{file}: invalid YAML ({exc})") from exc
    if not isinstance(patch, dict) or not isinstance(patch.get("add_fields") or [], list):
        raise SchemaError(f"{file}: a patch is a mapping, and its 'add_fields' a list")
    return patch
