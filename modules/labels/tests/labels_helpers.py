"""Shared helpers of the labels suites: read the output back, run the API.

The ZPL and PDF readers understand exactly what the module writes. They are
independent of the renderers: a test compares what a printer would put on
paper, not what the code meant to write.
"""

from __future__ import annotations

import io
import json
import math
import os
import re
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import asyncpg
import httpx
import zxingcpp
from erp_core.db import engine_transaction_for_job, get_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.events import WorkerEvent
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.permissions import RIGHTS
from erp_core.testing import create_app, create_identity_user, delete_identity_user
from erp_labels.jobs import PRINT_EVENT, print_labels
from erp_labels.model import Definition, Stock, parse_definition, parse_stock
from erp_labels.store import seed_stock
from erp_worker.runner import HandlerContext
from fastapi import FastAPI
from PIL import Image, ImageDraw
from pypdf import PdfReader
from pypdf.generic import ContentStream

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
API = "/api/v1/m/labels"


def definition(*elements: dict[str, Any], **more: Any) -> Definition:
    """A template from its elements."""
    return parse_definition({"elements": list(elements), **more})


def stock(width: float = 50, height: float = 30, **more: Any) -> Stock:
    """A label stock; a roll unless told otherwise."""
    return parse_stock({"width_mm": width, "height_mm": height, **more})


def a4_grid(**more: Any) -> Stock:
    """A4 with 3 x 7 labels."""
    grid = {
        "kind": "sheet",
        "columns": 3,
        "rows": 7,
        "margin_left_mm": 7,
        "margin_top_mm": 15,
        "pitch_x_mm": 66,
        "pitch_y_mm": 38,
    }
    return stock(63, 38, **{**grid, **more})


def scan(image: Image.Image) -> list[tuple[str, str]]:
    """The barcodes a scanner finds: format name and text."""
    framed = Image.new("L", (image.width + 40, image.height + 40), 255)
    framed.paste(image.convert("L"), (20, 20))
    found = zxingcpp.read_barcodes(framed)
    return sorted((str(code.format).replace(" ", "").replace("-", ""), code.text) for code in found)


# -- ZPL ------------------------------------------------------------------------


def _unpack_rows(data: str, row_digits: int) -> list[str]:
    """Undo the run-length coding of ``^GFA`` data."""
    rows: list[str] = []
    row, count = "", 0
    for char in data:
        if char in ",!:":
            if char == ":":
                assert row == ""
                rows.append(rows[-1])
            else:
                rows.append(row.ljust(row_digits, "0" if char == "," else "F"))
            row = ""
            continue
        if "G" <= char <= "Y":
            count += ord(char) - ord("G") + 1
        elif "g" <= char <= "z":
            count += 20 * (ord(char) - ord("g") + 1)
        else:
            row += char * (count or 1)
            count = 0
        if len(row) == row_digits:
            rows.append(row)
            row = ""
    assert row == ""
    return rows


def read_zpl(data: bytes) -> list[tuple[Image.Image, int]]:
    """Every format of a file as the printed picture and its quantity."""
    out = []
    for body in re.findall(r"\^XA(.*?)\^XZ", data.decode("ascii"), re.DOTALL):
        width = int(re.search(r"\^PW(\d+)", body).group(1))  # type: ignore[union-attr]
        height = int(re.search(r"\^LL(\d+)", body).group(1))  # type: ignore[union-attr]
        image = Image.new("1", (width, height), 1)
        draw = ImageDraw.Draw(image)
        for x, y, command in re.findall(r"\^FO(\d+),(\d+)(\^G.*?)\^FS", body):
            left, top = int(x), int(y)
            if command.startswith("^GB"):
                w, h, thick = (int(part) for part in command[3:].split(","))
                assert thick >= min(w, h)
                draw.rectangle((left, top, left + w - 1, top + h - 1), fill=0)
                continue
            _, total, _, row_bytes, packed = command[1:].split(",", 4)
            rows = _unpack_rows(packed, int(row_bytes) * 2)
            assert len(rows) * int(row_bytes) == int(total)
            dots = Image.frombytes(
                "1", (int(row_bytes) * 8, len(rows)), bytes.fromhex("".join(rows))
            )
            image.paste(0, (left, top), dots)
        out.append((image, int(re.search(r"\^PQ(\d+)", body).group(1))))  # type: ignore[union-attr]
    return out


