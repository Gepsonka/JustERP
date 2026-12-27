"""Tree metadata tests (issue #263, ``ARCHITECTURE.md`` §7).

Database-free: the ``tree`` entity block is validated where it is
declared — JSON schema, sync loader, and the document compiler — so a
malformed parent link fails fast with the entity and layer instead of
corrupting tree reads later. Nothing here names a business entity: the
scratch ``tmod.Node`` stands in for future hierarchical data.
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
    (module_dir / "metadata" / "entities" / "node.yaml").write_text(entity_yaml)
    return tmp_path


_VALID_YAML = """\
entity: Node
module: tmod
table: tmod.node
label: Node
tree:
  parent: parent
  max_depth: 5
fields:
  - name: title
    type: data
  - name: parent
    type: link
    target: tmod.Node
"""


def test_sync_accepts_valid_tree_block(tmp_path: Path) -> None:
    """A well-formed tree block loads into the module metadata."""
    root = _write_module(tmp_path, "tmod", _VALID_YAML)
    metadata = load_module_metadata("tmod", root)
    assert [entity.key for entity in metadata.entities] == ["tmod.Node"]


@pytest.mark.parametrize(
    ("label", "entity_yaml", "match"),
    [
        (
            "unknown-option",
            _VALID_YAML.replace("  max_depth: 5", "  max_depth: 5\n  depth: 5"),
            "tree/depth: unknown option",
        ),
        (
            "missing-parent",
            _VALID_YAML.replace("  parent: parent\n", ""),
            "parent",
        ),
        (
            "unknown-parent",
            _VALID_YAML.replace("parent: parent", "parent: nope"),
            "tree parent 'nope' is not a field",
        ),
        (
            "non-link-parent",
            _VALID_YAML.replace("parent: parent", "parent: title"),
            "must be a stored link",
        ),
        (
            "custom-storage-parent",
            _VALID_YAML.replace(
                "  - name: parent\n    type: link\n    target: tmod.Node",
                "  - name: parent\n    type: link\n    target: tmod.Node\n    storage: custom",
            ),
            "must be a stored link",
        ),
        (
            "foreign-target",
            _VALID_YAML.replace("target: tmod.Node", "target: tmod.Other"),
            "must link to the entity itself",
        ),
        (
            "zero-depth",
            _VALID_YAML.replace("max_depth: 5", "max_depth: 0"),
            "must be greater than or equal to 1",
        ),
        (
            "over-deep",
            _VALID_YAML.replace("max_depth: 5", "max_depth: 1001"),
            "must be less than or equal to 1000",
        ),
        (
            "text-depth",
            _VALID_YAML.replace("max_depth: 5", "max_depth: '32'"),
            "must be a valid integer",
        ),
        (
            "child-table",
            "is_child: true\n" + _VALID_YAML,
            "'is_child': hierarchical data needs one row per node",
        ),
        (
            "singleton",
            "singleton: true\n" + _VALID_YAML,
            "'singleton': hierarchical data needs one row per node",
        ),
    ],
)
def test_sync_rejects_invalid_tree_blocks(
    tmp_path: Path, label: str, entity_yaml: str, match: str
) -> None:
    """Each malformed tree shape fails at sync with a naming detail."""
    root = _write_module(tmp_path, "tmod", entity_yaml)
    with pytest.raises(MetadataValidationError, match=match):
        load_module_metadata("tmod", root)


# ---------------------------------------------------------------------------
# Compiler (no database)
# ---------------------------------------------------------------------------


def _compile_tree_entity(
    definition: dict[str, Any],
    *,
    is_child: bool = False,
    is_singleton: bool = False,
    parent_storage: str = "column",
) -> dict[str, Any]:
    entity = {
        "key": "tmod.Node",
        "module": "tmod",
        "table_name": "tmod.node",
        "label": "Node",
        "is_child": is_child,
        "is_submittable": False,
        "is_singleton": is_singleton,
        "naming_rule": None,
        "title_field": None,
        "search_fields": [],
        "track_changes": True,
        "definition": json.dumps(definition),
        "is_active": True,
    }
    fields = [
        {
            "entity_key": "tmod.Node",
            "fieldname": "title",
            "module": "tmod",
            "fieldtype": "data",
            "label": "Title",
            "storage": "column",
            "options": None,
            "required": False,
            "read_only": False,
            "unique_field": False,
            "default_val": None,
            "depends_on": None,
            "permlevel": 0,
            "in_list_view": True,
            "in_filter": False,
        },
        {
            "entity_key": "tmod.Node",
            "fieldname": "parent",
            "module": "tmod",
            "fieldtype": "link",
            "label": "Parent",
            "storage": parent_storage,
            "options": None,
            "required": False,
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


def _node_definition(tree: dict[str, Any] | None) -> dict[str, Any]:
    definition: dict[str, Any] = {
        "entity": "Node",
        "fields": [
            {"name": "title", "type": "data"},
            {"name": "parent", "type": "link", "target": "tmod.Node"},
        ],
    }
    if tree is not None:
        definition["tree"] = tree
    return definition


def test_compiler_compiles_valid_tree_block() -> None:
    """The compiled document carries the parent link and the depth limit."""
    document = compile_entity_document(
        **_compile_tree_entity(_node_definition({"parent": "parent", "max_depth": 5}))
    )
    assert document.tree is not None
    assert document.tree.parent == "parent"
    assert document.tree.max_depth == 5


def test_compiler_defaults_max_depth() -> None:
    """An omitted max_depth compiles to the documented default of 32."""
    document = compile_entity_document(
        **_compile_tree_entity(_node_definition({"parent": "parent"}))
    )
    assert document.tree is not None
    assert document.tree.max_depth == 32


def test_compiler_absent_tree_is_none() -> None:
    """Entities without a tree block compile with ``tree`` unset."""
    document = compile_entity_document(**_compile_tree_entity(_node_definition(None)))
    assert document.tree is None


@pytest.mark.parametrize(
    ("label", "tree", "match"),
    [
        (
            "unknown-parent",
            {"parent": "nope"},
            r"tree parent 'nope' of 'tmod\.Node' is not a field",
        ),
        (
            "bad-depth",
            {"parent": "parent", "max_depth": 0},
            r"tree\.max_depth of 'tmod\.Node' must be an integer",
        ),
    ],
)
def test_compiler_rejects_bad_tree_blocks(label: str, tree: dict[str, Any], match: str) -> None:
    """A tree block outside the final field list fails with entity + layer."""
    with pytest.raises(MetadataCompileError, match=match) as exc_info:
        compile_entity_document(**_compile_tree_entity(_node_definition(tree)))
    assert exc_info.value.layer == "tree"
    assert exc_info.value.entity_key == "tmod.Node"


def test_compiler_rejects_retargeted_parent() -> None:
    """A parent link patched at another entity breaks the tree contract."""
    definition = _node_definition({"parent": "parent"})
    definition["fields"][1]["target"] = "tmod.Other"
    with pytest.raises(MetadataCompileError, match="must link to the entity itself"):
        compile_entity_document(**_compile_tree_entity(definition))


def test_compiler_rejects_non_column_parent() -> None:
    """A parent that stops being a stored column fails the compile."""
    with pytest.raises(MetadataCompileError, match="must be a stored link"):
        compile_entity_document(
            **_compile_tree_entity(_node_definition({"parent": "parent"}), parent_storage="custom")
        )


@pytest.mark.parametrize("flag", ["is_child", "is_singleton"])
def test_compiler_rejects_lifecycle_mismatch(flag: str) -> None:
    """Child tables and singletons never compile as tree entities."""
    with pytest.raises(MetadataCompileError, match="cannot set"):
        compile_entity_document(
            **_compile_tree_entity(
                _node_definition({"parent": "parent"}),
                **{flag: True},  # type: ignore[arg-type]
            )
        )
