"""What happens to the files of transfers: expiry and anonymization (issue #512).

The docs promise that a file is deleted after seven days. An anonymization
takes all of them at once, because a file about anything can show the person.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_core.modules.activation import EnablePlan
from erp_core.modules.lifecycle import apply_enable_plan
from erp_core.sdk import TenantConnection
from erp_import_export import module
from erp_import_export.jobs import delete_expired_files
from erp_import_export.service import forget_files
from fastapi import FastAPI
from test_import_export_access import _download, _export, _run, _uploaded
from test_import_export_transfer import (
    ADMIN_DSN,
    CSV_TWO_ROWS,
    EXPORT,
    IMPORT,
    _app_for,
    _close_engine_pool,  # noqa: F401 autouse fixture of the transfer suite
    _request,
    _upload,
    _widget_count,
    seed,  # noqa: F401 the transfer suite's fixture
)

pytestmark = pytest.mark.db


@pytest_asyncio.fixture
async def db() -> AsyncIterator[asyncpg.Connection]:
    connection = await asyncpg.connect(ADMIN_DSN)
    try:
        yield connection
    finally:
        await connection.close()


async def _clean_up(db: asyncpg.Connection, tenant_id: UUID) -> None:
    async with db.transaction():
        await delete_expired_files(
            SimpleNamespace(connection=TenantConnection(db, tenant_id), tenant_id=str(tenant_id))
        )


async def _content(db: asyncpg.Connection, job_id: str) -> list[Any]:
    """Everything on the row that came from a record or a file."""
    row = await db.fetchrow(
        "SELECT file_data, result_data, file_name, result_name, params::text, shown::text,"
        " summary::text FROM import_export.transfer_job WHERE id = $1",
        UUID(job_id),
    )
    assert row is not None
    return [value for value in row.values() if value not in (None, "{}")]


async def _status(app: FastAPI, base: str, job_id: str) -> tuple[str, bool]:
    response = await _request(app, "GET", f"{base}/{job_id}")
    assert response.status_code == 200, response.text
    return response.json()["status"], response.json()["available"]


async def test_expired_transfers_lose_their_files_and_content(
    seed: dict[str, Any],  # noqa: F811
    db: asyncpg.Connection,
) -> None:
    app, other = _app_for(seed["tenant_a"]), _app_for(seed["tenant_b"])
    old_export, new_export = await _export(app), await _export(app)
    old_upload, new_upload = await _uploaded(app), await _uploaded(app)
    foreign = await _export(other)
    await db.execute(
        "UPDATE import_export.transfer_job SET expires_at = now() - interval '1 minute'"
        " WHERE id = ANY($1::uuid[])",
        [UUID(item) for item in (old_export, old_upload, foreign)],
    )
    # Expired is over, also before the clean-up came by.
    late = await _run(app, old_upload)
    assert late.status_code == 400, late.text
    assert "upload it again" in late.json()["detail"]

    await _clean_up(db, seed["tenant_a"]["tenant_id"])
    for job_id, base in ((old_export, EXPORT), (old_upload, IMPORT)):
        assert await _content(db, job_id) == []
        assert await _status(app, base, job_id) == ("expired", False)
    assert (await _download(app, old_export)).status_code == 404
    assert (await _run(app, old_upload)).status_code == 400
    # Each run of the job is about one tenant, and about what expired.
    assert await _content(db, foreign) != []
    assert await _status(app, EXPORT, new_export) == ("done", True)
    assert (await _run(app, new_upload)).status_code == 200


async def test_an_anonymization_takes_every_file_of_the_tenant(
    seed: dict[str, Any],  # noqa: F811
    db: asyncpg.Connection,
) -> None:
    app, other = _app_for(seed["tenant_a"]), _app_for(seed["tenant_b"])
    export_id, upload_id, foreign = await _export(app), await _uploaded(app), await _export(other)
    tenant_id = seed["tenant_a"]["tenant_id"]
    async with db.transaction():
        await forget_files(TenantConnection(db, tenant_id), tenant_id=tenant_id)
    assert await _content(db, export_id) == await _content(db, upload_id) == []
    assert (await _download(app, export_id)).status_code == 404
    assert (await _run(app, upload_id)).status_code == 400
    assert await _widget_count(seed["tenant_a"]) == 0
    assert (await _download(other, foreign)).status_code == 200


async def _off_and_on(db: asyncpg.Connection, tenant_id: UUID) -> None:
    """Switch the module off and on again, as the module page does."""
    await db.execute(
        "INSERT INTO meta.tenant_module (tenant_id, module, state)"
        " VALUES ($1, 'import_export', 'disabled')"
        " ON CONFLICT (tenant_id, module) DO UPDATE SET state = 'disabled'",
        tenant_id,
    )
    await apply_enable_plan(
        db,
        tenant_id=tenant_id,
        plan=EnablePlan(to_enable=("import_export",), already_enabled=()),
        modules={"import_export": module},
    )


async def test_switching_the_module_on_again_brings_no_old_file_back(
    seed: dict[str, Any],  # noqa: F811
    db: asyncpg.Connection,
) -> None:
    """An anonymization can't take the files of a module that is off."""
    app = _app_for(seed["tenant_a"])
    export_id, upload_id = await _export(app), await _uploaded(app)
    await _off_and_on(db, seed["tenant_a"]["tenant_id"])
    assert await _content(db, export_id) == await _content(db, upload_id) == []
    assert (await _download(app, export_id)).status_code == 404


async def test_no_file_is_written_during_an_anonymization(
    seed: dict[str, Any],  # noqa: F811
    db: asyncpg.Connection,
) -> None:
    """It would show the old values and be missed; the person is told to try again."""
    app = _app_for(seed["tenant_a"])
    upload_id = await _uploaded(app)
    tenant_id = seed["tenant_a"]["tenant_id"]
    await _enable(db, tenant_id)
    async with db.transaction(), asyncio.timeout(30):
        await forget_files(TenantConnection(db, tenant_id), tenant_id=tenant_id)
        for refused in (
            await _upload(app, CSV_TWO_ROWS, "w.csv"),
            await _request(app, "POST", EXPORT, json={}),
            await _run(app, upload_id),
        ):
            assert refused.status_code == 409, refused.text
            assert refused.json()["details"]["reason"] == "anonymizing"
    assert (await _request(app, "POST", EXPORT, json={})).status_code == 201


async def _enable(db: asyncpg.Connection, tenant_id: UUID) -> None:
    """The row that says the tenant has the module, which files and erasure lock."""
    await db.execute(
        "INSERT INTO meta.tenant_module (tenant_id, module, state)"
        " VALUES ($1, 'import_export', 'enabled') ON CONFLICT DO NOTHING",
        tenant_id,
    )
