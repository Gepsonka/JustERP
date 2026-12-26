"""A scratch world of linked documents for the report builder (issue #497).

``t97.Visit`` links to ``t97.Place`` twice, to itself, to a hidden place and to
any document (a dynamic link); its rows (``t97.VisitLine``) and a tenant's custom
field link to a place too. A place links to its region, which is a place as well.
"""

from __future__ import annotations

import json
import uuid
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

import asyncpg
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.testing.schema import create_entity_table

VISIT = "t97.Visit"
LINE = "t97.VisitLine"
PLACE = "t97.Place"

_SQL_TYPES = {
    "data": "text",
    "select": "text",
    "int": "integer",
    "decimal": "numeric",
    "date": "date",
    "datetime": "timestamptz",
    "check": "boolean",
    "link": "uuid",
    "dynamic_link": "uuid",
}


def _link(name: str, target: str, **extra: Any) -> dict[str, Any]:
    return {"name": name, "type": "link", "target": target, **extra}


_KINDS = {"choices": ["Call", "Meeting", "Audit"]}

FIELDS: dict[str, list[dict[str, Any]]] = {
    PLACE: [
        {"name": "title", "type": "data"},
        {"name": "city", "type": "data"},
        {"name": "size", "type": "int"},
        {"name": "opened", "type": "date"},
        {"name": "secret", "type": "data", "permlevel": 1},
        _link("region", PLACE),
    ],
    VISIT: [
        {"name": "label", "type": "data"},
        {"name": "amount", "type": "decimal"},
        {"name": "day", "type": "date"},
        {"name": "seen_at", "type": "datetime"},
        {"name": "kind", "type": "select", "options": _KINDS},
        {"name": "done", "type": "check"},
        _link("place", PLACE),
        _link("other_place", PLACE),
        _link("hidden_place", PLACE, permlevel=1),
        _link("previous", VISIT),
        {"name": "about_type", "type": "data"},
        {"name": "about", "type": "dynamic_link", "options": {"entity_field": "about_type"}},
        {"name": "lines", "type": "table", "target": LINE},
    ],
    LINE: [
        {"name": "note", "type": "data"},
        {"name": "qty", "type": "int"},
        _link("place", PLACE),
    ],
}

#: The tenant's own fields: a link to a place, and a number on a place.
CUSTOM = {
    VISIT: [_link("custom_place", PLACE)],
    PLACE: [{"name": "rating", "type": "decimal"}, _link("custom_region", PLACE)],
}

_TABLES = {PLACE: "place", VISIT: "visit", LINE: "visit_line"}


async def _create_entity(admin: asyncpg.Connection, key: str) -> None:
    table, name = _TABLES[key], key.partition(".")[2]
    await create_entity_table(admin, "t97", table, parent="visit" if key == LINE else "")
    stored = [field for field in FIELDS[key] if field["type"] != "table"]
    for field in stored:
        await admin.execute(
            f'ALTER TABLE t97.{table} ADD COLUMN "{field["name"]}" {_SQL_TYPES[field["type"]]}'
        )
    await admin.execute(
        "INSERT INTO meta.entity (key, module, table_name, label, is_submittable, is_child,"
        " title_field, definition) VALUES ($1, 't97', $2, $3, FALSE, $4, $5, $6::jsonb)",
        key,
        f"t97.{table}",
        name,
        key == LINE,
        {PLACE: "title", VISIT: "label", LINE: "note"}[key],
        json.dumps({"entity": name, "fields": FIELDS[key]}),
    )
    for field in FIELDS[key]:
        await admin.execute(
            "INSERT INTO meta.field (entity_key, fieldname, module, fieldtype, label, storage,"
            " options, permlevel) VALUES ($1, $2, 't97', $3, $2, $4, $5::jsonb, $6)",
            key,
            field["name"],
            field["type"],
            "virtual" if field["type"] == "table" else "column",
            json.dumps(field["options"]) if "options" in field else None,
            field.get("permlevel", 0),
        )
    for role, level in (("Tenant Admin", 0), ("Tenant Admin", 1), ("Sales User", 0)):
        await admin.execute(
            "INSERT INTO meta.permission (entity_key, role, permlevel, module, can_read)"
            " VALUES ($1, $2, $3, 't97', TRUE)",
            key,
            role,
            level,
        )


