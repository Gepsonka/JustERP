"""Tables without an entity (ADR 0013).

Job records, logs and secrets that only the module's own code reads. No
form, filter or permission knows them, so they are declared apart from the
entities (:class:`erp_core.definitions.Table`). The build and the ``erp db``
commands read them; a running system knows these tables through the module's
code.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from erp_core.definitions.errors import DefinitionError
from erp_core.definitions.loader import load_definitions, module_folders
from erp_core.schema.errors import SchemaError

__all__ = ["load_module_tables"]


def load_module_tables(module: str, module_dir: Path) -> dict[str, dict[str, Any]]:
    """The checked table declarations of a module, by ``schema.table``."""
    try:
        tables = load_definitions(module_folders(module, module_dir)).tables
    except DefinitionError as exc:
        raise SchemaError(str(exc)) from exc
    return {item.definition.key: item.definition.to_json() for item in tables}
