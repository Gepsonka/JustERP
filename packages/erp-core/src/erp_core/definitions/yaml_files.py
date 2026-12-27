"""Entities, tables and entity patches that are still YAML (deleted with epic #567).

The rules are those of the model; this file only reads. Patches of views stay
in ``metadata/patches`` until views are Python too, so they are skipped here.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import yaml

from erp_core.definitions.errors import DefinitionError

__all__ = ["YamlFile", "yaml_files"]

type YamlFile = tuple[Path, dict[str, Any]]


def yaml_files(metadata: Path, folder: str) -> Iterator[YamlFile]:
    """The files of ``metadata/<folder>`` that describe entities, tables or their patches."""
    for path in sorted((metadata / folder).glob("*.yaml")):
        data = _read(path)
        if folder != "patches" or "operations" not in data:
            yield path, data


def _read(path: Path) -> dict[str, Any]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as error:
        raise DefinitionError(f"{path}: invalid YAML ({error})") from error
    if not isinstance(data, dict):
        raise DefinitionError(f"{path}: expected a mapping at the top level")
    return data
