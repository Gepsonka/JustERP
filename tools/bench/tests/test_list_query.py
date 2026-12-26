"""The benchmark explains the query the engine sends, not a copy of it (issue #481).

The copy it once had sorted without ``NULLS LAST``, so the report showed an
index in use that no real list used. The database is stubbed.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from types import SimpleNamespace
from typing import Any

import pytest
from erp_bench import bench

TENANT = uuid.uuid4()
ENGINE_SQL = "SELECT 1 FROM anything ORDER BY whatever_the_engine_says LIMIT $2"


class _Connection:
    """Records what is explained, and reports to query loggers like asyncpg."""

    def __init__(self) -> None:
        self.fetched: list[tuple[str, tuple[Any, ...]]] = []
        self._log: Callable[[Any], None] | None = None

    @contextmanager
    def query_logger(self, callback: Callable[[Any], None]) -> Iterator[None]:
        self._log = callback
        yield

    async def fetch(self, sql: str, *args: Any) -> list[tuple[str]]:
        self.fetched.append((sql, args))
        if self._log is not None:
            self._log(SimpleNamespace(query=sql, args=args))
        return [("plan",)]


async def test_the_explained_query_is_the_engines(monkeypatch: pytest.MonkeyPatch) -> None:
    engine_connection, admin = _Connection(), _Connection()

    @asynccontextmanager
    async def transaction(**_: Any) -> AsyncIterator[Any]:
        yield SimpleNamespace(connection=engine_connection)

    async def list_documents(engine: Any, entity: str, **params: Any) -> None:
        assert (entity, params["order_by"], params["filters"]) == (
            "crm.Customer",
            "email",
            '{"field": "status"}',
        )
        await engine.tx.connection.fetch("SELECT something_else")
        await engine.tx.connection.fetch(ENGINE_SQL, TENANT, params["limit"] + 1)

    monkeypatch.setattr(bench, "engine_transaction_for_job", transaction)
    monkeypatch.setattr(bench, "list_documents", list_documents)

    params = {"limit": 20, "order_by": "email", "filters": {"field": "status"}}
    plan = await bench.explain_list(admin, TENANT, params)  # type: ignore[arg-type]

    assert plan == "plan"
    assert admin.fetched == [(f"EXPLAIN (ANALYZE, BUFFERS) {ENGINE_SQL}", (TENANT, 21))]