# -- PDF ------------------------------------------------------------------------


def _multiply(a: list[float], b: list[float]) -> list[float]:
    return [
        a[0] * b[0] + a[1] * b[2],
        a[0] * b[1] + a[1] * b[3],
        a[2] * b[0] + a[3] * b[2],
        a[2] * b[1] + a[3] * b[3],
        a[4] * b[0] + a[5] * b[2] + b[4],
        a[4] * b[1] + a[5] * b[3] + b[5],
    ]


_PT = 25.4 / 72


def _pdf_marks(data: bytes, page: int) -> Iterator[tuple[str, list[Any], list[float], Any]]:
    """What a page draws: operator, operands, matrix to mm from the top left, font.

    The labels a page refers to are followed. For text the matrix includes
    the text position, and the font is its resource and size.
    """
    reader = PdfReader(io.BytesIO(data))
    sheet = reader.pages[page]

    def walk(
        content: Any, resources: Any, matrix: list[float]
    ) -> Iterator[tuple[str, list[Any], list[float], Any]]:
        stack = [matrix]
        font: Any = None
        text = matrix
        for operands, operator in ContentStream(content, reader).operations:
            name = operator.decode()
            if name == "q":
                stack.append(stack[-1])
            elif name == "Q":
                stack.pop()
            elif name == "cm":
                stack[-1] = _multiply([float(v) for v in operands], stack[-1])
            elif name == "Do":
                form = resources["/XObject"][operands[0]].get_object()
                inner = [float(v) for v in form.get("/Matrix", [1, 0, 0, 1, 0, 0])]
                yield from walk(form, form["/Resources"], _multiply(inner, stack[-1]))
            elif name == "Tm":
                text = _multiply([float(v) for v in operands], stack[-1])
            elif name == "Tf":
                font = (resources["/Font"][operands[0]].get_object(), float(operands[1]))
            elif name in ("re", "Tj"):
                yield name, operands, text if name == "Tj" else stack[-1], font

    top_left = [_PT, 0, 0, -_PT, 0, float(sheet.mediabox.height) * _PT]
    yield from walk(sheet.get_contents(), sheet["/Resources"], top_left)


def pdf_rects(data: bytes, page: int = 0) -> list[tuple[float, float, float, float]]:
    """The filled rectangles of a page in mm from the top left, labels resolved."""
    found = []
    for name, operands, m, _ in _pdf_marks(data, page):
        if name != "re":
            continue
        x, y, w, h = (float(v) for v in operands)
        corners = [
            (px * m[0] + py * m[2] + m[4], px * m[1] + py * m[3] + m[5])
            for px, py in ((x, y), (x + w, y + h))
        ]
        left, right = sorted(c[0] for c in corners)
        top, bottom = sorted(c[1] for c in corners)
        found.append((left, top, right - left, bottom - top))
    return found


@dataclass(frozen=True)
class PrintedText:
    """A text on a page: where its baseline starts, how it looks and reads."""

    x: float
    y: float
    #: Size on paper, in points.
    size: float
    bold: bool
    #: Clockwise, 0 for text from left to right.
    degrees: float


def pdf_texts(data: bytes, page: int = 0) -> list[PrintedText]:
    """The texts of a page in mm from the top left, in the order they are drawn."""
    return [
        PrintedText(
            x=m[4],
            y=m[5],
            size=font[1] * math.hypot(m[2], m[3]) / _PT,
            bold="Bold" in str(font[0]["/BaseFont"]),
            degrees=math.degrees(math.atan2(m[1], m[0])),
        )
        for name, _, m, font in _pdf_marks(data, page)
        if name == "Tj"
    ]


def draw_rects(
    rects: list[tuple[float, float, float, float]], size: tuple[float, float], scale: float = 20
) -> Image.Image:
    """The rectangles as a picture a scanner can read."""
    image = Image.new("L", (round(size[0] * scale), round(size[1] * scale)), 255)
    draw = ImageDraw.Draw(image)
    for x, y, w, h in rects:
        draw.rectangle(
            (
                round(x * scale),
                round(y * scale),
                round((x + w) * scale) - 1,
                round((y + h) * scale) - 1,
            ),
            fill=0,
        )
    return image


