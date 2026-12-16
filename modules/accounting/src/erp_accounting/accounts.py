"""The ``accounting.accounts`` service: chart-of-accounts lookups for other modules.

Invoicing and payments pick and validate the accounts their vouchers post
to (``ARCHITECTURE.md`` §9.12): they ask this service instead of querying
``accounting.account`` and ``accounting.gl_entry`` themselves, so the
chart's physical layout stays Accounting's own.

It is an **internal** service: it answers posting questions (is this a
live, enabled leaf; which leaf is the fallback for a role; which account
did a voucher's party leg hit) and never returns records to a user, so
record rules and field permissions do not apply. A screen that lists
accounts reads them through the document API with the caller's
permissions instead.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Final
from uuid import UUID

if TYPE_CHECKING:
    import asyncpg

__all__ = ["ACCOUNTS_SERVICE", "AccountInfo", "AccountsService", "PartyPosting"]

#: Service (and feature) name other modules ask the registry for.
ACCOUNTS_SERVICE: Final = "accounting.accounts"


@dataclass(frozen=True, slots=True)
class AccountInfo:
    """What a posting caller needs to know about one live (not deleted) account."""

    id: UUID
    account_code: str | None
    is_group: bool
    disabled: bool
    currency: str | None
    account_type: str | None
    root_type: str | None
    is_system: bool


@dataclass(frozen=True, slots=True)
class PartyPosting:
    """The party leg a voucher posted: its account and base debit/credit."""

    account: UUID
    debit: Decimal
    credit: Decimal


def _text(value: object) -> str | None:
    return str(value) if value is not None else None


class AccountsService:
    """Registry service behind ``accounting.accounts`` (internal, see the module doc)."""

    async def accounts(
        self, connection: asyncpg.Connection, *, tenant_id: UUID, ids: Iterable[UUID]
    ) -> dict[UUID, AccountInfo]:
        """The live accounts among ``ids``, in one query (unknown or deleted ids are absent)."""
        wanted = sorted({UUID(str(account_id)) for account_id in ids})
        if not wanted:
            return {}
        rows = await connection.fetch(
            "SELECT id, account_code, is_group, disabled, currency, account_type, root_type,"
            " is_system FROM accounting.account"
            " WHERE tenant_id = $1 AND id = ANY($2::uuid[]) AND deleted_at IS NULL",
            tenant_id,
            wanted,
        )
        found: dict[UUID, AccountInfo] = {}
        for row in rows:
            currency = str(row["currency"]).strip().upper() if row["currency"] else None
            account_id = UUID(str(row["id"]))
            found[account_id] = AccountInfo(
                id=account_id,
                account_code=_text(row["account_code"]),
                is_group=bool(row["is_group"]),
                disabled=bool(row["disabled"]),
                currency=currency,
                account_type=_text(row["account_type"]),
                root_type=_text(row["root_type"]),
                is_system=bool(row["is_system"]),
            )
        return found

    async def first_leaf(
        self,
        connection: asyncpg.Connection,
        *,
        tenant_id: UUID,
        account_type: str | None = None,
        root_type: str | None = None,
        currency: str | None = None,
        account_code: str | None = None,
        system_only: bool = False,
    ) -> UUID | None:
        """The first live, enabled leaf matching every given criterion, by account code.

        ``currency`` admits accounts kept in that currency or in none;
        ``system_only`` restricts to the chart's seeded system accounts.
        """
        account_id = await connection.fetchval(
            "SELECT id FROM accounting.account"
            " WHERE tenant_id = $1 AND deleted_at IS NULL AND NOT is_group AND NOT disabled"
            " AND ($2::text IS NULL OR account_type = $2)"
            " AND ($3::text IS NULL OR root_type = $3)"
            " AND ($4::text IS NULL OR account_code = $4)"
            " AND ($5::text IS NULL OR currency IS NULL OR upper(currency) = upper($5))"
            " AND (NOT $6::boolean OR is_system)"
            " ORDER BY account_code, id LIMIT 1",
            tenant_id,
            account_type,
            root_type,
            account_code,
            currency,
            system_only,
        )
        return UUID(str(account_id)) if account_id is not None else None

    async def party_posting(
        self,
        connection: asyncpg.Connection,
        *,
        tenant_id: UUID,
        source_entity: str,
        source_id: UUID,
    ) -> PartyPosting | None:
        """The first non-reversal ledger row with a party that ``source_id`` posted."""
        row = await connection.fetchrow(
            "SELECT account, debit, credit FROM accounting.gl_entry"
            " WHERE tenant_id = $1 AND source_entity = $2 AND source_id = $3"
            " AND is_reversal = false AND party_type IS NOT NULL"
            " ORDER BY created_at, id LIMIT 1",
            tenant_id,
            source_entity,
            source_id,
        )
        if row is None:
            return None
        return PartyPosting(
            account=UUID(str(row["account"])),
            debit=Decimal(row["debit"]),
            credit=Decimal(row["credit"]),
        )
