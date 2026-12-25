"""``erp metadata workflow-states`` against the shared local DB (issue #410)."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Awaitable, Callable, Iterator
from typing import Any

import asyncpg
import pytest
from erp_cli.cli import app
from typer.testing import CliRunner

pytestmark = pytest.mark.db

ENTITY = "core.Company"
WORKFLOW: dict[str, Any] = {
    "workflow": "Company approval",
    "states": [
        {"name": "New", "docstatus": 0},
        {"name": "Approved", "docstatus": 1},
        {"name": "Closed", "docstatus": 2},
    ],
    "transitions": [
        {"name": "Approve", "from": "New", "to": "Approved", "roles": ["Boss"]},
        {"name": "Close", "from": "Approved", "to": "Closed", "roles": ["Boss"]},
    ],
}
#: Name, docstatus and workflow_state of every seeded document.
AGREEING = [("ok-1", 0, "New"), ("ok-2", 0, None), ("ok-3", 1, "Approved"), ("ok-4", 2, "Closed")]
DISAGREEING = [("bad-1", 1, "New"), ("bad-2", 0, "Gone"), ("bad-3", 1, None), ("bad-4", 2, None)]


@pytest.fixture
def tenant(admin_dsn: str, installed: list[str]) -> Iterator[str]:
    """A tenant with a workflow on companies and one company per case; its slug."""
    slug = f"wfstate-{uuid.uuid4().hex[:10]}"

    def run(work: Callable[[asyncpg.Connection], Awaitable[None]]) -> None:
        async def connected() -> None:
            connection = await asyncpg.connect(admin_dsn)
            try:
                await work(connection)
            finally:
                await connection.close()

        asyncio.run(connected())

    async def seed(connection: asyncpg.Connection) -> None:
        tenant_id = await connection.fetchval(
            "INSERT INTO core.tenant (name, slug) VALUES ($1, $1) RETURNING id", slug
        )
        await connection.execute(
            "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
            " VALUES ($1, $2, 'workflow', $3::jsonb)",
            tenant_id,
            ENTITY,
            json.dumps(WORKFLOW),
        )
        await connection.executemany(
            "INSERT INTO core.company (tenant_id, name, company_name, docstatus, workflow_state)"
            " VALUES ($1, $2, $2, $3, $4)",
            [(tenant_id, *case) for case in (*AGREEING, *DISAGREEING)],
        )

    async def clear(connection: asyncpg.Connection) -> None:
        tenant_id = await connection.fetchval("SELECT id FROM core.tenant WHERE slug = $1", slug)
        for table in ("core.company", "meta.customization"):
            statement = f"DELETE FROM {table} WHERE tenant_id = $1"  # noqa: S608 a fixed list
            await connection.execute(statement, tenant_id)
        await connection.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)

    run(seed)
    try:
        yield slug
    finally:
        run(clear)


def test_only_disagreeing_documents_are_listed(
    runner: CliRunner, cli_env: dict[str, str], tenant: str
) -> None:
    result = runner.invoke(app, ["metadata", "workflow-states", "--tenant", tenant], env=cli_env)
    assert result.exit_code == 1, result.output
    lines = [line for line in result.output.splitlines() if line.startswith(tenant)]
    assert [line.split()[2] for line in lines] == ["bad-1", "bad-2", "bad-3", "bad-4"]
    assert "docstatus 1 with state 'New'" in lines[0]
    assert "docstatus 2 with no state" in lines[3]
    assert "4 document(s) disagree" in result.output


def test_an_unknown_tenant_is_an_error(runner: CliRunner, cli_env: dict[str, str]) -> None:
    result = runner.invoke(
        app, ["metadata", "workflow-states", "--tenant", "no-such-tenant"], env=cli_env
    )
    assert result.exit_code == 2, result.output
