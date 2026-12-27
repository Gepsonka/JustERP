"""The rules for ``line_of``: a field that names a line of another document (issue #501)."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Any

from erp_core.kernel.schema.field_types import holds_record_id

__all__ = ["line_field_problems"]


def line_field_problems(definitions: Mapping[str, Mapping[str, Any]]) -> Iterator[str]:
    """What is wrong with the ``line_of`` fields of these entities, by key.

    The field needs a uuid column, or two spellings of one id would be two
    lines, and every document that holds the rows needs the field that names
    the other document. The line's own entity may belong to a module that is
    not installed, so only the write checks it.
    """
    for key, definition in definitions.items():
        for item in definition.get("fields", []):
            if item.get("line_of") is None:
                continue
            where = f"{key}: field {item['name']!r}"
            if not definition.get("is_child", False):
                yield f"{where}: 'line_of' is for child entities"
                continue
            line_of = item["line_of"]
            if not isinstance(line_of, Mapping) or not all(
                isinstance(line_of.get(part), str) for part in ("document", "entity")
            ):
                yield f"{where}: 'line_of' needs a 'document' and an 'entity'"
                continue
            if not holds_record_id(item):
                yield f"{where}: 'line_of' needs a 'data' field with 'column: {{ type: uuid }}'"
            linking = line_of["document"]
            for parent_key, parent in definitions.items():
                fields = parent.get("fields", [])
                if not any(row.get("target") == key for row in fields if row["type"] == "table"):
                    continue
                named = next((row for row in fields if row["name"] == linking), None)
                if named is None or not (named["type"] == "link" or holds_record_id(named)):
                    yield (
                        f"{where}: 'line_of.document' names {linking!r}, which is no link and no"
                        f" 'data' field with a uuid column in {parent_key}"
                    )
