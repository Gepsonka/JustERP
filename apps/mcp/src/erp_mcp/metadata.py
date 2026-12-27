"""Pure metadata readers (no I/O beyond the files of the repo)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from erp_core.definitions.entity import EntityDefinition
from erp_core.definitions.loader import (
    file_name,
    kernel_folders,
    load_definitions,
    module_folders,
)


def discover_repo_root(start: Path) -> Path:
    """Walk up until a directory containing modules/ and pnpm-workspace.yaml."""
    current = start.resolve()
    for candidate in (current, *current.parents):
        if (candidate / "modules").is_dir() and (candidate / "pnpm-workspace.yaml").is_file():
            return candidate
    raise FileNotFoundError(f"repo root not found from {start}")


def _read_yaml(path: Path) -> dict[str, Any]:
    text = path.read_text()
    # Strip the yaml-language-server modeline; it is not YAML data.
    lines = [ln for ln in text.splitlines() if not ln.startswith("# yaml-language-server")]
    data = yaml.safe_load("\n".join(lines))
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a mapping")
    return data


def list_modules(repo_root: Path) -> list[str]:
    """Names of the modules found under ``repo_root``."""
    modules_dir = repo_root / "modules"
    return sorted(
        p.name for p in modules_dir.iterdir() if p.is_dir() and (p / "module.yaml").is_file()
    )


def get_module_manifest(repo_root: Path, module: str) -> dict[str, Any]:
    """The parsed ``module.yaml`` of one module."""
    from erp_core.kernel import KERNEL_NAME

    if module == KERNEL_NAME:
        raise ValueError(
            "module 'core': core is the kernel and is always present"
            " (§9.11, issue #218); it has no manifest."
        )
    return _read_yaml(repo_root / "modules" / module / "module.yaml")


def _definitions(repo_root: Path, module: str) -> dict[str, EntityDefinition]:
    """The entities of a module or the kernel, by the name of the file they would have."""
    from erp_core.kernel import KERNEL_NAME

    folders = (
        kernel_folders()
        if module == KERNEL_NAME
        else module_folders(module, repo_root / "modules" / module)
    )
    entities = [item.definition for item in load_definitions(folders).entities]
    return {file_name(item.key.partition(".")[2]): item for item in entities}


def list_entities(repo_root: Path, module: str) -> list[str]:
    """Entity names declared by one module's metadata, such as ``sales_invoice``."""
    return sorted(_definitions(repo_root, module))


def get_entity_metadata(repo_root: Path, module: str, entity: str) -> dict[str, Any]:
    """The definition of one entity, under its name in :func:`list_entities`."""
    entities = _definitions(repo_root, module)
    if entity not in entities:
        known = ", ".join(sorted(entities)) or "none"
        raise ValueError(f"module {module!r} has no entity {entity!r}; it has: {known}")
    return entities[entity].to_json()
