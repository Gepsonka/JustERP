# ruff: noqa: F811 - fixtures of other suites come in as arguments
"""Report files on the page "My files" (issue #524)."""

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import asyncpg
import pytest
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.sdk import TenantConnection
from erp_core.storage import S3Settings
from erp_reporting import exports, runs, service
from fastapi import FastAPI
from reporting_helpers import WIDGET, app_for, make_widget
from test_reporting_files import (
    Storage,
    _clean_up,
    db,  # noqa: F401 a fixture
    storage,  # noqa: F401 a fixture
)
from test_reporting_runs import RUNS, _create_saved_report, _definition, _request, _run_handler

pytestmark = pytest.mark.db

MY_FILES = "/api/v1/my-files"


def _app(member: dict[str, Any], roles: tuple[str, ...] = ("Tenant Admin",)) -> FastAPI:
    """The API with every module registered, as it starts."""
    return app_for(member, roles=roles)


async def _enable(db: asyncpg.Connection, tenant_id: UUID) -> None:
    await db.execute(
        "INSERT INTO meta.tenant_module (tenant_id, module, state)"
        " VALUES ($1, 'reporting', 'enabled') ON CONFLICT DO NOTHING",
        tenant_id,
    )


async def _files(app: FastAPI) -> list[dict[str, Any]]:
    answer = await _request(app, "GET", MY_FILES)
    assert answer.status_code == 200, answer.text
    assert answer.json()["incomplete"] is False
    return list(answer.json()["items"])


async def _order(app: FastAPI, **order: Any) -> UUID:
    ordered = await _request(app, "POST", RUNS, {"kind": "export", "format": "xlsx", **order})
    assert ordered.status_code == 202, ordered.text
    return UUID(ordered.json()["run_id"])


async def test_a_person_finds_their_reports_and_makes_one_again(
    seed: dict[str, Any], db: asyncpg.Connection, storage: Storage
) -> None:
    member, tenant_id = seed["tenant_a"], seed["tenant_a"]["tenant_id"]
    await _enable(db, tenant_id)
    await make_widget(db, tenant_id, "Acme")
    app, viewer = _app(member), _app(seed["seller"], ("Sales Manager",))
    report_id = await _create_saved_report(
        app,
        {
            "title": "All widgets",
            "kind": "builder",
            "entity_key": WIDGET,
            "definition": _definition(),
            "allowed_roles": [],
        },
    )
    saved = await _order(app, report_id=str(report_id))
    ad_hoc = await _order(app, entity_key=WIDGET, definition=_definition())
    assert (await _run_handler(db, tenant_id, saved))[0]["status"] == "done"

    waiting, ready = await _files(app)
    assert (waiting["id"], waiting["state"], waiting["name"]) == (str(ad_hoc), "waiting", None)
    assert (ready["id"], ready["state"], ready["name"]) == (str(saved), "ready", "All widgets")
    assert (ready["kind"], ready["record_type"], ready["format"]) == ("Report", "Widget", "xlsx")
    assert (ready["repeatable"], waiting["repeatable"]) == (True, False)
    assert await _files(viewer) == []
    base = f"{MY_FILES}/reporting"
    for path in (f"{base}/{saved}/download", f"{base}/{ad_hoc}/download"):
        assert (await _request(viewer, "GET", path)).status_code == 404
    assert (await _request(app, "GET", f"{base}/{ad_hoc}/download")).status_code == 404

    # The new one is written in the language the person reads now.
    await db.execute("UPDATE core.tenant SET default_language = 'hu' WHERE id = $1", tenant_id)
    assert (await _request(app, "POST", f"{base}/{saved}/repeat")).status_code == 204
    again = (await _files(app))[0]
    assert (again["kind"], again["state"], again["name"]) == ("Jelentés", "waiting", "All widgets")
    language = "SELECT language FROM reporting.report_run WHERE id = $1"
    assert await db.fetchval(language, UUID(again["id"])) == "hu"
    assert (await _run_handler(db, tenant_id, UUID(again["id"])))[0]["status"] == "done"


