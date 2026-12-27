"""A scratch world of amounts in several currencies (issue #539).

``t96.Bill`` has its currency in ``currency_code``; its rows (``t96.BillLine``)
have theirs on the bill, or on the slip (``t96.Slip``) that holds them. A bill
also has an amount in the company's currency, one that names no currency, one
in another currency field, and one whose currency only the Tenant Admin reads.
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

BILL = "t96.Bill"
SLIP = "t96.Slip"
LINE = "t96.BillLine"

_OWN = {"currency_field": "currency_code"}
_TABLES = {BILL: "bill", SLIP: "slip", LINE: "bill_line"}
_SQL_TYPES = {
    "data": "text",
    "select": "text",
    "currency": "numeric(18,2)",
    "decimal": "numeric",
    "date": "date",
    "link": "uuid",
}

FIELDS: dict[str, list[dict[str, Any]]] = {
    BILL: [
        {"name": "label", "type": "data"},
        {"name": "shop", "type": "select", "options": {"choices": ["A", "B", "C", "D"]}},
        {"name": "day", "type": "date"},
        {"name": "currency_code", "type": "data"},
        {"name": "total", "type": "currency", "options": _OWN},
        {"name": "fee", "type": "decimal", "options": _OWN},
        {"name": "base_total", "type": "currency", "options": {"company_currency": True}},
        {"name": "loose", "type": "currency"},
        {"name": "weight", "type": "decimal"},
        {"name": "paid_in", "type": "data"},
        {"name": "paid", "type": "currency", "options": {"currency_field": "paid_in"}},
        {"name": "hidden_code", "type": "data", "permlevel": 1},
        {"name": "guarded", "type": "currency", "options": {"currency_field": "hidden_code"}},
        {"name": "lost", "type": "currency", "options": {"currency_field": "no_such_field"}},
        {"name": "previous", "type": "link", "target": BILL},
        {"name": "lines", "type": "table", "target": LINE},
    ],
    SLIP: [
        {"name": "label", "type": "data"},
        {"name": "currency_code", "type": "data"},
        {"name": "lines", "type": "table", "target": LINE},
    ],
    LINE: [
        {"name": "kind", "type": "select", "options": {"choices": ["Work", "Parts"]}},
        {
            "name": "price",
            "type": "currency",
            "options": {"currency_field": "parent.currency_code"},
        },
        {
            "name": "guarded",
            "type": "currency",
            "options": {"currency_field": "parent.hidden_code"},
        },
    ],
}


async def create_world(admin: asyncpg.Connection) -> None:
    """The three entities and their tables."""
    await admin.execute("CREATE SCHEMA IF NOT EXISTS t96")
    for key, table in _TABLES.items():
        await create_entity_table(
            admin, "t96", table, parent=("bill", "slip") if key == LINE else ""
        )
        await admin.execute(
            "INSERT INTO meta.entity (key, module, table_name, label, is_submittable, is_child,"
            " title_field, definition) VALUES ($1, 't96', $2, $3, FALSE, $4, $5, $6::jsonb)",
            key,
            f"t96.{table}",
            key.partition(".")[2],
            key == LINE,
            "kind" if key == LINE else "label",
            json.dumps({"entity": key.partition(".")[2], "fields": FIELDS[key]}),
        )
        for field in FIELDS[key]:
            if field["type"] != "table":
                await admin.execute(
                    f'ALTER TABLE t96.{table} ADD COLUMN "{field["name"]}"'
                    f" {_SQL_TYPES[field['type']]}"
                )
            await admin.execute(
                "INSERT INTO meta.field (entity_key, fieldname, module, fieldtype, label,"
                " storage, options, permlevel) VALUES ($1, $2, 't96', $3, $2, $4, $5::jsonb, $6)",
                key,
                field["name"],
                field["type"],
                "virtual" if field["type"] == "table" else "column",
                json.dumps(field["options"]) if "options" in field else None,
                field.get("permlevel", 0),
            )
        for role, level in (("Tenant Admin", 0), ("Tenant Admin", 1), ("Sales User", 0)):
            await admin.execute(
                "INSERT INTO meta.permission (entity_key, role, permlevel, module, can_read,"
                " can_export) VALUES ($1, $2, $3, 't96', TRUE, TRUE)",
                key,
                role,
                level,
            )
    invalidate_all_cached()


async def drop_world(admin: asyncpg.Connection) -> None:
    """Everything :func:`create_world` made."""
    for table in ("record_rule", "permission", "field"):
        await admin.execute(f"DELETE FROM meta.{table} WHERE module = 't96'")  # noqa: S608
    await admin.execute("DELETE FROM meta.entity WHERE module = 't96'")
    await admin.execute("DROP SCHEMA IF EXISTS t96 CASCADE")
    invalidate_all_cached()


async def insert(admin: asyncpg.Connection, entity: str, tenant_id: UUID, **values: Any) -> UUID:
    """One document or row of ``entity``."""
    row = {"tenant_id": tenant_id, "name": f"M-{uuid.uuid4().hex[:12]}", **values}
    columns = ", ".join(f'"{name}"' for name in row)
    marks = ", ".join(f"${index}" for index in range(1, len(row) + 1))
    created = await admin.fetchval(
        f"INSERT INTO t96.{_TABLES[entity]} ({columns}) VALUES ({marks}) RETURNING id",  # noqa: S608
        *row.values(),
    )
    return UUID(str(created))


async def bill(
    admin: asyncpg.Connection,
    tenant_id: UUID,
    shop: str | None,
    total: str | None,
    currency: str | None,
    **values: Any,
) -> UUID:
    """One bill over ``total`` in ``currency``."""
    amount = None if total is None else Decimal(total)
    amounts = {
        name: Decimal(value) if isinstance(value, str) and name not in _TEXTS else value
        for name, value in values.items()
    }
    return await insert(
        admin, BILL, tenant_id, shop=shop, total=amount, currency_code=currency, **amounts
    )


_TEXTS = {"label", "paid_in", "hidden_code", "custom"}


async def row(
    admin: asyncpg.Connection, tenant_id: UUID, document: UUID, kind: str, price: str, **more: Any
) -> UUID:
    """One row of a bill or a slip."""
    return await insert(
        admin,
        LINE,
        tenant_id,
        parent_id=document,
        parent_field="lines",
        idx=0,
        kind=kind,
        price=Decimal(price),
        **more,
    )


async def fill(admin: asyncpg.Connection, tenant_id: UUID) -> None:
    """Three shops; the forints are the most used, and shop B has a bill without a currency."""
    for shop, total, currency, day in (
        ("A", "1000", "HUF", date(2026, 1, 5)),
        ("A", "500.50", "HUF", date(2026, 1, 9)),
        ("A", "7", "EUR", date(2026, 2, 2)),
        ("B", "90000", "HUF", date(2026, 2, 3)),
        ("B", "3", None, date(2026, 2, 4)),
        ("C", "20.25", "EUR", date(2026, 3, 1)),
        ("C", "300", "HUF", None),
    ):
        await bill(admin, tenant_id, shop, total, currency, day=day)
