"""Shared helpers of the printing suites: a shop with people, the API and the worker."""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final
from uuid import UUID

import asyncpg
import httpx
import pytest
from erp_core.child_process import ChildCaller
from erp_core.db import get_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.events import HANDLER_SPEC_ATTRIBUTE, WorkerEvent
from erp_core.jobs import RetryPolicy
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.storage import get_s3_client, s3_settings_from_env
from erp_core.testing import create_app, create_identity_user, delete_identity_user
from erp_printing import rendering
from erp_printing.jobs import render_batch, render_pdf
from erp_printing.pdf import pdf_backend_available
from erp_worker.runner import run_event_handler
from fastapi import FastAPI

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
API = "/api/v1/m/printing"
CUSTOMER = "crm.Customer"
_MISBEHAVING: Final = Path(__file__).with_name("misbehaving_pdf_child.py")
#: Nothing listens there: the storage cannot be reached.
DEAD_STORAGE = "http://127.0.0.1:9"


#: The real typesetter. CI has Pango, so there these tests must not skip.
needs_weasyprint = pytest.mark.skipif(
    not pdf_backend_available("weasyprint") and not os.environ.get("CI"),
    reason="WeasyPrint/Pango is unavailable here",
)
#: A real image of one pixel.
PNG: Final = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42m"
    "P8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


@dataclass(frozen=True)
class Person:
    """Somebody who signs in to one tenant."""

    tenant_id: UUID
    user_id: UUID
    role: str


@dataclass
class Shop:
    """A tenant with printing, its administrator and two members."""

    tenant_id: UUID
    db: asyncpg.Connection
    admin: Person
    seller: Person
    other_seller: Person

    async def call(
        self, person: Person, method: str, path: str, *, status: int, **more: Any
    ) -> Any:
        """Ask the API as ``person``; the answer must have ``status``."""
        transport = httpx.ASGITransport(app=app_for(person))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.request(method, path, **more)
        assert response.status_code == status, response.text
        return response.json() if response.content else None

    async def customer(self, name: str = "Acme Corp", **values: Any) -> dict[str, Any]:
        body = {"customer_name": name, **values}
        created: dict[str, Any] = await self.call(
            self.admin, "POST", f"/api/v1/resource/{CUSTOMER}", status=201, json=body
        )
        return created

    async def format(self, title: str = "Standard", **values: Any) -> dict[str, Any]:
        body = {
            "entity": CUSTOMER,
            "title": title,
            "template": "<h1>{{ doc.customer_name }}</h1>",
            **values,
        }
        created: dict[str, Any] = await self.call(
            self.admin, "POST", f"{API}/formats", status=201, json=body
        )
        return created

    async def print(
        self, person: Person, format_id: str, document_id: str, *, status: int = 202
    ) -> dict[str, Any]:
        body = {"entity": CUSTOMER, "document_id": document_id}
        job: dict[str, Any] = await self.call(
            person, "POST", f"{API}/formats/{format_id}/render", status=status, json=body
        )
        return job

    async def job(self, person: Person, job_id: str, *, status: int = 200) -> dict[str, Any]:
        job: dict[str, Any] = await self.call(person, "GET", f"{API}/jobs/{job_id}", status=status)
        return job

    async def batch(self, person: Person, batch_id: str, *, status: int = 200) -> dict[str, Any]:
        batch: dict[str, Any] = await self.call(
            person, "GET", f"{API}/batches/{batch_id}", status=status
        )
        return batch

    async def render_batch(
        self, person: Person, document_ids: list[str], *, mode: str = "combined", **more: Any
    ) -> dict[str, Any]:
        body = {"entity": CUSTOMER, "document_ids": document_ids, "mode": mode, **more}
        batch: dict[str, Any] = await self.call(
            person, "POST", f"{API}/batches/render", status=202, json=body
        )
        return batch

    async def render_list(self, person: Person, **values: Any) -> dict[str, Any]:
        body = {"entity": CUSTOMER, "columns": ["name", "phone"], **values}
        batch: dict[str, Any] = await self.call(
            person, "POST", f"{API}/lists/render", status=202, json=body
        )
        return batch

    async def waiting_input(self) -> int:
        """How many prints of the tenant still keep what they show."""
        count: int = await self.db.fetchval(
            "SELECT count(*) FROM printing.print_input WHERE tenant_id = $1", self.tenant_id
        )
        return count

    async def printed(self, key: str) -> bytes:
        """The stored bytes of a finished print."""
        settings = s3_settings_from_env()
        stored = get_s3_client(settings).get_object(Bucket=settings.bucket, Key=key)
        data: bytes = stored["Body"].read()
        return data

    async def everything_stored(self, tables: Iterable[str]) -> str:
        """All rows this tenant has in ``tables``, as one text to search in."""
        parts: list[str] = []
        for table in tables:
            rows = await self.db.fetch(
                f"SELECT to_jsonb(t)::text AS row FROM {table} AS t WHERE tenant_id = $1",  # noqa: S608
                self.tenant_id,
            )
            parts.extend(str(row["row"]) for row in rows)
        return "\n".join(parts)


#: For work in a child process that no other tenant waits behind.
CALLER: Final = ChildCaller(UUID(int=1), 60)


def misbehave(monkeypatch: pytest.MonkeyPatch, how: str) -> None:
    """From now on the typesetter ``loops``, ``hoards``, ``crashes`` or ``refuses``.

    Ask for the print before: without a known backend the API refuses it.
    """
    monkeypatch.setattr(rendering, "_PDF_CHILD", _MISBEHAVING)
    monkeypatch.setenv("PRINTING_PDF_BACKEND", how)


