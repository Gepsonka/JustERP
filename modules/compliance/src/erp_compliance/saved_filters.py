"""Saved list filters that look for an anonymized person (issue #568).

People save filters under a name of their own ("Anna Smith", ``email = ...``), and
such a filter is a copy of the value. An anonymization deletes it, whoever saved it.

A filter stays while another record of the type still has what it looks for: "city =
Budapest" says nothing about one person, and a colleague may need it.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from erp_core.data import NOW, update
from erp_core.tables import USER_VIEW_SETTINGS

from erp_compliance import common

__all__ = ["ErasedValues", "forget_saved_filters"]


@dataclass(frozen=True, slots=True)
class ErasedValues:
    """The values a run took out of the records of one type, as lower-case text."""

    schema: str
    table: str
    columns: dict[str, set[str]] = field(default_factory=dict)
    custom: dict[str, set[str]] = field(default_factory=dict)

    def add(self, name: str, value: Any, *, custom: bool = False) -> None:
        """Note the old ``value`` of a field."""
        text = "" if value is None else str(value).strip().lower()
        if text:
            (self.custom if custom else self.columns).setdefault(name, set()).add(text)

    def found_by(self, name: str, wanted: str) -> bool:
        """Whether a condition on field ``name`` looks for an erased value, or a word of it."""
        is_custom = name.startswith("custom.")
        values = (self.custom if is_custom else self.columns).get(name.removeprefix("custom."), ())
        return any(wanted == value or wanted in value.split() for value in values)

    def all_values(self) -> Iterator[tuple[str, str]]:
        """Every erased value with the name of its field, as filters write it."""
        for name, values in self.columns.items():
            yield from ((name, value) for value in values)
        for name, values in self.custom.items():
            yield from ((f"custom.{name}", value) for value in values)


async def forget_saved_filters(
    connection: Any, *, tenant_id: UUID, erased: Mapping[str, ErasedValues]
) -> int:
    """Delete the saved filters that look for an erased value (by record type); their number.

    Call it once the records have their new values.
    """
    rows = await connection.fetch(
        "SELECT id, entity_key, settings FROM core.user_view_settings"
        " WHERE tenant_id = $1 AND entity_key = ANY($2::text[]) ORDER BY id FOR UPDATE",
        tenant_id,
        list(erased),
    )
    deleted = 0
    for row in rows:
        settings = json.loads(row["settings"])
        saved = settings.get("saved_filters") or []
        kept = [
            item
            for item in saved
            if not await _tells_of_erased(connection, tenant_id, item, erased[row["entity_key"]])
        ]
        if len(kept) == len(saved):
            continue
        await update(
            connection,
            USER_VIEW_SETTINGS,
            row["id"],
            {"settings": json.dumps({**settings, "saved_filters": kept}), "modified_at": NOW},
            tenant_id=tenant_id,
        )
        deleted += len(saved) - len(kept)
    return deleted


async def _tells_of_erased(
    connection: Any, tenant_id: UUID, saved: Mapping[str, Any], erased: ErasedValues
) -> bool:
    title = str(saved.get("name", "")).lower()
    suspects = [(name, value) for name, value in erased.all_values() if value in title]
    suspects += [
        (name, wanted)
        for name, wanted in _conditions(saved.get("filter"))
        if erased.found_by(name, wanted)
    ]
    for name, value in suspects:
        if not await _still_there(connection, tenant_id, erased, name, value):
            return True
    return False


def _conditions(node: Any) -> Iterator[tuple[str, str]]:
    """The fields of a filter with the text of each value they are compared with."""
    if isinstance(node, list):
        for item in node:
            yield from _conditions(item)
    elif isinstance(node, dict):
        name, value = node.get("field"), node.get("value")
        if isinstance(name, str):
            for one in value if isinstance(value, list) else [value]:
                if one is not None:
                    yield name, str(one).strip("%").strip().lower()
        else:
            for item in node.values():
                yield from _conditions(item)


async def _still_there(
    connection: Any, tenant_id: UUID, erased: ErasedValues, name: str, value: str
) -> bool:
    """Whether a record of the type still has ``value`` in the field, or in a part of it."""
    if name.startswith("custom."):
        column, arguments = "custom ->> $3", [name.removeprefix("custom.")]
    else:
        column, arguments = f"{common.qi(name)}::text", []
    return bool(
        await connection.fetchval(
            f"SELECT EXISTS (SELECT 1 FROM {common.qi(erased.schema)}.{common.qi(erased.table)}"  # noqa: S608 quoted identifiers
            f" WHERE tenant_id = $1 AND strpos(lower({column}), $2) > 0)",
            tenant_id,
            value,
            *arguments,
        )
    )