async def test_a_report_file_goes_with_the_right_to_export(
    seed: dict[str, Any], db: asyncpg.Connection, storage: Storage, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant_id = seed["tenant_a"]["tenant_id"]
    await _enable(db, tenant_id)
    settings = S3Settings(
        endpoint_url="http://s3.example", region="x", bucket="b", access_key="k", secret_key="s"
    )
    monkeypatch.setattr(runs, "s3_settings_from_env", lambda: settings)
    monkeypatch.setattr(exports, "get_s3_client", _get_real_client)
    app = _app(seed["tenant_a"])
    run_id = await _order(app, entity_key=WIDGET, definition=_definition())
    await _run_handler(db, tenant_id, run_id)
    base = f"{MY_FILES}/reporting/{run_id}"
    download = await _request(app, "GET", f"{base}/download")
    assert download.status_code == 200, download.text
    link = parse_qs(urlsplit(download.json()["url"]).query)
    # The rights are checked when it is fetched, so the link works for minutes.
    assert link["X-Amz-Expires"] == ["300"]

    revoke = "UPDATE meta.permission SET can_export = $1 WHERE entity_key = $2"
    await db.execute(revoke, False, WIDGET)
    invalidate_all_cached()
    try:
        assert (await _request(app, "GET", f"{base}/download")).status_code == 404
        assert (await _request(app, "POST", f"{base}/repeat")).status_code == 403
        failed = await _files(app)
        assert failed[0]["state"] == "ready"  # It is there, but closed to them now.
    finally:
        await db.execute(revoke, True, WIDGET)
        invalidate_all_cached()


async def test_a_report_that_an_anonymization_took_is_gone_and_no_error(
    seed: dict[str, Any], db: asyncpg.Connection, storage: Storage
) -> None:
    tenant_id = seed["tenant_a"]["tenant_id"]
    await _enable(db, tenant_id)
    app = _app(seed["tenant_a"])
    done = await _order(app, entity_key=WIDGET, definition=_definition())
    assert (await _run_handler(db, tenant_id, done))[0]["status"] == "done"
    waiting = await _order(app, entity_key=WIDGET, definition=_definition())
    async with db.transaction():
        await service.forget_files(TenantConnection(db, tenant_id), tenant_id=tenant_id)
    files = await _files(app)
    assert {file["id"] for file in files} == {str(done), str(waiting)}
    for file in files:
        assert (file["state"], file["problem"], file["repeatable"]) == ("expired", None, False)
        answer = await _request(app, "GET", f"{MY_FILES}/reporting/{file['id']}/download")
        assert answer.status_code == 404


async def test_an_expired_or_failed_report_says_so(
    seed: dict[str, Any], db: asyncpg.Connection, storage: Storage, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant_id = seed["tenant_a"]["tenant_id"]
    await _enable(db, tenant_id)
    app = _app(seed["tenant_a"])
    old = await _order(app, entity_key=WIDGET, definition=_definition())
    await db.execute("UPDATE reporting.report_run SET expires_at = now() WHERE id = $1", old)
    assert (await _files(app))[0]["state"] == "expired"
    await _clean_up(db, tenant_id)
    [file] = await _files(app)
    assert (file["state"], file["repeatable"]) == ("expired", False)
    again = await _request(app, "POST", f"{MY_FILES}/reporting/{old}/repeat")
    assert again.status_code == 404

    await db.execute(
        "UPDATE reporting.report_run SET status = 'failed', expires_at = now() + interval '1 day'"
        " WHERE id = $1",
        old,
    )
    [file] = await _files(app)
    assert file["state"] == "failed"
    assert file["problem"].startswith("The report could not be made.")


def _get_real_client(settings: S3Settings) -> Any:
    from erp_core.storage import get_s3_client

    return get_s3_client(settings)
