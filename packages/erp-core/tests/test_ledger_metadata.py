"""Ledger metadata tests (issue #46, ``ARCHITECTURE.md`` §20).

Database-free: the ``ledger`` entity block is validated where it is
declared — JSON schema, sync loader, and the document compiler — so a
malformed ledger fails fast with the entity and layer instead of
corrupting postings later.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from erp_core.metadata.compiler import MetadataCompileError, compile_entity_document
from erp_core.metadata.sync import MetadataValidationError, load_module_metadata

# ---------------------------------------------------------------------------
# Metadata validation (no database)
# ---------------------------------------------------------------------------


def _link_dir(link: Path, target: Path) -> None:
    """Symlink ``target`` at ``link``, or copy it where symlinks need privileges (Windows)."""
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        shutil.copytree(target, link)


def _write_module(tmp_path: Path, name: str, entity_yaml: str) -> Path:
    module_dir = tmp_path / "modules" / name
    (module_dir / "metadata" / "entities").mkdir(parents=True)
    _link_dir(tmp_path / "schemas", Path(__file__).resolve().parents[3] / "schemas")
    (module_dir / "module.yaml").write_text(f"name: {name}\nversion: 0.1.0\n")
    (module_dir / "metadata" / "entities" / "flow.yaml").write_text(entity_yaml)
    return tmp_path


_VALID_YAML = """\
entity: Flow
module: tmod
table: tmod.flow
label: Flow
ledger:
  dimensions: [region]
  amounts: [qty]
fields:
  - name: region
    type: data
  - name: qty
    type: quantity
