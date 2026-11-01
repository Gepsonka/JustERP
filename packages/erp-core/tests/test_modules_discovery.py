"""Discovery: entry points, repo manifests and pairing (§9.3)."""

from __future__ import annotations

from pathlib import Path

import pytest
from erp_core.modules.discovery import (
    discover,
    discover_modules,
    load_repo_manifests,
    pair_modules,
)
from erp_core.modules.errors import ManifestError, ModuleDiscoveryError, ModuleLoadError
from erp_core.modules.manifest import ModuleManifest
from erp_core.modules.registration import Module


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


def test_pairing_joins_instances_with_manifests() -> None:
    instance = Module()
    instance.name = "sales"  # type: ignore[misc]
    manifests = {"sales": ModuleManifest(name="sales", version="0.1.0")}

    entries = pair_modules({"sales": instance}, manifests)

    assert set(entries) == {"sales"}
    assert entries["sales"].module is instance
    assert entries["sales"].manifest.version == "0.1.0"


def test_manifest_without_installed_code_is_ignored() -> None:
    entries = pair_modules({}, {"future": ModuleManifest(name="future", version="0.1.0")})

    assert entries == {}


def test_installed_code_without_manifest_fails() -> None:
    instance = Module()
    instance.name = "lonely"  # type: ignore[misc]
    with pytest.raises(ModuleDiscoveryError, match="has no manifest"):
        pair_modules({"lonely": instance}, {})


def test_load_repo_manifests_reads_every_module(tmp_path: Path) -> None:
    write_manifest(tmp_path, "sales")
    write_manifest(tmp_path, "crm", version="1.2.0")

    manifests = load_repo_manifests(tmp_path)

    assert set(manifests) == {"crm", "sales"}
    assert manifests["crm"].version == "1.2.0"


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


def test_discover_end_to_end_finds_first_party_modules() -> None:
    entries = discover(repo_root() / "modules")

    assert "crm" in entries
    assert "core" not in entries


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
