"""Extra indexes of an entity or a table (ADR 0013)."""

from __future__ import annotations

from typing import Any, Unpack, override

from erp_core.definitions.fields import Field
from erp_core.definitions.options import IndexArgs, IndexPart
from erp_core.definitions.parts import frozen_text, thawed

__all__ = ["Index", "descending", "expression"]


class Index:
    """An index: its name, then its columns in order. ``tenant_id`` comes first by itself.

    ``Index("ix_task_open", "status", descending("due_date"), where="docstatus = 1")``
    """

    __slots__ = ("_text",)

    def __init__(
        self, name: str, /, *columns: str | IndexPart, **options: Unpack[IndexArgs]
    ) -> None:
        self._text = frozen_text({"name": name, "columns": list(columns), **options})

    @property
    def name(self) -> str:
        """Its name in the database."""
        return str(self.data["name"])

    @property
    def data(self) -> dict[str, Any]:
        """What the definition holds about it."""
        return thawed(self._text)

    @override
    def __repr__(self) -> str:
        return f"Index({self._text})"


def descending(column: str | Field) -> IndexPart:
    """A column in descending order, in an index or as the order of a list."""
    return {"column": column.name if isinstance(column, Field) else column, "descending": True}


def expression(sql: str) -> IndexPart:
    """An SQL expression as a part of an index."""
    return {"expression": sql}