async def create_world(admin: asyncpg.Connection) -> None:
    """The three entities, and their tables."""
    await admin.execute("CREATE SCHEMA IF NOT EXISTS t97")
    for key in (PLACE, VISIT, LINE):
        await _create_entity(admin, key)


async def drop_world(admin: asyncpg.Connection) -> None:
    """Everything :func:`create_world` made, and every rule a test added."""
    for table in ("record_rule", "permission", "field"):
        await admin.execute(f"DELETE FROM meta.{table} WHERE module = 't97'")  # noqa: S608
    await admin.execute("DELETE FROM meta.entity WHERE module = 't97'")
    await admin.execute("DROP SCHEMA IF EXISTS t97 CASCADE")
    invalidate_all_cached()


async def clear_tenant(admin: asyncpg.Connection, tenant_id: UUID) -> None:
    """What a test wrote for one tenant outside the scratch tables."""
    for table in ("meta.customization", "core.doc_share", "core.user_permission"):
        await admin.execute(f"DELETE FROM {table} WHERE tenant_id = $1", tenant_id)  # noqa: S608


async def add_custom_fields(admin: asyncpg.Connection, tenant_id: UUID) -> None:
    for entity, fields in CUSTOM.items():
        for field in fields:
            await admin.execute(
                "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
                " VALUES ($1, $2, 'custom_field', $3::jsonb)",
                tenant_id,
                entity,
                json.dumps({"label": field["name"], **field}),
            )
    invalidate_all_cached()


async def insert(admin: asyncpg.Connection, entity: str, tenant_id: UUID, **values: Any) -> UUID:
    """One document (or row) of ``entity``; custom fields go to ``custom``."""
    custom = {field["name"] for field in CUSTOM.get(entity, [])}
    row: dict[str, Any] = {
        "tenant_id": tenant_id,
        "name": f"D-{uuid.uuid4().hex[:10]}",
        **{key: value for key, value in values.items() if key not in custom},
        "custom": json.dumps({key: str(values[key]) for key in values if key in custom}),
    }
    columns = ", ".join(f'"{name}"' for name in row)
    marks = ", ".join(f"${index}" for index in range(1, len(row) + 1))
    created = await admin.fetchval(
        f"INSERT INTO t97.{_TABLES[entity]} ({columns}) VALUES ({marks}) RETURNING id",  # noqa: S608
        *row.values(),
    )
    return UUID(str(created))


async def fill(admin: asyncpg.Connection, tenant_id: UUID) -> dict[str, UUID]:
    """Three places (one in the region of another) and five visits with a row each."""
    ids: dict[str, UUID] = {}
    ids["north"] = await insert(
        admin, PLACE, tenant_id, title="North", city="Oslo", size=9, secret="n", rating="4.5"
    )
    ids["mill"] = await insert(
        admin,
        PLACE,
        tenant_id,
        title="Mill",
        city="Bergen",
        size=3,
        opened=date(2025, 2, 3),
        secret="m",
        region=ids["north"],
        custom_region=ids["north"],
        rating="2",
    )
    ids["dock"] = await insert(
        admin, PLACE, tenant_id, title="Dock", size=5, opened=date(2024, 7, 1), secret="d"
    )
    visits: list[tuple[str, dict[str, Any]]] = [
        ("v1", {"place": "mill", "other_place": "dock", "custom_place": "north", "kind": "Call"}),
        ("v2", {"place": "dock", "other_place": "mill", "previous": "v1", "kind": "Call"}),
        ("v3", {"place": "north", "custom_place": "mill", "previous": "v2", "kind": "Audit"}),
        ("v4", {"other_place": "north", "custom_place": "dock", "hidden_place": "mill"}),
        ("v5", {"place": "mill", "about": "mill", "previous": "v1", "kind": "Meeting"}),
    ]
    links = {"place", "other_place", "custom_place", "hidden_place", "previous", "about"}
    for index, (label, values) in enumerate(visits, start=1):
        resolved = {key: ids[value] if key in links else value for key, value in values.items()}
        ids[label] = await insert(
            admin,
            VISIT,
            tenant_id,
            label=label,
            amount=Decimal(index * 10),
            day=date(2026, index, 7) if index != 4 else None,
            **({"about_type": PLACE} if "about" in values else {}),
            **resolved,
        )
        ids[f"{label}-line"] = await insert(
            admin,
            LINE,
            tenant_id,
            parent_id=ids[label],
            parent_field="lines",
            idx=0,
            note=f"{label} row",
            qty=index,
            place=resolved.get("place"),
        )
    return ids
