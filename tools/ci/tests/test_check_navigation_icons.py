"""The guard over icon names (``tools/ci/check_navigation_icons.py``)."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from check_navigation_icons import MENU, REGISTRY, ROOT, main, menu, scan

MANIFEST = """name: shop
version: 1.0.0
icon: shopping-cart
navigation:
  - label: Things
    icon: Webhook
    entity: shop.Thing
"""


def _write(root: Path, name: str, text: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _checkout(root: Path, *icons: str) -> None:
    """A repository with one module and a registry holding ``icons``."""
    listed = "".join(f"  {name},\n" for name in icons)
    _write(root, REGISTRY, f"const defaultIcons = {{\n{listed}}} satisfies Record<string, X>;\n")
    _write(root, "modules/shop/module.yaml", MANIFEST)
    _write(root, MENU, menu(root))


def test_every_icon_the_repository_names_is_registered_and_the_menu_is_current() -> None:
    assert scan(ROOT) == []


def test_the_menu_holds_an_entry_of_every_module_that_declares_one() -> None:
    declared = {
        path.parent.name
        for path in ROOT.glob("modules/*/module.yaml")
        if "\nnavigation:" in path.read_text(encoding="utf-8")
    }
    paths = [row["path"] for row in json.loads(menu(ROOT))["navigation"]]
    for name in declared:
        assert any(name in path for path in paths), name


def test_an_icon_the_registry_lacks_is_reported_with_its_place(tmp_path: Path) -> None:
    _checkout(tmp_path, "Building2", "Percent", "ShoppingCart")
    assert scan(tmp_path) == [
        f'modules/shop/module.yaml (Things): icon "Webhook" is not registered in {REGISTRY}'
    ]


def test_an_icon_written_in_a_module_frontend_is_checked(tmp_path: Path) -> None:
    _checkout(tmp_path, "Building2", "Percent", "ShoppingCart", "Webhook")
    _write(tmp_path, "modules/shop/frontend/src/index.ts", 'nav = [{ icon: "Gift" }];\n')
    _write(tmp_path, "modules/shop/frontend/src/Page.tsx", '<Icon name="Ghost" />\n')
    _write(tmp_path, "modules/shop/frontend/src/Page.test.tsx", 'icon: "NoSuchIcon"\n')
    assert [line.split('"')[1] for line in scan(tmp_path)] == ["Ghost", "Gift"]


def test_a_menu_that_no_longer_matches_the_manifests_is_reported(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _checkout(tmp_path, "Building2", "Percent", "ShoppingCart", "Webhook")
    assert main(["--root", str(tmp_path)]) == 0
    shutil.rmtree(tmp_path / MENU.rsplit("/", 1)[0])
    _write(tmp_path, MENU, "{}\n")
    assert main(["--root", str(tmp_path)]) == 1
    assert "--write" in capsys.readouterr().err
    assert main(["--root", str(tmp_path), "--write"]) == 0
