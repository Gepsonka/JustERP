"""Checks of the ``column`` elements below a table field of a form view (issue #414).

They choose what the line grid shows. The grid leaves out what it does not
know, so a misspelled field would only be noticed as a missing column.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Any

__all__ = ["grid_column_problems"]


def grid_column_problems(
    layout: Any, entity_key: str, definitions: Mapping[str, Mapping[str, Any]]
) -> Iterator[str]:
    """Name every ``column`` element of a form layout that can not work.

    ``definitions`` holds the entity files of the module by key. A child
    entity of another module is not among them and is not checked.
    """
    for node in _mappings(layout):
        children = node.get("children")
        element = node.get("field")
        if not isinstance(element, Mapping):
            yield from grid_column_problems(children, entity_key, definitions)
            continue
        columns = _mappings([child.get("column") for child in _mappings(children)])
        if not columns:
            continue
        name = element.get("field")
        table = _fields(definitions.get(entity_key)).get(str(name))
        if table is None or table.get("type") != "table":
            yield f"{name!r} is no table field of {entity_key!r}, so it can not have columns"
            continue
        child_key = str(table.get("target"))
        child = definitions.get(child_key)
        for column in columns:
            yield from _column_problems(column, str(name), child_key, child)


def _column_problems(
    column: Mapping[str, Any], table: str, child_key: str, child: Mapping[str, Any] | None
) -> Iterator[str]:
    name = column.get("field")
    where = f"column {name!r} below {table!r}"
    if child is not None and name not in _fields(child):
        yield f"{where}: {child_key!r} has no such field"
    width = column.get("width")
    if width is not None and (
        isinstance(width, bool) or not isinstance(width, int | float) or width <= 0
    ):
        yield f"{where}: 'width' must be a number of pixels above 0, not {width!r}"


def _fields(definition: Mapping[str, Any] | None) -> dict[str, Mapping[str, Any]]:
    return {str(field.get("name")): field for field in _mappings((definition or {}).get("fields"))}


def _mappings(value: Any) -> list[Mapping[str, Any]]:
    items = value if isinstance(value, list) else []
    return [item for item in items if isinstance(item, Mapping)]
