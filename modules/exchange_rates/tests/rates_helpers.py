"""A bank that answers from recordings, and one tenant to fetch rates for."""

from __future__ import annotations

import json
import os
import re
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import asyncpg
import httpx
from erp_core.db import close_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.modules.features import invalidate_feature_cache
from erp_core.testing import (
    clear_module_enabled_cache,
    create_app,
    create_identity_user,
    delete_identity_user,
)
from erp_exchange_rates.feed import RateFeed
from erp_exchange_rates.fetching import fetch_due, fetch_for_person
from erp_exchange_rates.providers.base import BANK_UNREACHABLE, ProviderError, Request, Send
from erp_worker.runner import DetachedContext
from fastapi import FastAPI

FIXTURES = Path(__file__).parent / "fixtures"
MODULES = ("masterdata", "exchange_rates")
#: Active currencies of the test tenant. No bank here quotes the XAF.
CURRENCIES = ("CHF", "EUR", "HUF", "JPY", "USD", "XAF")

SETTINGS = "exchange_rates.RateSettings"
FETCH = "exchange_rates.RateFetch"
ORIGIN = "exchange_rates.FetchedRate"
RATE = "masterdata.CurrencyRate"


def recorded(name: str) -> bytes:
    """A bank's answer as recorded in December 2026."""
    return (FIXTURES / name).read_bytes()


def admin_dsn() -> str:
    """The ticket's database; CI's own stack is the only allowed default."""
    url = os.environ.get("DATABASE_URL")
    if url:
        return url
    if os.environ.get("CI"):
        return "postgresql://postgres:postgres@127.0.0.1:55433/justerp"
    raise RuntimeError("DATABASE_URL is unset: source the ticket .stack.env first")


def utc(text: str) -> datetime:
    """``2026-12-23T12:20`` as a UTC time."""
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


class Bank:
    """Both banks: recorded answers, changeable, and a switch to take them down."""

    def __init__(self) -> None:
        self.answers = {
            "www.ecb.europa.eu": recorded("ecb_hist_90d.xml"),
            "www.mnb.hu": recorded("mnb_table.html"),
        }
        self.down = False
        self.requests: list[Request] = []
        #: Called while a request is on its way (a person acts meanwhile).
        self.meanwhile: Any = None

    def sender(self, hosts: frozenset[str]) -> Send:
        """What :func:`erp_exchange_rates.transport.sender` would return."""
        (host,) = hosts

        def send(request: Request) -> bytes:
            self.requests.append(request)
            if self.meanwhile is not None:
                self.meanwhile()
            if self.down:
                raise ProviderError(BANK_UNREACHABLE, f"{host}: TimeoutError")
            return self._up_to(request, self.answers[host])

        return send

    @staticmethod
    def _up_to(request: Request, answer: bytes) -> bytes:
        """The MNB leaves out days outside the period asked for."""
        asked = re.search(r"datefrom=(\d{4}-\d\d-\d\d)&datetill=(\d{4}-\d\d-\d\d)", request.url)
        if asked is None:
            return answer
        rows = r"<tr>\s*<td class=\"rotate\">2026\. december (\d+)\..*?</tr>"
        return re.sub(
            rows,
            lambda row: row[0] if asked[1] <= f"2026-12-{int(row[1]):02}" <= asked[2] else "",
            answer.decode(),
            flags=re.DOTALL,
        ).encode()

    def correct(self, host: str, found: str, put: str) -> None:
        """Change one published value."""
        text = self.answers[host].decode()
        assert found in text
        self.answers[host] = text.replace(found, put, 1).encode()


