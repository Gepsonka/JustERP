"""Shared constants and small helpers for the resource package."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.custom_values import fitting_values
from erp_core.data import JsonbMerge
from erp_core.filters import FieldType, FilterField
from fastapi import Request

from erp_api.models import WriteSpec, serialize_document

_IDENTIFIER: re.Pattern[str] = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


_ENTITY_KEY: re.Pattern[str] = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_][A-Za-z0-9_]*$")


_FILTERABLE_TYPES: dict[str, FieldType] = {
    "data": "text",
    "text": "text",
    "long_text": "text",
    "rich_text": "text",
    "select": "text",
    "attachment": "text",
    "image": "text",
    "int": "int",
    "decimal": "decimal",
    "currency": "decimal",
    "percent": "decimal",
    "quantity": "decimal",
    "check": "boolean",
    "date": "date",
    "datetime": "datetime",
    "time": "time",
    "link": "uuid",
}


_SORTABLE_STANDARD: dict[str, FieldType] = {
    "id": "uuid",
    "name": "text",
    "docstatus": "int",
    "created_at": "datetime",
    "modified_at": "datetime",
    "version": "int",
}


#: Sortable structural columns on child entities (§6.2): ``idx`` keeps
#: child-row reports in document order without joining the parent.
_CHILD_SORTABLE: dict[str, FieldType] = {
    "parent_id": "uuid",
    "parent_field": "text",
    "idx": "int",
}


_LIST_LIMIT_DEFAULT = 20


_LIST_LIMIT_MAX = 200


_SEARCH_LIMIT_DEFAULT = 10


_SEARCH_LIMIT_MAX = 50


_SEARCH_QUERY_MAX = 200


#: Link field types validated against their target entity (issue #25, §11 step 9).
_LINK_TYPES: Final = frozenset({"link", "dynamic_link"})


#: Dot paths follow at most two link hops (``a.b`` / ``a.b.c``).
_DOT_MAX_LEVELS: Final = 2


#: Search endpoint (issue #25, §12): autocomplete defaults and abuse caps.
_SEARCH_LIMIT_DEFAULT = 10


_SEARCH_LIMIT_MAX = 50


_SEARCH_QUERY_MAX = 200


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def _check_identifier(kind: str, value: str) -> str:
    if not isinstance(value, str) or _IDENTIFIER.match(value) is None:
        raise errors.IntegrationError(f"Invalid SQL identifier for {kind}: {value!r}")
    return value


def _check_entity_key(entity_key: str) -> str:
    if not isinstance(entity_key, str) or _ENTITY_KEY.match(entity_key) is None:
        raise errors.NotFound(f"Unknown entity {entity_key!r}")
    return entity_key


def _split_table(table: str) -> tuple[str, str]:
    schema, dot, name = table.partition(".")
    if not dot or not schema or not name:
        raise errors.IntegrationError(f"Invalid entity table {table!r}: expected 'schema.table'")
    return _check_identifier("schema", schema), _check_identifier("table", name)


def _json_default(value: Any) -> str:
    if isinstance(value, datetime | date | time):
        return value.isoformat()
    if isinstance(value, UUID | Decimal):
        return str(value)
    raise TypeError(f"Value of type {type(value).__name__} is not JSON serializable")


def _parse_json_object(raw: str, *, what: str) -> dict[str, Any]:
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise errors.ValidationError(
            f"Invalid {what}: not valid JSON ({exc.msg})",
            field_errors=[{"field": what, "message": f"not valid JSON: {exc.msg}"}],
        ) from exc
    except (ValueError, RecursionError) as exc:  # thousands of digits or levels
        raise errors.ValidationError(
            f"Invalid {what}: not readable",
            field_errors=[{"field": what, "message": "a number or the nesting is too large"}],
        ) from exc
    if not isinstance(parsed, dict):
        raise errors.ValidationError(
            f"Invalid {what}: must be a JSON object",
            field_errors=[{"field": what, "message": "must be a JSON object"}],
        )
    return parsed


async def _json_body(request: Request) -> dict[str, Any]:
    try:
        parsed = await request.json()
    except (ValueError, RecursionError) as exc:
        # ``JSONDecodeError`` and ``UnicodeDecodeError`` are ``ValueError``
        # subclasses; huge integer literals and hostile nesting raise plain
        # ``ValueError``/``RecursionError`` from the same parse (issue #277).
        raise errors.ValidationError(
            "Request body must be a JSON object",
            field_errors=[{"field": "body", "message": "request body must be a JSON object"}],
        ) from exc
    if not isinstance(parsed, dict):
        raise errors.ValidationError(
            "Request body must be a JSON object",
            field_errors=[{"field": "body", "message": "request body must be a JSON object"}],
        )
    return parsed


def _bind_value(value: Any) -> Any:
    """Render mappings/sequences to JSON text for physical column binding."""
    if isinstance(value, dict | list):
        return json.dumps(value, default=_json_default)
    return value


def _jsonable(value: Any) -> Any:
    """Render one value JSON-serializable (iterative, never a 500).

    UUIDs, datetimes and decimals become strings; mappings and sequences
    are copied with converted leaves. The explicit stack keeps hostile
    nesting from exhausting the interpreter stack: deep payloads are
    rejected earlier with a 400 naming the field (``_check_text_safe``
    in ``errors.py``); this helper just must never raise
    ``RecursionError`` itself (issue #285).
    """
    if isinstance(value, UUID | datetime | date | time | Decimal):
        return str(value)
    if not isinstance(value, dict | list):
        return value
    root: Any = {} if isinstance(value, dict) else []
    stack: list[tuple[Any, Any]] = [(value, root)]
    while stack:
        src, dst = stack.pop()
        if isinstance(src, dict):
            for key, item in src.items():
                if isinstance(item, UUID | datetime | date | time | Decimal):
                    dst[key] = str(item)
                elif isinstance(item, dict):
                    child: dict[Any, Any] = {}
                    dst[key] = child
                    stack.append((item, child))
                elif isinstance(item, list):
                    child_list: list[Any] = []
                    dst[key] = child_list
                    stack.append((item, child_list))
                else:
                    dst[key] = item
        else:
            for item in src:
                if isinstance(item, UUID | datetime | date | time | Decimal):
                    dst.append(str(item))
                elif isinstance(item, dict):
                    child_dict: dict[Any, Any] = {}
                    dst.append(child_dict)
                    stack.append((item, child_dict))
                elif isinstance(item, list):
                    nested: list[Any] = []
                    dst.append(nested)
                    stack.append((item, nested))
                else:
                    dst.append(item)
    return root


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------
def _stored_custom(row: Any) -> dict[str, Any]:
    """The custom values of one stored row."""
    raw_custom = dict(row).get("custom", {})
    custom: dict[str, Any] = {}
    if isinstance(raw_custom, dict):
        custom = raw_custom
    elif isinstance(raw_custom, str) and raw_custom:
        try:
            parsed = json.loads(raw_custom)
        except json.JSONDecodeError as exc:
            raise errors.IntegrationError("Stored custom fields are not valid JSON") from exc
        if isinstance(parsed, dict):
            custom = parsed
    return custom


def _row_to_document(row: Any, spec: WriteSpec) -> dict[str, Any]:
    """A stored row as an API document; a custom value that does not fit its field is empty.

    A column wins over a custom value of its name, which is from before a module
    brought the column.
    """
    values = dict(row) if spec.source is None else spec.source.own_columns(row)
    custom = {name: value for name, value in _stored_custom(row).items() if name not in values}
    if spec.source is not None:  # every field is one of the entity's own, so all are shown
        custom = {**dict.fromkeys(spec.custom_fields), **custom}
    return serialize_document(values, fitting_values(custom, spec.field_types))


def _custom_changes(values: Mapping[str, Any], shown: Mapping[str, Any]) -> dict[str, Any]:
    """The assignment that stores the custom ``values`` that differ from ``shown``.

    A row can hold values its document does not show, those of a deleted field for
    example. They stay, because nobody who saves a document means them (issue #482).
    """
    changed = {
        name: value for name, value in values.items() if name not in shown or value != shown[name]
    }
    if not changed:
        return {}
    return {"custom": JsonbMerge(json.dumps(changed, default=_json_default))}


# ---------------------------------------------------------------------------
# Child tables (§6.2, issue #24)
# ---------------------------------------------------------------------------

#: Structural columns every child table carries. Always selected and
#: readable on child entities so child rows stay joinable in reports.
CHILD_LINK_COLUMNS: tuple[str, str, str] = ("parent_id", "parent_field", "idx")


# ---------------------------------------------------------------------------
# List (filter DSL + keyset pagination on (sort_field, id))
# ---------------------------------------------------------------------------
def filterable_type(spec: WriteSpec, name: str) -> FieldType | None:
    """How a field compares in filters and sorts; ``None`` when it does not."""
    if name in spec.id_fields:
        return "uuid"
    return _FILTERABLE_TYPES.get(spec.field_types.get(name, ""))


def _filter_fields(spec: WriteSpec, *, table_alias: str | None = None) -> dict[str, FilterField]:
    fields: dict[str, FilterField] = {
        "id": FilterField(name="id", column="id", fieldtype="uuid", table_alias=table_alias),
        "name": FilterField(name="name", column="name", table_alias=table_alias),
        "docstatus": FilterField(
            name="docstatus", column="docstatus", fieldtype="int", table_alias=table_alias
        ),
        "workflow_state": FilterField(
            name="workflow_state", column="workflow_state", table_alias=table_alias
        ),
        "owner_id": FilterField(
            name="owner_id", column="owner_id", fieldtype="uuid", table_alias=table_alias
        ),
        "created_at": FilterField(
            name="created_at",
            column="created_at",
            fieldtype="datetime",
            table_alias=table_alias,
        ),
        "created_by": FilterField(
            name="created_by",
            column="created_by",
            fieldtype="uuid",
            table_alias=table_alias,
        ),
        "modified_at": FilterField(
            name="modified_at",
            column="modified_at",
            fieldtype="datetime",
            table_alias=table_alias,
        ),
        "modified_by": FilterField(
            name="modified_by",
            column="modified_by",
            fieldtype="uuid",
            table_alias=table_alias,
        ),
        "version": FilterField(
            name="version", column="version", fieldtype="int", table_alias=table_alias
        ),
    }
    for name in spec.field_types:
        mapped = filterable_type(spec, name)
        if mapped is None:
            continue
        tree = (
            spec.tree_scope
            if spec.tree_scope is not None and name == spec.tree_scope.parent_column
            else None
        )
        if name in spec.selectable:
            declared = FilterField(
                name=name, column=name, fieldtype=mapped, table_alias=table_alias, tree=tree
            )
            fields[name] = declared
            if name in spec.custom_fields:
                fields[f"custom.{name}"] = declared
        elif name in spec.custom_fields:
            declared = FilterField(
                name=name,
                column="custom",
                custom_key=name,
                fieldtype=mapped,
                table_alias=table_alias,
            )
            fields[name] = declared
            fields[f"custom.{name}"] = declared
    if spec.is_child:
        # Structural link columns keep child rows joinable in reports (§6.2).
        fields["parent_id"] = FilterField(
            name="parent_id", column="parent_id", fieldtype="uuid", table_alias=table_alias
        )
        fields["parent_field"] = FilterField(
            name="parent_field", column="parent_field", table_alias=table_alias
        )
        fields["idx"] = FilterField(
            name="idx", column="idx", fieldtype="int", table_alias=table_alias
        )
    return fields


def _offset_placeholders(sql: str, offset: int) -> str:
    return re.sub(r"\$(\d+)", lambda match: f"${int(match.group(1)) + offset}", sql)
