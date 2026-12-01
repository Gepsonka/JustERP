"""Pure metadata readers (no I/O beyond repo YAML files)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml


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


def _kernel_entities_dir() -> Path:
    from erp_core.kernel.sync import kernel_metadata_dir

    return kernel_metadata_dir() / "entities"


def list_entities(repo_root: Path, module: str) -> list[str]:
    """Entity names declared by one module's metadata."""
    from erp_core.kernel import KERNEL_NAME

    if module == KERNEL_NAME:
        entities_dir = _kernel_entities_dir()
        if not entities_dir.is_dir():
            return []
        return sorted(p.stem for p in entities_dir.glob("*.yaml"))
    entities_dir = repo_root / "modules" / module / "metadata" / "entities"
    if not entities_dir.is_dir():
        return []
    return sorted(p.stem for p in entities_dir.glob("*.yaml"))


def get_entity_metadata(repo_root: Path, module: str, entity: str) -> dict[str, Any]:
    """The parsed metadata document of one entity."""
    from erp_core.kernel import KERNEL_NAME

    if module == KERNEL_NAME:
        path = _kernel_entities_dir() / f"{entity}.yaml"
        # Strip the yaml-language-server modeline like module files.
        text = path.read_text()
        lines = [ln for ln in text.splitlines() if not ln.startswith("# yaml-language-server")]
        import yaml as _yaml

        data = _yaml.safe_load("\n".join(lines))
        if not isinstance(data, dict):
            raise ValueError(f"{path} must contain a mapping")
        return data
    return _read_yaml(repo_root / "modules" / module / "metadata" / "entities" / f"{entity}.yaml")
