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
    modules_dir = repo_root / "modules"
    return sorted(
        p.name for p in modules_dir.iterdir() if p.is_dir() and (p / "module.yaml").is_file()
    )


def get_module_manifest(repo_root: Path, module: str) -> dict[str, Any]:
    return _read_yaml(repo_root / "modules" / module / "module.yaml")


def list_entities(repo_root: Path, module: str) -> list[str]:
    entities_dir = repo_root / "modules" / module / "metadata" / "entities"
    if not entities_dir.is_dir():
        return []
    return sorted(p.stem for p in entities_dir.glob("*.yaml"))


def get_entity_metadata(repo_root: Path, module: str, entity: str) -> dict[str, Any]:
    return _read_yaml(repo_root / "modules" / module / "metadata" / "entities" / f"{entity}.yaml")