@dataclass
class Office:
    """One tenant with the module on, driven like users and the worker drive it."""

    admin: asyncpg.Connection
    pool: asyncpg.Pool
    tenant_id: UUID
    user_id: UUID
    bank: Bank = field(default_factory=Bank)
    currencies: dict[str, UUID] = field(default_factory=dict)

    def app(self, *roles: str) -> FastAPI:
        """The API as a user with ``roles`` (a tenant admin by default)."""
        app = create_app()
        app.dependency_overrides[get_request_context] = lambda: RequestContext(
            user_id=str(self.user_id),
            tenant_id=str(self.tenant_id),
            roles=roles or ("Tenant Admin",),
            platform_admin=False,
            principal_type="user",
            scopes=(),
        )
        return app

    async def request(
        self, method: str, path: str, *, roles: tuple[str, ...] = (), **kwargs: Any
    ) -> httpx.Response:
        """One API request."""
        transport = httpx.ASGITransport(app=self.app(*roles))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.request(method, f"/api/v1/{path}", **kwargs)

    async def create(self, entity: str, **values: Any) -> dict[str, Any]:
        """Create a document that must be accepted."""
        response = await self.request("POST", f"resource/{entity}", json=values)
        assert response.status_code == 201, response.text
        return dict(response.json())

    async def patch(self, entity: str, document: dict[str, Any], **values: Any) -> httpx.Response:
        """Change a document as read."""
        return await self.request(
            "PATCH",
            f"resource/{entity}/{document['id']}",
            json={"version": document["version"], **values},
        )

    async def company(self, name: str = "Main", **values: Any) -> dict[str, Any]:
        """Create a company; the settings come with it."""
        return await self.create("core.Company", company_name=name, **values)

    async def settings(self, company: dict[str, Any]) -> dict[str, Any]:
        """The rate settings of a company as the API shows them."""
        document_id = await self.admin.fetchval(
            "SELECT id FROM exchange_rates.rate_settings WHERE tenant_id = $1 AND company = $2",
            self.tenant_id,
            UUID(company["id"]),
        )
        response = await self.request("GET", f"resource/{SETTINGS}/{document_id}")
        assert response.status_code == 200, response.text
        return dict(response.json())

    async def turn_on(self, company: dict[str, Any], **values: Any) -> dict[str, Any]:
        """Switch automatic rates on for a company."""
        response = await self.patch(SETTINGS, await self.settings(company), enabled=True, **values)
        assert response.status_code == 200, response.text
        return dict(response.json())

    def feed(self) -> RateFeed:
        """A feed without memory of earlier answers."""
        return RateFeed(make_sender=self.bank.sender)

    @property
    def worker(self) -> DetachedContext:
        """The context the worker gives the jobs."""
        return DetachedContext(tenant_id=self.tenant_id, event_id=None, engine_pool=self.pool)

    async def schedule(self, now: str) -> int:
        """Run the scheduled job as if the clock said ``now`` (UTC)."""
        return await fetch_due(self.worker, feed=self.feed(), now=utc(now))

    async def fetch_now(self, company: dict[str, Any], now: str, **values: Any) -> dict[str, Any]:
        """Ask for a fetch and let the worker do it; returns the log entry."""
        run = await self.create(FETCH, company=company["id"], **values)
        await fetch_for_person(self.worker, run["name"], feed=self.feed(), now=utc(now))
        response = await self.request("GET", f"resource/{FETCH}/{run['id']}")
        return dict(response.json())

    async def runs(self) -> list[asyncpg.Record]:
        """The fetch log, oldest first."""
        return list(
            await self.admin.fetch(
                "SELECT * FROM exchange_rates.rate_fetch WHERE tenant_id = $1 ORDER BY created_at",
                self.tenant_id,
            )
        )

    async def rates(self, source: str, target: str) -> dict[date, tuple[Decimal, str]]:
        """Stored rates of one pair: day to rate and source."""
        rows = await self.admin.fetch(
            "SELECT rate_date, rate, source FROM masterdata.currency_rate"
            " WHERE tenant_id = $1 AND from_currency = $2 AND to_currency = $3"
            " AND deleted_at IS NULL ORDER BY rate_date",
            self.tenant_id,
            self.currencies[source],
            self.currencies[target],
        )
        return {row["rate_date"]: (row["rate"], row["source"]) for row in rows}

    async def rate_document(self, source: str, target: str, day: str) -> dict[str, Any]:
        """One stored rate as the API shows it."""
        document_id = await self.admin.fetchval(
            "SELECT id FROM masterdata.currency_rate"
            " WHERE tenant_id = $1 AND from_currency = $2 AND to_currency = $3"
            " AND rate_date = $4 AND deleted_at IS NULL",
            self.tenant_id,
            self.currencies[source],
            self.currencies[target],
            date.fromisoformat(day),
        )
        response = await self.request("GET", f"resource/{RATE}/{document_id}")
        assert response.status_code == 200, response.text
        return dict(response.json())

    async def enter_rate(
        self, base: str, target: str, day: str, rate: str, **values: Any
    ) -> dict[str, Any]:
        """Enter a rate by hand."""
        return await self.create(
            RATE,
            from_currency=str(self.currencies[base]),
            to_currency=str(self.currencies[target]),
            rate_date=day,
            rate=rate,
            **values,
        )

    async def lookup(self, source: str, target: str, day: str) -> Decimal | None:
        """What a document dated ``day`` would use (masterdata's own lookup)."""
        from erp_core.services import get_service_registry

        service: Any = get_service_registry().get("masterdata.currency")
        quote: Decimal | None = await service.quote(
            self.admin,
            tenant_id=self.tenant_id,
            from_code=source,
            to_code=target,
            on_date=date.fromisoformat(day),
        )
        return quote

    async def origin(self, source: str, target: str, day: str) -> asyncpg.Record | None:
        """The origin of one automatic rate."""
        return await self.admin.fetchrow(
            "SELECT * FROM exchange_rates.fetched_rate WHERE tenant_id = $1"
            " AND from_currency = $2 AND to_currency = $3 AND rate_date = $4",
            self.tenant_id,
            self.currencies[source],
            self.currencies[target],
            date.fromisoformat(day),
        )

    async def delete(self, entity: str, document: dict[str, Any]) -> None:
        """Delete a document as read."""
        response = await self.request(
            "DELETE",
            f"resource/{entity}/{document['id']}",
            json={"version": document["version"]},
        )
        assert response.status_code == 204, response.text

    async def enable(self, module: str) -> None:
        """Enable another module for the tenant."""
        await self.admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state) VALUES ($1, $2, 'enabled')",
            self.tenant_id,
            module,
        )

    async def set_module(self, state: str) -> None:
        """Enable or disable the module for the tenant."""
        await self.admin.execute(
            "UPDATE meta.tenant_module SET state = $2"
            " WHERE tenant_id = $1 AND module = 'exchange_rates'",
            self.tenant_id,
            state,
        )
        clear_module_enabled_cache()
        invalidate_feature_cache()

    async def queued_jobs(self) -> list[dict[str, Any]]:
        """This tenant's messages waiting for the worker."""
        rows = await self.admin.fetch(
            "SELECT message FROM queue.q_default WHERE message->>'tenant_id' = $1 ORDER BY msg_id",
            str(self.tenant_id),
        )
        return [json.loads(row["message"]) for row in rows]


