"""What ``null`` means in a write, on documents and in rows alike (issue #449).

A field that is not sent stays as it is; ``null`` empties it, whatever its
type. An emptied field stores NULL and does not get its default again. Two
things stand against that:

- a field that is required, by its module or by the tenant, is refused (422);
- a column that always holds a value cannot store NULL. If its default is the
  empty value of its type (0, off, no text), that is what empty means there;
  any other default says something nobody chose, so the field is refused too.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from typing import Any

from erp_core import errors
from erp_core.engine import EngineHandle
from erp_core.i18n.metadata_labels import FieldLabels

from erp_api.models import WriteSpec
from erp_api.resource.compiled import CompiledRequest

__all__ = ["emptied_fields", "empty_values", "not_null_columns", "refuse_empty", "still_empty"]


def emptied_fields(spec: WriteSpec, body: Mapping[str, Any]) -> frozenset[str]:
    """The fields ``body`` empties."""
    return frozenset(
        name for name, value in body.items() if value is None and name in spec.writable
    )


async def not_null_columns(engine: EngineHandle, bundle: CompiledRequest) -> frozenset[str]:
    """The columns of an entity's table that always hold a value."""
    rows = await engine.tx.connection.fetch(
        "SELECT a.attname FROM pg_attribute a"
        " JOIN pg_class t ON t.oid = a.attrelid"
        " JOIN pg_namespace n ON n.oid = t.relnamespace"
        " WHERE n.nspname = $1 AND t.relname = $2"
        " AND a.attnum > 0 AND NOT a.attisdropped AND a.attnotnull",
        bundle.schema,
        bundle.table,
    )
    return frozenset(str(row["attname"]) for row in rows)


def empty_values(
    spec: WriteSpec, emptied: Iterable[str], not_null: Collection[str]
) -> dict[str, Any]:
    """What each emptied field stores: ``None``, or 0, off or no text if it must hold a value."""
    values: dict[str, Any] = {}
    for name in emptied:
        default = spec.model.model_fields[name].default
        # A field without a default has a sentinel here, which is not falsy.
        values[name] = default if name in not_null and not default else None
    return values


def still_empty(
    values: Mapping[str, Any], emptied: Iterable[str], not_null: Collection[str]
) -> list[str]:
    """The emptied fields that have no value, though their column needs one."""
    return [name for name in emptied if name in not_null and values.get(name) is None]


def refuse_empty(spec: WriteSpec, names: Iterable[str]) -> None:
    """422 with the label of every field in ``names``; nothing if there is none."""
    lacking = sorted(names)
    if not lacking:
        return
    labels = FieldLabels(
        entity_key=spec.entity_key, fields=tuple((name, spec.labels[name]) for name in lacking)
    )
    raise errors.UnprocessableError(
        f"Must not be empty: {labels}",
        field_errors=[
            {"field": name, "code": "required", "message": "must not be empty"} for name in lacking
        ],
        code="must_not_be_empty",
        params={"fields": labels},
    )