def pdf_text(data: bytes, page: int = 0) -> str:
    """The text a reader can copy from a page."""
    return PdfReader(io.BytesIO(data)).pages[page].extract_text()


# -- API ------------------------------------------------------------------------


async def add_member(admin: asyncpg.Connection, tenant_id: UUID, *roles: str) -> dict[str, Any]:
    """A user of the tenant with these roles."""
    user_id = uuid.uuid4()
    await create_identity_user(admin, user_id, f"labels-{user_id.hex}@test.example")
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id, display_name) VALUES ($1, $2, $3)',
        user_id,
        tenant_id,
        f"Labels {roles[0]}",
    )
    for role in roles:
        await admin.execute(
            "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, $3)"
            " ON CONFLICT DO NOTHING",
            uuid.uuid4(),
            tenant_id,
            role,
        )
        await admin.execute(
            "INSERT INTO core.user_role (tenant_id, user_id, role_id)"
            " SELECT $1, $2, id FROM core.role WHERE tenant_id = $1 AND name = $3",
            tenant_id,
            user_id,
            role,
        )
    return {"tenant_id": tenant_id, "user_id": user_id, "roles": roles}


async def add_tenant(admin: asyncpg.Connection, tag: str) -> UUID:
    """A tenant that uses inventory and labels."""
    tenant_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Labels {tag}",
        f"labels-{tag}-{tenant_id.hex[:12]}",
    )
    for module in ("core", "inventory", "labels"):
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state) VALUES ($1, $2, 'enabled')",
            tenant_id,
            module,
        )
    return tenant_id


async def drop_tenant(admin: asyncpg.Connection, tenant_id: UUID) -> None:
    """Remove a tenant with its users and everything a test wrote."""
    users = await admin.fetch('SELECT id FROM core."user" WHERE active_tenant_id = $1', tenant_id)
    for table in (
        "labels.print_job",
        "labels.label_template",
        "labels.label_stock",
        "inventory.stock_entry_line",
        "inventory.stock_entry",
        "inventory.item",
        "inventory.warehouse",
        "events.outbox",
        "events.handler_deliveries",
        "core.naming_counter",
        "meta.tenant_module",
        "meta.customization",
        "core.user_role",
        "core.role",
        "core.doc_share",
        "core.tenant_member",
        "audit.change_log",
    ):
        await admin.execute(f"DELETE FROM {table} WHERE tenant_id = $1", tenant_id)  # noqa: S608 -- fixed names above
    for user in users:
        await admin.execute('DELETE FROM core."user" WHERE id = $1', user["id"])
        await delete_identity_user(admin, user["id"])
    await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)


def app_for(member: dict[str, Any]) -> FastAPI:
    """The API with this member signed in."""
    app = create_app()
    app.dependency_overrides[get_request_context] = lambda: RequestContext(
        user_id=str(member["user_id"]),
        tenant_id=str(member["tenant_id"]),
        roles=tuple(member["roles"]),
        platform_admin=False,
        principal_type="user",
        scopes=(),
    )
    return app


async def call(
    member: dict[str, Any], method: str, path: str, *, status: int | None = None, **kwargs: Any
) -> Any:
    """One request as ``member``; checks the status and returns the JSON body."""
    transport = httpx.ASGITransport(app=app_for(member))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.request(method, path, **kwargs)
    if status is not None:
        assert response.status_code == status, response.text
    return response.json() if response.content else None


@dataclass
class Shop:
    """A tenant with stock data; ids are strings as the API returns them."""

    admin_connection: asyncpg.Connection
    tenant_id: UUID
    boss: dict[str, Any]
    worker: dict[str, Any]
    items: list[str]
    warehouses: list[str]
    entry: str
    lines: list[str]
    #: Stock id by key of the common size.
    stocks: dict[str, str]

    async def customize(self, target: str, kind: str, payload: dict[str, Any]) -> None:
        """Store a customization of this tenant."""
        await self.admin_connection.execute(
            "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
            " VALUES ($1, $2, $3, $4::jsonb)",
            self.tenant_id,
            target,
            kind,
            json.dumps(payload),
        )
        invalidate_all_cached()

    async def hide_field(self, entity: str, field: str) -> None:
        """Raise a field to a level nobody holds."""
        await self.customize(
            entity, "property_override", {"field": field, "property": "permlevel", "value": 5}
        )

    async def set_rights(
        self, entity: str, role: str, *rights: str, if_owner: bool = False
    ) -> None:
        """Replace the rights of a role on an entity in this tenant."""
        await self.customize(
            entity,
            "permission_rule",
            {
                "entity": entity,
                "role": role,
                "if_owner": if_owner,
                **{right: right in rights for right in RIGHTS},
            },
        )

    async def hide_rows(self, entity: str, role: str, condition: dict[str, Any]) -> None:
        """Let a role see only the documents that match."""
        await self.customize(
            entity,
            "record_rule",
            {"entity": entity, "roles": [role], "apply_to": ["read"], "filter": condition},
        )

    def request(self, **changes: Any) -> dict[str, Any]:
        """A print request for the first item on the 50 x 30 roll."""
        return {
            "entity": "inventory.Item",
            "template": "inventory.item",
            "stock_id": self.stocks["roll-50x30"],
            "rows": [{"document_id": self.items[0], "copies": 1}],
            **changes,
        }