@asynccontextmanager
async def restricted_field(
    db: asyncpg.Connection, fieldname: str, entity_key: str = CUSTOMER
) -> AsyncIterator[None]:
    """Only people with rights at level 1 may read this field, here nobody."""
    change = "UPDATE meta.field SET permlevel = $1 WHERE entity_key = $2 AND fieldname = $3"
    await db.execute(change, 1, entity_key, fieldname)
    invalidate_all_cached()
    try:
        yield
    finally:
        await db.execute(change, 0, entity_key, fieldname)
        invalidate_all_cached()


@asynccontextmanager
async def without_right(
    db: asyncpg.Connection, right: str, role: str = "Sales Manager", entity_key: str = CUSTOMER
) -> AsyncIterator[None]:
    """The role has lost one right on the entity."""
    change = f"UPDATE meta.permission SET {right} = $1 WHERE entity_key = $2 AND role = $3"  # noqa: S608
    await db.execute(change, False, entity_key, role)
    invalidate_all_cached()
    try:
        yield
    finally:
        await db.execute(change, True, entity_key, role)
        invalidate_all_cached()


def app_for(person: Person) -> FastAPI:
    """The API with ``person`` signed in."""
    app = create_app()
    app.dependency_overrides[get_request_context] = lambda: RequestContext(
        user_id=str(person.user_id),
        tenant_id=str(person.tenant_id),
        roles=(person.role,),
        platform_admin=False,
        principal_type="user",
        scopes=(),
    )
    return app


async def attempt(tenant_id: UUID, print_id: str, *, attempts: int = 0, batch: bool = False) -> str:
    """One attempt of the real worker runner at a queued print; what it decides."""
    handler = render_batch if batch else render_pdf
    spec = getattr(handler, HANDLER_SPEC_ATTRIBUTE)
    outcome = await run_event_handler(
        await get_pool(),
        handler_name=handler.__qualname__,
        fn=handler,
        event=WorkerEvent(
            event_id=uuid.uuid4(),
            tenant_id=tenant_id,
            event_type=spec.event_type,
            entity_key=None,
            document_id=UUID(print_id),
            payload={"batch_id" if batch else "job_id": print_id},
            attempts=attempts,
        ),
        policy=RetryPolicy(max_attempts=spec.max_attempts),
        timeout_seconds=spec.timeout_seconds,
    )
    return outcome.disposition


async def work(tenant_id: UUID, print_id: str, *, batch: bool = False) -> int:
    """Every attempt the worker makes at a print, without the waiting; how many."""
    for attempts in range(10):
        if await attempt(tenant_id, print_id, attempts=attempts, batch=batch) != "retry":
            return attempts + 1
    raise AssertionError("the worker never stops trying")


async def add_person(db: asyncpg.Connection, tenant_id: UUID, role: str) -> Person:
    """A new user with ``role`` in the tenant."""
    person = Person(tenant_id, uuid.uuid4(), role)
    await create_identity_user(db, person.user_id, f"print-{person.user_id.hex}@test.example")
    await db.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', person.user_id, tenant_id
    )
    role_id = await db.fetchval(
        "INSERT INTO core.role (tenant_id, name) VALUES ($1, $2)"
        " ON CONFLICT (tenant_id, name) DO UPDATE SET name = excluded.name RETURNING id",
        tenant_id,
        role,
    )
    await db.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        tenant_id,
        person.user_id,
        role_id,
    )
    return person


async def waits_for_a_lock(task: asyncio.Task[Any]) -> bool:
    """Whether the task comes to wait for a row somebody else holds, not just takes long."""
    watcher = await asyncpg.connect(ADMIN_DSN)
    try:
        while not task.done():
            if await watcher.fetchval(
                "SELECT EXISTS (SELECT 1 FROM pg_stat_activity"
                " WHERE datname = current_database() AND wait_event_type = 'Lock')"
            ):
                return True
            await asyncio.wait([task], timeout=0.05)
        return False
    finally:
        await watcher.close()


async def open_shop(db: asyncpg.Connection) -> Shop:
    """A new tenant with CRM, printing and compliance enabled."""
    tenant_id = uuid.uuid4()
    await db.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, 'Print Shop', $2)",
        tenant_id,
        f"print-{tenant_id.hex}",
    )
    for module in ("core", "crm", "printing", "compliance"):
        await db.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state) VALUES ($1, $2, 'enabled')",
            tenant_id,
            module,
        )
    return Shop(
        tenant_id=tenant_id,
        db=db,
        admin=await add_person(db, tenant_id, "Tenant Admin"),
        seller=await add_person(db, tenant_id, "Sales Manager"),
        other_seller=await add_person(db, tenant_id, "Sales Manager"),
    )


_TABLES = (
    "printing.print_input",
    "printing.print_batch",
    "printing.print_log",
    "printing.print_job",
    "printing.print_format",
    "compliance.anonymization_log",
    "compliance.anonymization_run",
    "crm.contact",
    "crm.customer",
    "core.naming_counter",
    "events.outbox",
    "events.handler_deliveries",
    "meta.tenant_module",
    "core.user_role",
    "core.role",
    "audit.change_log",
)


async def close_shop(shop: Shop) -> None:
    """Remove the tenant and all its rows."""
    for table in _TABLES:
        await shop.db.execute(f"DELETE FROM {table} WHERE tenant_id = $1", shop.tenant_id)  # noqa: S608
    for person in (shop.admin, shop.seller, shop.other_seller):
        await shop.db.execute('DELETE FROM core."user" WHERE id = $1', person.user_id)
        await delete_identity_user(shop.db, person.user_id)
    await shop.db.execute("DELETE FROM core.tenant WHERE id = $1", shop.tenant_id)
