"""Tests for the pure metadata readers (no DB, no network)."""

from pathlib import Path

import pytest
from erp_mcp import metadata as md

REPO_ROOT = md.discover_repo_root(Path(__file__))


def test_discover_repo_root_from_nested_file() -> None:
    assert (REPO_ROOT / "pnpm-workspace.yaml").is_file()
    assert (REPO_ROOT / "modules").is_dir()


def test_discover_repo_root_missing() -> None:
    with pytest.raises(FileNotFoundError):
        md.discover_repo_root(Path("/definitely/not/a/repo"))


def test_list_modules_contains_core() -> None:
    assert "core" in md.list_modules(REPO_ROOT)


def test_get_module_manifest_core() -> None:
    manifest = md.get_module_manifest(REPO_ROOT, "core")
    assert manifest["name"] == "core"
    assert manifest["python_package"] == "erp_core"


def test_list_entities_core_contains_company() -> None:
    assert "company" in md.list_entities(REPO_ROOT, "core")


def test_get_entity_metadata_company() -> None:
    entity = md.get_entity_metadata(REPO_ROOT, "core", "company")
    assert entity["entity"] == "Company"
    assert entity["table"] == "core.company"
    field_names = [str(f["name"]) for f in entity["fields"]]
    assert "company_name" in field_names