async def make_shop(admin: asyncpg.Connection, tag: str) -> Shop:
    """A tenant with an admin, a stock user, two items and one stock entry."""
    tenant_id = await add_tenant(admin, tag)
    boss = await add_member(admin, tenant_id, "Tenant Admin")
    worker = await add_member(admin, tenant_id, "Stock User")
    async with admin.transaction():
        await seed_stock(admin, tenant_id=tenant_id)
    resource = "/api/v1/resource/inventory"

    async def create(entity: str, values: dict[str, Any]) -> dict[str, Any]:
        created: dict[str, Any] = await call(
            boss, "POST", f"{resource}.{entity}", status=201, json=values
        )
        return created

    warehouses = [
        (await create("Warehouse", {"warehouse_name": f"{name} {tag}"}))["id"]
        for name in ("Átvevő", "Belső")
    ]
    items = [
        (await create("Item", {"item_code": code, "item_name": f"{name} {tag}", "uom": "db"}))["id"]
        for code, name in (("CSAV-1", "Tűzőkapocs"), ("ANYA-2", "Őszi űrszelvény"))
    ]
    entry = await create(
        "StockEntry",
        {
            "entry_type": "Receipt",
            "posting_date": "2026-12-20",
            "lines": [
                {"item": items[0], "qty": "3", "target_warehouse": warehouses[0]},
                {"item": items[1], "qty": "2.5", "target_warehouse": warehouses[1]},
            ],
        },
    )
    full = await call(boss, "GET", f"{resource}.StockEntry/{entry['id']}", status=200)
    rows = await admin.fetch(
        "SELECT id, name FROM labels.label_stock WHERE tenant_id = $1", tenant_id
    )
    return Shop(
        admin_connection=admin,
        tenant_id=tenant_id,
        boss=boss,
        worker=worker,
        items=items,
        warehouses=warehouses,
        entry=entry["id"],
        lines=[line["id"] for line in full["lines"]],
        stocks={row["name"].removeprefix("SYS-"): str(row["id"]) for row in rows},
    )


async def run_job(tenant_id: UUID, job_id: str, *, attempts: int = 0) -> dict[str, Any]:
    """Let the worker handle a queued job, in a transaction like the real one."""
    event = WorkerEvent(
        event_id=uuid.uuid4(),
        tenant_id=tenant_id,
        event_type=PRINT_EVENT,
        entity_key="labels.PrintJob",
        document_id=UUID(job_id),
        payload={"job_id": job_id},
        attempts=attempts,
    )
    pool = await get_pool()
    async with engine_transaction_for_job(tenant_id=tenant_id, pool=pool) as tx:
        ctx = HandlerContext(tenant_id=tenant_id, event_id=event.event_id, connection=tx.connection)
        result: dict[str, Any] = await print_labels(event, ctx)  # type: ignore[assignment]
        return result


async def print_file(shop: Shop, member: dict[str, Any], **request: Any) -> bytes:
    """Print as ``member``: request, worker, download."""
    job = await call(member, "POST", f"{API}/jobs", status=202, json=shop.request(**request))
    await run_job(shop.tenant_id, job["id"])
    link = await call(member, "GET", f"{API}/jobs/{job['id']}/file", status=200)
    async with httpx.AsyncClient() as client:
        response = await client.get(link["url"])
    assert response.status_code == 200, response.text
    return response.content
