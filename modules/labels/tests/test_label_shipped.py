"""Templates shipped as files: what the loader accepts, and the schema for editors."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from erp_core import errors
from erp_labels.shipped import discover, json_schema, shipped_templates

GOOD = """
name: thing
title: { en: Thing, hu: Dolog }
entity: demo.Thing
elements:
  - { id: name, type: field, value: doc.name, width: 20, height: 5 }
"""


def ship(root: Path, text: str, name: str = "thing") -> Path:
    folder = root / "modules" / "demo" / "metadata" / "labels"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.yaml").write_text(text, encoding="utf-8")
    return root


def test_file_becomes_a_template(tmp_path: Path) -> None:
    found = discover(ship(tmp_path, GOOD))
    assert list(found) == ["demo.thing"]
    assert found["demo.thing"].entity == "demo.Thing"
    assert [e.id for e in found["demo.thing"].definition.elements] == ["name"]


@pytest.mark.parametrize(
    ("text", "name", "message"),
    [
        (GOOD, "other", "must be 'other'"),
        (GOOD.replace("doc.name", "doc.name +"), "thing", "invalid expression"),
        (GOOD + "sizes: { 50x30: { gone: { x: 1 } } }\n", "thing", "no element 'gone'"),
        (GOOD + "printer: zebra\n", "thing", "Extra inputs"),
    ],
)
def test_mistake_in_a_file_names_the_file(
    tmp_path: Path, text: str, name: str, message: str
) -> None:
    with pytest.raises(errors.IntegrationError, match=message) as caught:
        discover(ship(tmp_path, text, name))
    assert f"{name}.yaml" in str(caught.value)


def test_inventory_ships_item_and_stock_entry_labels() -> None:
    assert {"inventory.item", "inventory.stock_entry"} <= set(shipped_templates())


def test_schema_file_is_up_to_date() -> None:
    """Editors check the YAML with it; LABELS_UPDATE_GOLDEN=1 writes it again."""
    path = Path(__file__).resolve().parents[3] / "schemas" / "label.schema.json"
    if os.environ.get("LABELS_UPDATE_GOLDEN"):
        text = json.dumps(json_schema(), indent=2, ensure_ascii=False)
        path.write_text(f"{text}\n", encoding="utf-8")
    assert json.loads(path.read_text(encoding="utf-8")) == json_schema()
