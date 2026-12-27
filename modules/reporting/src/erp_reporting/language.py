"""The language a person reads reports in."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from erp_core.i18n.registry import allowed_languages, negotiate_language, parse_accept_language

__all__ = ["reader_language"]


async def reader_language(
    connection: Any, *, tenant_id: UUID, user_id: UUID, accept_language: str | None = None
) -> str:
    """Their own choice, else the tenant's, else what the browser asks for (as on the screens)."""
    row = await connection.fetchrow(
        "SELECT m.language, t.default_language, t.allowed_languages FROM core.tenant t"
        " LEFT JOIN core.tenant_member m ON m.tenant_id = t.id AND m.user_id = $2"
        " WHERE t.id = $1",
        tenant_id,
        user_id,
    )
    if row is None:
        return negotiate_language(parse_accept_language(accept_language))
    chosen = [row["language"] or "", row["default_language"] or ""]
    return negotiate_language(
        [*chosen, *parse_accept_language(accept_language)],
        allowed=allowed_languages(row["allowed_languages"]),
    )