"""


def test_sync_accepts_valid_ledger_block(tmp_path: Path) -> None:
    """A well-formed ledger block loads into the module metadata."""
    root = _write_module(tmp_path, "tmod", _VALID_YAML)
    metadata = load_module_metadata("tmod", root)
    assert [entity.key for entity in metadata.entities] == ["tmod.Flow"]


@pytest.mark.parametrize(
    ("label", "entity_yaml", "match"),
    [
        (
            "unknown-dimension",
            _VALID_YAML.replace("dimensions: [region]", "dimensions: [missing]"),
            "ledger dimension 'missing' is not a field",
        ),
        (
            "non-numeric-amount",
            _VALID_YAML.replace("- name: qty\n    type: quantity", "- name: qty\n    type: data"),
            "ledger amount 'qty' must be a numeric column field",
        ),
        (
            "overlap",
            _VALID_YAML.replace("amounts: [qty]", "amounts: [region]"),
            "cannot be both a ledger dimension and a ledger amount",
        ),
        (
            "bad-allow-negative",
            _VALID_YAML.replace("amounts: [qty]", "amounts: [qty]\n  allow_negative: 'no'"),
            "ledger/allow_negative: must be a valid boolean",
        ),
        (
            "submittable",
            "submittable: true\n" + _VALID_YAML,
            "'submittable': ledger rows are append-only entries",
        ),
        (
            "empty-dimensions",
            _VALID_YAML.replace("dimensions: [region]", "dimensions: []"),
            "ledger/dimensions: needs at least 1",
        ),
        (
            "reserved-field",
            _VALID_YAML.replace(
                "  - name: qty\n    type: quantity",
                "  - name: qty\n    type: quantity\n  - name: source_id\n    type: data",
            ),
            "reserved for the ledger posting links",
        ),
    ],
)
def test_sync_rejects_invalid_ledger_blocks(
    tmp_path: Path, label: str, entity_yaml: str, match: str
) -> None:
    """Each malformed ledger shape fails at sync with a naming detail."""
    root = _write_module(tmp_path, "tmod", entity_yaml)
    with pytest.raises(MetadataValidationError, match=match):
        load_module_metadata("tmod", root)


def _compile_ledger_entity(definition: dict[str, Any]) -> dict[str, Any]:
    entity = {
        "key": "tmod.Flow",
        "module": "tmod",
        "table_name": "tmod.flow",
        "label": "Flow",
        "is_child": False,
        "is_submittable": False,
        "is_singleton": False,
        "naming_rule": None,
        "title_field": None,
        "search_fields": [],
        "track_changes": True,
        "definition": json.dumps(definition),
        "is_active": True,
    }
    fields = [
        {
            "entity_key": "tmod.Flow",
            "fieldname": "region",
            "module": "tmod",
            "fieldtype": "data",
            "label": "Region",
            "storage": "column",
            "options": None,
            "required": True,
            "read_only": False,
            "unique_field": False,
            "default_val": None,
            "depends_on": None,
            "permlevel": 0,
            "in_list_view": True,
            "in_filter": False,
        },
        {
            "entity_key": "tmod.Flow",
            "fieldname": "qty",
            "module": "tmod",
            "fieldtype": "quantity",
            "label": "Qty",
            "storage": "column",
            "options": None,
            "required": True,
            "read_only": False,
            "unique_field": False,
            "default_val": None,
            "depends_on": None,
            "permlevel": 0,
            "in_list_view": False,
            "in_filter": False,
        },
    ]
    return {
        "entity": entity,
        "fields": fields,
        "entity_patches": [],
        "customizations": [],
        "views": [],
        "version": 1,
    }


def test_compiler_compiles_valid_ledger_block() -> None:
    """The compiled document carries dimensions, amounts and the flag."""
    document = compile_entity_document(
        **_compile_ledger_entity(
            {
                "entity": "Flow",
                "fields": [{"name": "region"}, {"name": "qty"}],
                "ledger": {
                    "dimensions": ["region"],
                    "amounts": ["qty"],
                    "allow_negative": True,
                },
            }
        )
    )
    assert document.ledger is not None
    assert document.ledger.dimensions == ["region"]
    assert document.ledger.amounts == ["qty"]
    assert document.ledger.allow_negative is True


def test_compiler_rejects_ledger_with_unknown_dimension() -> None:
    """A dimension outside the final field list fails with entity + layer."""
    with pytest.raises(MetadataCompileError, match=r"\[tmod\.Flow\]\[ledger\]"):
        compile_entity_document(
            **_compile_ledger_entity(
                {
                    "entity": "Flow",
                    "fields": [{"name": "region"}],
                    "ledger": {"dimensions": ["gone"], "amounts": ["qty"]},
                }
            )
        )


def test_compiler_rejects_non_mapping_ledger_block() -> None:
    """A non-mapping ledger block fails with entity + layer."""
    with pytest.raises(MetadataCompileError, match=r"\[tmod\.Flow\]\[ledger\]"):
        compile_entity_document(
            **_compile_ledger_entity(
                {
                    "entity": "Flow",
                    "fields": [{"name": "region"}],
                    "ledger": ["region"],
                }
            )
        )


def test_compiler_rejects_submittable_ledger() -> None:
    """Ledgers never carry a docstatus lifecycle, even via hand-written rows."""
    params = _compile_ledger_entity(
        {
            "entity": "Flow",
            "fields": [{"name": "region"}, {"name": "qty"}],
            "ledger": {"dimensions": ["region"], "amounts": ["qty"]},
        }
    )
    params["entity"] = {**params["entity"], "is_submittable": True}
    with pytest.raises(MetadataCompileError, match=r"\[tmod\.Flow\]\[ledger\]"):
        compile_entity_document(**params)


def test_compiler_rejects_dimension_amount_overlap() -> None:
    """One field cannot key the cache and be summed into it."""
    with pytest.raises(MetadataCompileError, match="cannot be"):
        compile_entity_document(
            **_compile_ledger_entity(
                {
                    "entity": "Flow",
                    "fields": [{"name": "region"}, {"name": "qty"}],
                    "ledger": {"dimensions": ["region"], "amounts": ["region", "qty"]},
                }
            )
        )


def test_compiler_rejects_non_numeric_amount() -> None:
    """Amounts outside the final numeric columns fail with entity + layer."""
    with pytest.raises(MetadataCompileError, match=r"\[tmod\.Flow\]\[ledger\]"):
        compile_entity_document(
            **_compile_ledger_entity(
                {
                    "entity": "Flow",
                    "fields": [{"name": "region"}, {"name": "qty"}],
                    "ledger": {"dimensions": ["qty"], "amounts": ["region"]},
                }
            )
        )
