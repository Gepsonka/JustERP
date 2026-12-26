"""Which database foreign key a link field gets (issue #365, ARCHITECTURE.md §9.12).

The dependency between the two modules decides:

- the module itself, the kernel (``core``) and every module in ``depends``
  are always installed with it, so the link is a foreign key;
- a module it only ``uses`` may be missing from the build, so the link stays a
  plain ``uuid`` that the engine validates;
- a link to any other module is a mistake and fails the build.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from enum import StrEnum
from typing import Any

from erp_core.kernel import KERNEL_NAME
from erp_core.kernel.schema.field_types import is_stored
from erp_core.modules.manifest import ModuleManifest
from erp_core.schema.errors import SchemaError

__all__ = [
    "LinkKind",
    "check_child_table",
    "check_module_links",
    "check_not_child",
    "child_tables",
    "classify_link",
    "relation_to",
    "stored_links",
]


class LinkKind(StrEnum):
    """How the linking module relates to the module that owns the target."""

    OWN = "own"
    KERNEL = "kernel"
    DEPENDS = "depends"
    USES = "uses"

    @property
    def has_foreign_key(self) -> bool:
        """Whether the target table is guaranteed to exist next to this one."""
        return self is not LinkKind.USES


def classify_link(manifest: ModuleManifest, target: str, *, source: str) -> LinkKind:
    """The kind of the link ``source`` (``entity.field``) to ``target`` (``module.Entity``).

    Raises :class:`SchemaError` for a target module that is neither the
    module itself, the kernel, in ``depends``, nor behind a ``uses`` feature.
    """
    owner, dot, entity = target.partition(".")
    if not (owner and dot and entity):
        raise SchemaError(f"{source}: link target {target!r} must be '<module>.<Entity>'")
    kind = relation_to(manifest, owner)
    if kind is not None:
        return kind
    raise SchemaError(
        f"{source}: links to {target!r}, but module {manifest.name!r} neither depends on"
        f" {owner!r} nor uses one of its features. Add {owner!r} to 'depends' in"
        f" modules/{manifest.name}/module.yaml (the link becomes a foreign key), or a"
        f" '{owner}.<capability>' feature to 'uses' (the engine validates the link)."
    )


def relation_to(manifest: ModuleManifest, owner: str) -> LinkKind | None:
    """How the module relates to the module ``owner``; ``None`` when it declares nothing."""
    if owner == manifest.name:
        return LinkKind.OWN
    if owner == KERNEL_NAME:
        return LinkKind.KERNEL
    if owner in {requirement.name for requirement in manifest.requirements}:
        return LinkKind.DEPENDS
    if owner in {use.feature.partition(".")[0] for use in manifest.uses}:
        return LinkKind.USES
    return None


def check_not_child(source: str, target: str, definition: Mapping[str, Any] | None) -> None:
    """Refuse a link to a child row: the engine rejects every write of one."""
    if definition is not None and definition.get("is_child", False):
        raise SchemaError(
            f"{source}: links to {target!r}, a child table, whose rows are reached only"
            " through their parent. Store the row's id instead: 'type: data' with"
            " 'column: {type: uuid}'"
        )


def stored_links(definition: Mapping[str, Any]) -> Iterable[tuple[str, str]]:
    """``(column, target)`` of every link that is a real column of the entity or table."""
    for part in ("fields", "internal_columns", "columns"):
        for column in definition.get(part, []):
            if column.get("type") == "link" and is_stored(column):
                yield str(column["name"]), str(column.get("target") or "")


def child_tables(definition: Mapping[str, Any]) -> Iterable[tuple[str, str]]:
    """``(field, target)`` of every ``table`` field: the entity's child rows."""
    for field in definition.get("fields", []):
        if field.get("type") == "table":
            yield str(field["name"]), str(field.get("target") or "")


def check_child_table(key: str, field: str, target: str) -> None:
    """Refuse child rows kept in another module's table.

    That module generates the table, and its foreign key can name only its
    own parent entity, so rows of any other parent would be refused.
    """
    if target.partition(".")[0] != key.partition(".")[0]:
        raise SchemaError(
            f"{key}.{field}: child rows of {target!r} belong to another module. A 'table'"
            " field needs a child entity of its own module; define one there"
        )


def check_module_links(
    manifest: ModuleManifest, definitions: Mapping[str, Mapping[str, Any]]
) -> None:
    """Refuse a module whose entities link to undeclared modules.

    ``definitions`` maps entity keys to entity YAML, and ``schema.table`` to the
    declaration of a table without an entity; other modules' are ignored.
    """
    for key, definition in definitions.items():
        if key.partition(".")[0] != manifest.name:
            continue
        for field, target in stored_links(definition):
            classify_link(manifest, target, source=f"{key}.{field}")
            check_not_child(f"{key}.{field}", target, definitions.get(target))
        for field, target in child_tables(definition):
            check_child_table(key, field, target)
