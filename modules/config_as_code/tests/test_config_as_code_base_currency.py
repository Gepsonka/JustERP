"""A configuration apply cannot change the base currency of posted books (issue #443).

Both operator paths run in a process of their own: the guard is a module's
write hook, so it holds only when the path registers the modules before it
writes. Neither the CLI nor a freshly started API server has done that for
some other reason.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import yaml
from erp_core.testing import create_identity_user, delete_identity_user

pytestmark = pytest.mark.db

_CLI = "from erp_cli.cli import app; app()"

#: One apply as the first request of a new API process.
_API = """
import asyncio, json, sys
import httpx
from erp_core.deps import RequestContext, get_request_context
from erp_core.testing import create_app

tenant_id, user_id, code = sys.argv[1:]
app = create_app()
app.dependency_overrides[get_request_context] = lambda: RequestContext(
    user_id=user_id, tenant_id=tenant_id, roles=("Tenant Admin",),
    platform_admin=False, principal_type="user", scopes=(),
)
item = {"entity": "invoicing.InvoiceSettings", "values": {"base_currency": code}}
document = {"format_version": 1, "kinds": {"settings": [item]}}

async def main():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post("/api/v1/config/apply?force=true", json=document)
    print(json.dumps({"status": response.status_code, "body": response.text}))

asyncio.run(main())
"""


def _run(dsn: str, *args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "DATABASE_URL": dsn, "NO_COLOR": "1", "COLUMNS": "200"}
    return subprocess.run(
        [sys.executable, "-c", *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )


class _Books:
    """One tenant with Accounting and Invoicing, seeded as the database stores it."""

    def __init__(self, dsn: str) -> None:
        self.dsn = dsn
        self.tenant_id = uuid.uuid4()
        self.user_id = uuid.uuid4()
        self.slug = f"cfgbase-{self.tenant_id.hex[:12]}"

    async def _execute(self, *statements: tuple[str, tuple[Any, ...]]) -> Any:
        connection = await asyncpg.connect(self.dsn)
        try:
            result = None
            for sql, args in statements:
                result = await connection.fetchval(sql, *args)
            return result
        finally:
            await connection.close()

    async def seed(self) -> None:
        await self._execute(
            (
                "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $2)",
                (self.tenant_id, self.slug),
            ),
            (
                (
                    "INSERT INTO meta.tenant_module (tenant_id, module, state)"
                    " SELECT $1, unnest(ARRAY['core','accounting','invoicing','config_as_code']),"
                    " 'enabled'"
                ),
                (self.tenant_id,),
            ),
            (
                (
                    "INSERT INTO invoicing.invoice_settings (tenant_id, name, base_currency)"
                    " VALUES ($1, 'invoicing.InvoiceSettings', 'HUF')"
                ),
                (self.tenant_id,),
            ),
        )

    async def add_admin(self) -> None:
        """The member the API request runs as."""
        role_id = uuid.uuid4()
        connection = await asyncpg.connect(self.dsn)
        try:
            await create_identity_user(connection, self.user_id, f"{self.slug}@test.example")
        finally:
            await connection.close()
        await self._execute(
            (
                'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)',
                (self.user_id, self.tenant_id),
            ),
            (
                "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, 'Tenant Admin')",
                (role_id, self.tenant_id),
            ),
            (
                "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
                (self.tenant_id, self.user_id, role_id),
            ),
        )

    async def post(self) -> None:
        """A ledger entry, as any earlier posting left one."""
        account: UUID = await self._execute(
            (
                (
                    "INSERT INTO accounting.account (tenant_id, name, account_code, account_name,"
                    " root_type, account_type) VALUES ($1, 'ACC-1', '1', 'Cash', 'Asset', 'none')"
                    " RETURNING id"
                ),
                (self.tenant_id,),
            )
        )
        await self._execute(
            (
                (
                    "INSERT INTO accounting.gl_entry (tenant_id, name, source_entity, source_id,"
                    " account, debit, credit, posting_date)"
                    " VALUES ($1, 'GL-1', 'accounting.JournalEntry', $2, $3, 10, 0, '2026-02-10')"
                ),
                (self.tenant_id, uuid.uuid4(), account),
            )
        )

    async def base_currency(self) -> str:
        return str(
            await self._execute(
                (
                    "SELECT base_currency FROM invoicing.invoice_settings WHERE tenant_id = $1",
                    (self.tenant_id,),
                )
            )
        )

    async def delete(self) -> None:
        await self._execute(
            *(
                (f"DELETE FROM {table} WHERE tenant_id = $1", (self.tenant_id,))  # noqa: S608
                for table in (
                    "accounting.gl_entry",
                    "accounting.account",
                    "invoicing.invoice_settings",
                    "events.outbox",
                    "core.user_role",
                    "core.role",
                    "meta.tenant_module",
                    "audit.change_log",
                )
            ),
            ('DELETE FROM core."user" WHERE id = $1', (self.user_id,)),
            ("DELETE FROM core.tenant WHERE id = $1", (self.tenant_id,)),
        )
        connection = await asyncpg.connect(self.dsn)
        try:
            await delete_identity_user(connection, self.user_id)
        finally:
            await connection.close()


@pytest.fixture
def books(admin_dsn: str) -> Iterator[_Books]:
    seeded = _Books(admin_dsn)
    asyncio.run(seeded.seed())
    try:
        yield seeded
    finally:
        asyncio.run(seeded.delete())


def _cli_apply(books: _Books, target: Path, code: str) -> subprocess.CompletedProcess[str]:
    exported = _run(
        books.dsn, _CLI, "config", "export", "--tenant", books.slug, "--dir", str(target)
    )
    assert exported.returncode == 0, exported.stdout + exported.stderr
    settings = target / "settings.yaml"
    items = yaml.safe_load(settings.read_text())
    for item in items:
        data = item.get("data", item)
        if data["entity"] == "invoicing.InvoiceSettings":
            data["values"]["base_currency"] = code
    settings.write_text(yaml.safe_dump(items, sort_keys=True))
    return _run(
        books.dsn,
        _CLI,
        "config",
        "apply",
        "--tenant",
        books.slug,
        "--dir",
        str(target),
        "--force",
    )


def test_the_cli_applies_a_change_only_before_posting(books: _Books, tmp_path: Path) -> None:
    free = _cli_apply(books, tmp_path / "free", "EUR")
    assert free.returncode == 0, free.stdout + free.stderr
    assert asyncio.run(books.base_currency()) == "EUR"
    asyncio.run(books.post())

    refused = _cli_apply(books, tmp_path / "refused", "USD")

    assert refused.returncode != 0, refused.stdout
    assert "cannot be changed from EUR" in " ".join(refused.stdout.split())
    assert asyncio.run(books.base_currency()) == "EUR"


def test_a_file_without_a_base_currency_applies_after_posting(
    books: _Books, tmp_path: Path
) -> None:
    """As exported before the first posting stored one."""
    asyncio.run(books.post())

    applied = _cli_apply(books, tmp_path, "")

    assert applied.returncode == 0, applied.stdout + applied.stderr
    assert asyncio.run(books.base_currency()) == "HUF"


def test_a_new_api_process_refuses_the_change(books: _Books) -> None:
    asyncio.run(books.add_admin())
    asyncio.run(books.post())

    result = _run(books.dsn, _API, str(books.tenant_id), str(books.user_id), "EUR")

    assert result.returncode == 0, result.stderr
    response = json.loads(result.stdout.strip().splitlines()[-1])
    assert response["status"] == 400, response
    assert "cannot be changed from HUF" in response["body"]
    assert asyncio.run(books.base_currency()) == "HUF"
