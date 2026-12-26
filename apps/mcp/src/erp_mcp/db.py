"""Database-backed status queries (read-only)."""

from __future__ import annotations

import asyncpg
from erp_core.db import CheckedConnection


async def get_install_status(database_url: str, module: str) -> list[str]:
    """Return applied migration filenames for a module (empty if never installed)."""
    conn = await asyncpg.connect(database_url, connection_class=CheckedConnection)
    try:
        table_exists = await conn.fetchval(
            """
            select exists (
              select 1 from information_schema.tables
              where table_schema = 'meta' and table_name = 'module_migrations'
            )
            """
        )
        if not table_exists:
            return []
        rows = await conn.fetch(
            "select filename from meta.module_migrations where module = $1 order by filename",
            module,
        )
        return [str(r["filename"]) for r in rows]
    finally:
        await conn.close()
