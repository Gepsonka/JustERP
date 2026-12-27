"""Who sees a report run, and who may have its file (issues #53, #492)."""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.sdk import EngineHandle
from erp_core.storage import require_stored, s3_settings_from_env

from erp_reporting import access, service
from erp_reporting.exports import CONTENT_TYPES, download_url_for_run

__all__ = ["available", "download_link", "visible_run"]

#: The role that may see the runs of others and download their files.
_TENANT_ADMIN_ROLE: Final = "Tenant Admin"


def _unknown(run_id: UUID) -> errors.NotFound:
    return errors.NotFound(
        f"Unknown report run {run_id}", code="not_found", params={"run": str(run_id)}
    )


async def visible_run(
    engine: EngineHandle, run_id: UUID, *, own_only: bool = False
) -> dict[str, Any]:
    """The caller's own run (any run for a Tenant Admin, unless ``own_only``), else 404.

    Never 403: which runs others have is nobody's business.
    """
    row = await engine.tx.connection.fetchrow(
        "SELECT r.*, coalesce(c.params, '{}') AS params,"
        " coalesce(c.definition, '{}') AS definition, coalesce(c.shown, '{}') AS shown, c.failure"
        " FROM reporting.report_run r LEFT JOIN reporting.run_content c"
        " ON c.tenant_id = r.tenant_id AND c.run_id = r.id WHERE r.id = $1 AND r.tenant_id = $2",
        run_id,
        engine.tenant_id,
    )
    if row is None or (
        row["requested_by"] != engine.user_id
        and (own_only or _TENANT_ADMIN_ROLE not in engine.roles)
    ):
        raise _unknown(run_id)
    return {**dict(row), "expired": service.run_expired(dict(row))}


async def available(engine: EngineHandle, row: dict[str, Any]) -> bool:
    """Whether the run has a finished file that the caller may still have."""
    return (
        not row["expired"]
        and row["status"] == "done"
        and bool(row["result_key"])
        and await access.may_still_see(engine, row)
    )


async def download_link(engine: EngineHandle, run_id: UUID, *, own_only: bool = False) -> str:
    """The short-lived link to a finished file the caller may have, else 404."""
    row = await visible_run(engine, run_id, own_only=own_only)
    if not await available(engine, row):
        raise _unknown(run_id)
    filename, content_type = CONTENT_TYPES[str(row["format"])]
    settings = s3_settings_from_env()
    await require_stored(settings, str(row["result_key"]))
    return download_url_for_run(
        settings,
        str(row["result_key"]),
        filename=filename,
        content_type=content_type,
    )