@asynccontextmanager
async def open_office(
    modules: tuple[str, ...] = MODULES, roles: tuple[str, ...] = ("Tenant Admin",)
) -> AsyncIterator[Office]:
    """Seed one tenant and remove every trace of it afterwards."""
    admin = await asyncpg.connect(admin_dsn())
    pool = await asyncpg.create_pool(admin_dsn(), min_size=1, max_size=4, statement_cache_size=0)
    tenant_id, user_id = uuid.uuid4(), uuid.uuid4()
    office = Office(admin, pool, tenant_id, user_id)
    try:
        await create_identity_user(admin, user_id, f"fx95-{user_id.hex}@test.example")
        await admin.execute(
            "INSERT INTO core.tenant (id, name, slug) VALUES ($1, 'Rates 95', $2)",
            tenant_id,
            f"fx95-{tenant_id.hex[:12]}",
        )
        await admin.execute(
            'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
        )
        for role in roles:
            role_id = uuid.uuid4()
            await admin.execute(
                "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, $3)",
                role_id,
                tenant_id,
                role,
            )
            await admin.execute(
                "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
                tenant_id,
                user_id,
                role_id,
            )
        for module in modules:
            await admin.execute(
                "INSERT INTO meta.tenant_module (tenant_id, module, state)"
                " VALUES ($1, $2, 'enabled')",
                tenant_id,
                module,
            )
        for code in (*CURRENCIES, "GBP"):
            office.currencies[code] = await admin.fetchval(
                "INSERT INTO masterdata.currency"
                " (tenant_id, name, code, currency_name, decimal_places, active)"
                " VALUES ($1, $2, $3, $3, 2, $4) RETURNING id",
                tenant_id,
                f"CURR-{code}",
                code,
                code != "GBP",
            )
        yield office
    finally:
        try:
            await _remove(admin, tenant_id, user_id)
        finally:
            clear_module_enabled_cache()
            invalidate_all_cached()
            invalidate_feature_cache()
            await close_pool()
            await pool.close()
            await admin.close()


async def _remove(admin: asyncpg.Connection, tenant_id: UUID, user_id: UUID) -> None:
    await admin.execute(
        "DELETE FROM queue.q_default WHERE message->>'tenant_id' = $1", str(tenant_id)
    )
    tables = await admin.fetch(
        "SELECT format('%I.%I', c.table_schema, c.table_name) AS name"
        " FROM information_schema.columns c"
        " JOIN information_schema.tables t USING (table_schema, table_name)"
        " WHERE c.column_name = 'tenant_id' AND t.table_type = 'BASE TABLE'"
        " AND c.table_schema NOT IN ('pg_catalog', 'information_schema')"
    )
    async with admin.transaction():
        # A scratch tenant goes wholesale: its ledger rows refuse row deletes.
        await admin.execute("SET LOCAL session_replication_role = 'replica'")
        for table in tables:
            await admin.execute(
                f"DELETE FROM {table['name']} WHERE tenant_id = $1",  # noqa: S608 catalogue names
                tenant_id,
            )
        await admin.execute('DELETE FROM core."user" WHERE id = $1', user_id)
        await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
    await delete_identity_user(admin, user_id)
