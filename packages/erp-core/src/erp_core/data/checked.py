"""The connection class of every connection the product opens (issue #418).

A failed statement aborts its transaction, and Postgres then answers the
``COMMIT`` with ``ROLLBACK`` instead of an error. asyncpg does not look at
that answer, so code that swallowed the error would report work as saved
that is gone. :class:`CheckedConnection` looks, for every way to commit:
``async with connection.transaction()``, a manual ``commit()`` and plain SQL.

Pass it to asyncpg wherever a connection is opened:
``asyncpg.connect(url, connection_class=CheckedConnection)`` and the same for
``create_pool``. ``packages/erp-core/tests/test_checked_connection.py`` fails
for a call without it.
"""

from __future__ import annotations

from typing import Any, override

import asyncpg

__all__ = ["CheckedConnection", "TransactionRolledBackError"]


class TransactionRolledBackError(Exception):
    """A ``COMMIT`` rolled back, because an earlier statement had failed.

    The code that ran the failed statement caught its error and carried on.
    It must let the error through, or run the statement in a savepoint
    (``async with connection.transaction():``) when a failure is expected.
    """

    def __init__(self) -> None:
        super().__init__(
            "nothing was saved: a statement of this transaction failed and its error was"
            " swallowed; let it through, or run the statement in a savepoint"
        )


class CheckedConnection(asyncpg.Connection):  # type: ignore[misc]  # asyncpg ships no type stubs
    """An asyncpg connection whose ``COMMIT`` raises when Postgres rolled back."""

    __slots__ = ()

    @override
    async def execute(self, query: str, *args: Any, timeout: float | None = None) -> str:
        """Run ``query``; raise :class:`TransactionRolledBackError` for a rolled-back commit."""
        status: str = await super().execute(query, *args, timeout=timeout)
        if status == "ROLLBACK" and query.lstrip()[:6].upper() == "COMMIT":
            raise TransactionRolledBackError
        return status
