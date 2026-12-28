"""Look at the SQL the engine really sends, and at the plan Postgres has for it (issue #481).

A copy of a query in a test or a benchmark keeps passing when the engine's own
query changes. :func:`logged_queries` records what a connection runs::

    async with logged_queries(tx.connection) as queries:
        await list_documents(engine, "crm.Customer")
    page = next(query for query in queries if "ORDER BY" in query.sql)
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

__all__ = ["LoggedQuery", "index_plan", "logged_queries"]


@dataclass(frozen=True, slots=True)
class LoggedQuery:
    """One statement as it was sent, with its bound values."""

    sql: str
    args: tuple[Any, ...]


@asynccontextmanager
async def logged_queries(connection: Any) -> AsyncIterator[list[LoggedQuery]]:
    """The statements ``connection`` runs inside the block, complete when it ends."""
    queries: list[LoggedQuery] = []
    with connection.query_logger(lambda q: queries.append(LoggedQuery(q.query, tuple(q.args)))):
        yield queries
        # asyncpg calls the logger in the next round of the event loop.
        await asyncio.sleep(0)


async def index_plan(connection: Any, query: LoggedQuery) -> list[dict[str, Any]]:
    """The steps of the plan Postgres uses when an index can give the rows in order.

    Reading a whole table and sorting are made so expensive that they stay in
    the plan only if there is no other way. Whether the plan sorts therefore does
    not depend on how many rows there are or on statistics.

    Which index it reads can depend on them. If several give the order, Postgres
    takes the cheapest, and that changes with their sizes, also with what deleted
    rows left in them. To ask about one index, first drop the others that give
    the order, in a savepoint (issue #606). Needs a transaction.
    """
    for method in ("seqscan", "bitmapscan", "sort"):
        await connection.execute(f"SET LOCAL enable_{method} = off")
    plan = json.loads(await connection.fetchval(f"EXPLAIN (FORMAT JSON) {query.sql}", *query.args))
    return list(_steps(plan[0]["Plan"]))


def _steps(node: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield node
    for child in node.get("Plans", []):
        yield from _steps(child)
