"""The write layer's view of the kernel tables, derived from their definitions."""

from __future__ import annotations

from collections.abc import Iterable
from functools import cache
from pathlib import Path
from typing import Final

import sqlalchemy as sa
import yaml

from erp_core.data.writes import Table
from erp_core.kernel.schema.base import KERNEL_METADATA
from erp_core.kernel.schema.field_types import is_stored
from erp_core.kernel.schema.standard import standard_columns

__all__ = ["kernel_table", "write_table"]

_TENANT: Final = "tenant_id"

_ENTITIES: Final = Path(__file__).resolve().parents[1] / "metadata" / "entities"


def kernel_table(name: str) -> Table:
    """The write-layer table of the kernel table ``name`` (``core.role``).

    Every column but the tenant is writable, and the key is the primary key
    without the tenant (a table without a primary key names one in its
    ``info``). A kernel entity takes its columns from its YAML.
    """
    table = KERNEL_METADATA.tables.get(name)
    if table is not None:
        return write_table(table)
    return Table(name, columns=_entity_columns()[name])


def write_table(table: sa.Table) -> Table:
    """The write-layer table of a SQLAlchemy definition."""
    columns = table.c.keys()
    key: Iterable[str] = table.info.get("key") or [column.name for column in table.primary_key]
    # Keyed by the tenant alone, the tenant is what identifies the row.
    own_key = [column for column in key if column != _TENANT] or [_TENANT]
    return Table(
        table.fullname,
        columns=[column for column in columns if column != _TENANT],
        key=own_key,
        tenant_column=_TENANT if _TENANT in columns else None,
    )


@cache
def _entity_columns() -> dict[str, list[str]]:
    """The writable columns of every kernel entity, by table: the standard ones and its own."""
    columns: dict[str, list[str]] = {}
    for path in sorted(_ENTITIES.glob("*.yaml")):
        entity = yaml.safe_load(path.read_text(encoding="utf-8"))
        standard = [
            item.name
            for item in standard_columns("", is_child=False)
            if isinstance(item, sa.Column) and item.name != _TENANT
        ]
        own = [*filter(is_stored, entity["fields"]), *entity.get("internal_columns", [])]
        columns[entity["table"]] = [*standard, *(str(column["name"]) for column in own)]
    return columns
