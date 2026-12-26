"""Tables without an entity: ``metadata/tables/*.yaml`` (ADR 0013).

Job records, logs and secrets that only the module's own code reads. No
form, filter or permission knows them, so they are declared apart from the
entities. The files are read by the build and the ``erp db`` commands only: a
running system knows these tables through the module's code.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft7Validator
from referencing import Registry, Resource

from erp_core.schema.errors import SchemaError

__all__ = ["load_module_tables"]


def load_module_tables(
    module: str, module_dir: Path, *, schemas_dir: Path
) -> dict[str, dict[str, Any]]:
    """The validated table declarations of a module, by ``schema.table``."""
    files = sorted((module_dir / "metadata" / "tables").glob("*.yaml"))
    if not files:
        return {}
    validator = _validator(schemas_dir)
    tables: dict[str, dict[str, Any]] = {}
    for path in files:
        where = f"{module}/{path.relative_to(module_dir)}"
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            raise SchemaError(f"{where}: invalid YAML ({exc})") from exc
        problem = next(iter(sorted(validator.iter_errors(data), key=lambda e: list(e.path))), None)
        if problem is not None:
            location = "/".join(map(str, problem.path)) or "<root>"
            raise SchemaError(f"{where}: {location}: {problem.message}")
        name = str(data["table"])
        if name.partition(".")[0] != module:
            raise SchemaError(f"{where}: 'table' must be '{module}.<name>', got {name!r}")
        if name in tables:
            raise SchemaError(f"{where}: table {name!r} is declared twice")
        tables[name] = data
    return tables


def _validator(schemas: Path) -> Draft7Validator:
    """The table schema; its column, check and index parts live in the entity schema."""
    table, entity = (
        json.loads((schemas / name).read_text(encoding="utf-8"))
        for name in ("table.schema.json", "entity.schema.json")
    )
    registry = Registry().with_resource("entity.schema.json", Resource.from_contents(entity))
    return Draft7Validator(table, registry=registry)
