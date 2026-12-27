# ruff: noqa: F811 - fixtures of other suites come in as arguments
"""List exports on the page "My files", and jobs asked for twice (issue #524)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import asyncpg
import pytest
from erp_core.i18n import module_translate
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.sdk import TenantConnection
from erp_import_export import service, tables
from test_import_export_access import (
    _add_widget,
    _cells,
    _export,
    _run,
    _set_right,
    _uploaded,
    catalog,  # noqa: F401 a fixture
)
from test_import_export_transfer import (
    IMPORT,
    WIDGET,
    _app_for,
    _close_engine_pool,  # noqa: F401 autouse fixture of the transfer suite
    _request,
    _widget_count,
    seed,  # noqa: F401 the transfer suite's fixture
)

pytestmark = pytest.mark.db

MY_FILES = "/api/v1/my-files"


async def _files(app: Any, **headers: str) -> list[dict[str, Any]]:
    answer = await _request(app, "GET", MY_FILES, headers=headers)
    assert answer.status_code == 200, answer.text
    assert answer.json()["incomplete"] is False
    return list(answer.json()["items"])


async def test_a_person_finds_their_exports_and_makes_one_again(
    seed: dict[str, Any],
    catalog: asyncpg.Connection,
) -> None:
    admin = _app_for(seed["tenant_a"])
    seller = _app_for(seed["viewer"], roles=("Sales Manager",))
    await _set_right(catalog, "Sales Manager", "export", True)
    await _add_widget(admin, "Acme")
    await _uploaded(admin)  # An import is no file to fetch.
    theirs = await _export(admin)
    job_id = await _export(seller, columns=["widget_name"], order_by="widget_name")

    [file] = await _files(seller)
    assert (file["module"], file["id"], file["state"]) == ("import_export", job_id, "ready")
    assert (file["kind"], file["record_type"], file["format"]) == ("List export", "Widget", "csv")
    kept = datetime.fromisoformat(file["available_until"]) - datetime.fromisoformat(file["made_at"])
    assert timedelta(days=6, hours=23) < kept <= timedelta(days=7, minutes=1)
    [hungarian] = await _files(seller, **{"accept-language": "hu"})
    assert hungarian["kind"] == "Listaexport"
    assert [item["id"] for item in await _files(admin)] == [theirs]

    base = f"{MY_FILES}/import_export"
    download = await _request(seller, "GET", f"{base}/{job_id}/download")
    assert _cells(download) == [{"widget_name": "Acme"}]
    assert (await _request(seller, "GET", f"{base}/{theirs}/download")).status_code == 404
    assert (await _request(seller, "POST", f"{base}/{theirs}/repeat")).status_code == 404
    # The job routes let an administrator in; the page is one's own files only.
    assert (await _request(admin, "GET", f"{base}/{job_id}/download")).status_code == 404
    assert (await _request(admin, "POST", f"{base}/{job_id}/repeat")).status_code == 404

    await _add_widget(admin, "Beta")
    assert (await _request(seller, "POST", f"{base}/{job_id}/repeat")).status_code == 204
    again = (await _files(seller))[0]
    assert again["id"] != job_id
    renewed = await _request(seller, "GET", f"{base}/{again['id']}/download")
    assert _cells(renewed) == [{"widget_name": "Acme"}, {"widget_name": "Beta"}]

    await _set_right(catalog, "Sales Manager", "export", False)
    assert (await _request(seller, "GET", f"{base}/{job_id}/download")).status_code == 404
    assert (await _request(seller, "POST", f"{base}/{job_id}/repeat")).status_code == 403


async def test_a_cut_off_export_says_so_on_the_page(
    seed: dict[str, Any], catalog: asyncpg.Connection
) -> None:
    app = _app_for(seed["tenant_a"])
    for name in ("Acme", "Beta"):
        await _add_widget(app, name)
    await _export(app)
    await _export(app, limit=1)
    cut, whole = await _files(app)
    assert whole["note"] is None
    assert cut["note"] == module_translate("import_export", "import_export.export.truncated")


async def test_an_expired_export_stays_on_the_page_without_its_file(
    seed: dict[str, Any],
    catalog: asyncpg.Connection,
) -> None:
    app = _app_for(seed["tenant_a"])
    job_id = await _export(app)
    base = f"{MY_FILES}/import_export/{job_id}"
    await catalog.execute(
        "UPDATE import_export.transfer_job SET expires_at = now() WHERE id = $1", UUID(job_id)
    )
    [file] = await _files(app)
    assert file["state"] == "expired"
    assert (await _request(app, "GET", f"{base}/download")).status_code == 404
    await tables.forget_jobs(
        TenantConnection(catalog, seed["tenant_a"]["tenant_id"]),
        tenant_id=seed["tenant_a"]["tenant_id"],
        overdue_only=True,
    )
    [file] = await _files(app)
    assert (file["state"], file["repeatable"], file["format"]) == ("expired", False, None)
    assert (await _request(app, "POST", f"{base}/repeat")).status_code == 404


async def test_an_export_that_an_anonymization_took_is_gone_and_no_error(
    seed: dict[str, Any],
    catalog: asyncpg.Connection,
) -> None:
    app = _app_for(seed["tenant_a"])
    job_id = await _export(app)
    tenant_id = seed["tenant_a"]["tenant_id"]
    async with catalog.transaction():
        await service.forget_files(TenantConnection(catalog, tenant_id), tenant_id=tenant_id)
    [file] = await _files(app)
    assert (file["state"], file["problem"], file["repeatable"]) == ("expired", None, False)
    base = f"{MY_FILES}/import_export/{job_id}"
    assert (await _request(app, "GET", f"{base}/download")).status_code == 404


async def test_a_job_is_only_found_under_its_record_type(
    seed: dict[str, Any],
) -> None:
    app = _app_for(seed["tenant_a"])
    upload, export = await _uploaded(app), await _export(app)
    for kind, job_id, rest in (
        ("import", upload, ""),
        ("export", export, ""),
        ("export", export, "/download"),
    ):
        base = f"/api/v1/import_export/{kind}"
        right = await _request(app, "GET", f"{base}/{WIDGET}/{job_id}{rest}")
        assert right.status_code == 200, right.text
        for other in ("core.Company", "no.Such"):
            wrong = await _request(app, "GET", f"{base}/{other}/{job_id}{rest}")
            assert wrong.status_code == 404, wrong.text
    body = {"column_mapping": {"Widget name": "widget_name"}}
    ran = await _request(
        app, "POST", f"/api/v1/import_export/import/core.Company/{upload}/run", json=body
    )
    assert ran.status_code == 404, ran.text
    assert await _widget_count(seed["tenant_a"]) == 0
    failed = await _run(app, upload, column_mapping={"Widget name": "email", "Email": "email"})
    assert failed.json()["has_error_report"] is True
    wrong = await _request(app, "GET", f"{IMPORT.replace(WIDGET, 'core.Company')}/{upload}/errors")
    assert wrong.status_code == 404


async def test_an_import_runs_once_when_it_is_asked_for_twice(
    seed: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _app_for(seed["tenant_a"])
    job_id = await _uploaded(app)
    inside, go_on = asyncio.Event(), asyncio.Event()
    apply_row = service._apply_row

    async def _slow(*args: Any, **kwargs: Any) -> str:
        inside.set()
        await go_on.wait()
        return await apply_row(*args, **kwargs)

    monkeypatch.setattr(service, "_apply_row", _slow)
    first = asyncio.create_task(_run(app, job_id))
    try:
        await asyncio.wait_for(inside.wait(), 30)
        # Answered at once, not when the other one is through.
        second = await asyncio.wait_for(_run(app, job_id), 30)
        assert second.status_code == 409, second.text
        assert second.json()["detail"] == "This import is already running."
    finally:
        go_on.set()
    assert (await first).status_code == 200
    third = await _run(app, job_id)
    assert third.status_code == 400
    assert "already ran" in third.json()["detail"]
    assert await _widget_count(seed["tenant_a"]) == 2
    invalidate_all_cached()
