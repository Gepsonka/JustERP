"""Discovery: entry points, repo manifests, pairing, and the core module."""

from __future__ import annotations

from pathlib import Path

import pytest
from erp_core.modules.core import CoreModule, module
from erp_core.modules.discovery import (
    discover,
    discover_modules,
    load_repo_manifests,
    pair_modules,
)
from erp_core.modules.errors import ManifestError, ModuleDiscoveryError, ModuleLoadError
from erp_core.modules.manifest import ModuleManifest
from erp_core.modules.registration import Module, ModuleEntry


def repo_root() -> Path:
    for parent in Path(__file__).resolve().parents:
        if (parent / "schemas" / "module.schema.json").is_file():
            return parent
    raise AssertionError("schemas/module.schema.json not found above the test file")


def write_manifest(tmp_path: Path, name: str, version: str = "1.0.0") -> Path:
    module_dir = tmp_path / name
    module_dir.mkdir()
    path = module_dir / "module.yaml"
    path.write_text(f"name: {name}\nversion: {version}\n", encoding="utf-8")
    return path


def test_empty_entry_point_group_discovers_nothing() -> None:
    assert discover_modules("erp.modules.does.not.exist") == {}


def test_installed_entry_point_exposes_core() -> None:
    modules = discover_modules()

    assert set(modules) == {"core"}
    assert isinstance(modules["core"], Module)
    assert modules["core"].name == "core"


def test_pairing_joins_instances_with_manifests() -> None:
    instances = {"core": module}
    manifests = {"core": ModuleManifest(name="core", version="0.1.0")}

    entries = pair_modules(instances, manifests)

    assert set(entries) == {"core"}
    assert entries["core"].module is module
    assert entries["core"].manifest.version == "0.1.0"


def test_manifest_without_installed_code_is_ignored() -> None:
    entries = pair_modules({}, {"future": ModuleManifest(name="future", version="0.1.0")})

    assert entries == {}


def test_installed_code_without_manifest_fails() -> None:
    with pytest.raises(ModuleDiscoveryError, match="has no manifest"):
        pair_modules({"lonely": module}, {})


def test_load_repo_manifests_reads_every_module(tmp_path: Path) -> None:
    write_manifest(tmp_path, "core")
    write_manifest(tmp_path, "sales", version="1.2.0")

    manifests = load_repo_manifests(tmp_path)

    assert set(manifests) == {"core", "sales"}
    assert manifests["sales"].version == "1.2.0"


def test_manifest_name_must_match_its_directory(tmp_path: Path) -> None:
    module_dir = tmp_path / "sales"
    module_dir.mkdir()
    (module_dir / "module.yaml").write_text("name: other\nversion: 1.0.0\n", encoding="utf-8")

    with pytest.raises(ModuleDiscoveryError, match="must match"):
        load_repo_manifests(tmp_path)


def test_invalid_manifest_fails_discovery(tmp_path: Path) -> None:
    module_dir = tmp_path / "broken"
    module_dir.mkdir()
    (module_dir / "module.yaml").write_text("name: broken\n", encoding="utf-8")

    # Manifest errors propagate as-is: the message already carries the path.
    with pytest.raises(ManifestError, match=r"'version' is required"):
        load_repo_manifests(tmp_path)


def test_discover_end_to_end_finds_core() -> None:
    entries = discover(repo_root() / "modules")

    assert "core" in entries
    assert isinstance(entries["core"], ModuleEntry)
    assert entries["core"].manifest.name == "core"
    assert entries["core"].module.name == "core"


def test_core_module_registers_nothing() -> None:
    assert isinstance(module, CoreModule)
    assert module.name == "core"


class WrongName(Module):
    name = "wrong"


class FakeEntryPoint:
    """Minimal importlib.metadata.EntryPoint stand-in."""

    name = "other"
    value = "some:module"

    def load(self) -> WrongName:
        return WrongName()


def test_entry_point_name_mismatch_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "erp_core.modules.discovery.entry_points",
        lambda group: [FakeEntryPoint()],
    )

    with pytest.raises(ModuleLoadError, match="names must match"):
        discover_modules()
