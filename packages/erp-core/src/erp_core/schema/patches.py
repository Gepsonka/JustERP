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
from erp_core.metadata.currency_fields import currency_field_problems
from erp_core.metadata.line_fields import line_field_problems
from erp_core.modules.manifest import ModuleManifest
from erp_core.schema.compiler import SchemaCatalog, compile_added_column
from erp_core.schema.errors import SchemaError
from erp_core.schema.links import LinkKind, check_module_links, relation_to
from erp_core.schema.specs import module_table_specs
from erp_core.schema.sql import added_column_ddl

__all__ = ["PatchColumn", "check_modules", "load_patch_columns", "load_patches", "patched_columns"]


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
    known = set(_field_problems(_entities(catalog)))
    for problem in _field_problems(_patched(module_dir, catalog)):
        if problem not in known:
            raise SchemaError(f"modules/{manifest.name}/metadata/patches: {problem}")
    return [columns[key] for key in sorted(columns)]


def _field_problems(definitions: Mapping[str, Mapping[str, Any]]) -> list[str]:
    return [*line_field_problems(definitions), *currency_field_problems(definitions)]


def _entities(catalog: SchemaCatalog) -> dict[str, Mapping[str, Any]]:
    return {key: value for key, value in catalog.items() if "entity" in value}


def _patched(module_dir: Path, catalog: SchemaCatalog) -> dict[str, Mapping[str, Any]]:
    """The entities of ``catalog`` with the fields that the module's patches add."""
    definitions = _entities(catalog)
    for path in sorted((module_dir / "metadata" / "patches").glob("*.yaml")):
        patch = _read_patch(path, str(path))
        target = str(patch.get("target"))
        if (definition := definitions.get(target)) is not None:
            fields = [*definition.get("fields", []), *(patch.get("add_fields") or [])]
            definitions[target] = {**definition, "fields": fields}
    return definitions


def check_modules(
    modules: Mapping[str, tuple[ModuleManifest, Path]],
    catalog: SchemaCatalog,
    *,
    taken: Mapping[str, str] | None = None,
) -> dict[str, list[PatchColumn]]:
    """Hold modules, by name with their directories, to the link and the patch rules.

    Returns the columns that each one's patches add. ``taken`` is as for
    :func:`load_patches`. Raises :class:`SchemaError` for the first mistake.
    """
    for manifest, _ in modules.values():
        check_module_links(manifest, catalog)
    return load_patches(modules, catalog, taken=taken)


def load_patches(
    modules: Mapping[str, tuple[ModuleManifest, Path]],
    catalog: SchemaCatalog,
    *,
    taken: Mapping[str, str] | None = None,
) -> dict[str, list[PatchColumn]]:
    """The patch columns of several modules that are to live in one database.

    Two modules cannot add the same column: the migration of the second would
    fail. ``taken`` names the module behind each patch column that is there
    already, by :attr:`PatchColumn.key`.
    """
    owners = dict(taken or {})
    columns: dict[str, list[PatchColumn]] = {}
    for name, (manifest, module_dir) in modules.items():
        columns[name] = load_patch_columns(manifest, module_dir, catalog)
        for column in columns[name]:
            other = owners.setdefault(column.key, name)
            if other != name:
                raise SchemaError(
                    f"modules {other!r} and {name!r} both add the column {column.key}."
                    " Rename the field in one of them"
                )
    return columns


def patched_columns(module_dir: Path, catalog: SchemaCatalog) -> set[str]:
    """The columns, by :attr:`PatchColumn.key`, that a module adds to entities of ``catalog``.

    Read without the rules: the module is installed, and what it needs may not
    be in the catalog.
    """
    found: set[str] = set()
    for path in sorted((module_dir / "metadata" / "patches").glob("*.yaml")):
        patch = _read_patch(path, str(path))
        target = catalog.get(str(patch.get("target")))
        if target is not None:
            fields = [field for field in patch.get("add_fields") or [] if is_stored(field)]
            found |= {f"{target['table']}.{field['name']}" for field in fields}
    return found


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
    owner = target.partition(".")[0]
    kind = relation_to(manifest, owner)
    if kind is LinkKind.OWN:
        raise SchemaError(f"{file}: {target!r} is the module's own entity; add the field there")
    if kind is None or kind is LinkKind.USES:
        relation = "does not depend on" if kind is None else "only uses"
        raise SchemaError(
            f"{file}: adds a column to {target!r}, but {manifest.name!r} {relation} {owner!r},"
            f" so the table may not exist. Add {owner!r} to 'depends' in"
            f" modules/{manifest.name}/module.yaml"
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
