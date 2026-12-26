"""``schemas/entity.schema.json``: the storage keys and typos in any key (issue #365)."""

from __future__ import annotations

from typing import Any

import pytest
from erp_core.metadata.sync import (
    MetadataValidationError,
    _default_repo_root,
    _entity_schema,
    _validate_entity,
)

VALID: dict[str, Any] = {
    "entity": "Doc",
    "module": "shop",
    "table": "shop.doc",
    "label": "Doc",
    "fields": [
        {"name": "ref", "type": "link", "target": "shop.Doc", "on_delete": "set_null"},
        {"name": "total", "type": "currency", "column": {"default": 0, "nullable": True}},
        {"name": "code", "type": "data", "column": {"default": None}},
        {"name": "ref_id", "type": "data", "column": {"type": "uuid"}},
    ],
    "internal_columns": [
        {"name": "blob", "type": "binary"},
        {"name": "state", "type": "select", "options": {"choices": ["a"]}, "default": "a"},
    ],
    "checks": [{"name": "ck_doc_total", "expression": "total >= 0"}],
    "indexes": [
        {
            "name": "uq_doc_code",
            "columns": ["ref", {"column": "total", "descending": True}, {"expression": "code"}],
            "unique": True,
            "where": "code IS NOT NULL",
        }
    ],
}


def _validate(definition: dict[str, Any]) -> None:
    _validate_entity(definition, _entity_schema(_default_repo_root()), "doc.yaml")


def test_the_storage_keys_are_accepted() -> None:
    _validate(VALID)


def _field(**extra: Any) -> dict[str, Any]:
    return {"fields": [{"name": "f", "type": "data", **extra}]}


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"index": []}, "'index' was unexpected"),
        ({"check": []}, "'check' was unexpected"),
        (_field(ondelete="cascade"), "'ondelete' was unexpected"),
        (_field(on_delete="ignore"), "fields/0/on_delete: 'ignore' is not one of"),
        (_field(column={"nulable": True}), "'nulable' was unexpected"),
        (_field(column={"nullable": "yes"}), "fields/0/column/nullable: 'yes' is not of type"),
        (_field(column={"type": "text"}), "fields/0/column/type: 'text' is not one of"),
        ({"internal_columns": [{"name": "a", "type": "table"}]}, "'table' is not one of"),
        (
            {"internal_columns": [{"name": "a", "type": "data", "label": "A"}]},
            "'label' was unexpected",
        ),
        ({"checks": [{"name": "ck_x"}]}, "'expression' is a required property"),
        ({"checks": [{"name": "positive", "expression": "a"}]}, "checks/0/name: 'positive'"),
        ({"indexes": [{"name": "ix_x"}]}, "'columns' is a required property"),
        ({"indexes": [{"name": "ix_x", "columns": []}]}, "indexes/0/columns"),
        (
            {"indexes": [{"name": "ix_x", "columns": [{"colunm": "a"}]}]},
            "indexes/0/columns/0: .*'colunm' was unexpected",
        ),
        ({"indexes": [{"name": "ix_x", "columns": ["a"], "using": "gin"}]}, "'using' was"),
    ],
)
def test_mistakes_are_named(change: dict[str, Any], message: str) -> None:
    with pytest.raises(MetadataValidationError, match=message):
        _validate({**VALID, **change})
