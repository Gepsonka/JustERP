# ruff: noqa: F811 - fixtures of other suites come in as arguments
"""Report files on the page "My files" (issue #524)."""

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import asyncpg
import pytest
from erp_core import errors
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.sdk import TenantConnection
from erp_core.storage import S3Settings, get_s3_client
from erp_reporting import exports, jobs, runs, service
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


async def test_a_failed_report_says_why_in_the_language_of_whoever_reads_it(
    seed: dict[str, Any], db: asyncpg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant_id = seed["tenant_a"]["tenant_id"]
    await _enable(db, tenant_id)

    def _refuse(*_args: Any, **_kwargs: Any) -> None:
        raise errors.ValidationError("x", code="reporting.error.no_fields")

    monkeypatch.setattr(jobs, "upload_result_bytes", _refuse)
    app = _app(seed["tenant_a"])
    await _run_handler(
        db, tenant_id, await _order(app, entity_key=WIDGET, definition=_definition())
    )
    problems = {}
    for language in ("en", "hu"):
        change = "UPDATE core.tenant SET default_language = $2 WHERE id = $1"
        await db.execute(change, tenant_id, language)
        [file] = await _files(app)
        assert file["state"] == "failed"
        problems[language] = file["problem"]
    assert problems["en"].startswith("This report has no fields.")
    assert problems["hu"].startswith("Ebben a jelentésben nincsenek mezők.")


async def test_a_report_file_goes_with_the_right_to_export(
    seed: dict[str, Any], db: asyncpg.Connection, storage: Storage, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant_id = seed["tenant_a"]["tenant_id"]
    await _enable(db, tenant_id)
    monkeypatch.setattr(runs, "s3_settings_from_env", lambda: _SETTINGS)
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


async def test_the_page_shows_nobody_the_files_of_others(
    seed: dict[str, Any], db: asyncpg.Connection, storage: Storage
) -> None:
    """The run routes let an administrator fetch any file; the page is one's own."""
    tenant_id = seed["tenant_a"]["tenant_id"]
    await _enable(db, tenant_id)
    seller = _app(seed["seller"], ("Tenant Admin",))
    run_id = await _order(seller, entity_key=WIDGET, definition=_definition())
    await _run_handler(db, tenant_id, run_id)
    admin = _app(seed["tenant_a"])
    assert await _files(admin) == []
    assert (await _request(admin, "GET", f"{RUNS}/{run_id}")).status_code == 200
    base = f"{MY_FILES}/reporting/{run_id}"
    assert (await _request(admin, "GET", f"{base}/download")).status_code == 404
    assert (await _request(admin, "POST", f"{base}/repeat")).status_code == 404


async def test_a_file_the_storage_lost_is_told_in_the_app(
    seed: dict[str, Any], db: asyncpg.Connection, storage: Storage, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant_id = seed["tenant_a"]["tenant_id"]
    await _enable(db, tenant_id)
    monkeypatch.setattr(runs, "s3_settings_from_env", lambda: _SETTINGS)
    app = _app(seed["tenant_a"])
    run_id = await _order(app, entity_key=WIDGET, definition=_definition())
    await _run_handler(db, tenant_id, run_id)
    storage.keys.clear()
    for path in (f"{MY_FILES}/reporting/{run_id}/download", f"{RUNS}/{run_id}/download"):
        lost = await _request(app, "GET", path)
        assert lost.status_code == 404
        assert lost.json()["details"] == {"reason": "file_missing"}
        storage.broken = True
        assert (await _request(app, "GET", path)).status_code == 503
        storage.broken = False


async def test_a_cut_off_file_says_so_on_the_page(
    seed: dict[str, Any], db: asyncpg.Connection, storage: Storage
) -> None:
    tenant_id = seed["tenant_a"]["tenant_id"]
    await _enable(db, tenant_id)
    app = _app(seed["tenant_a"])
    run_id = await _order(app, entity_key=WIDGET, definition=_definition())
    await _run_handler(db, tenant_id, run_id)
    assert (await _files(app))[0]["note"] is None
    count = "UPDATE reporting.report_run SET total_rows = $2, found_rows = $3 WHERE id = $1"
    await db.execute(count, run_id, 5000, 7000)
    assert (await _files(app))[0]["note"] == "It has 5,000 of 7,000 records."


async def test_a_report_deleted_or_closed_while_its_file_waits_says_so(
    seed: dict[str, Any], db: asyncpg.Connection, storage: Storage
) -> None:
    tenant_id = seed["tenant_a"]["tenant_id"]
    await _enable(db, tenant_id)
    app = _app(seed["tenant_a"])
    values = {
        "title": "Passing",
        "kind": "builder",
        "entity_key": WIDGET,
        "definition": _definition(),
        "allowed_roles": [],
    }
    report_id = await _create_saved_report(app, values)
    run_id = await _order(app, report_id=str(report_id))
    gone = await _request(
        app, "DELETE", f"/api/v1/resource/reporting.Report/{report_id}", {"version": 1}
    )
    assert gone.status_code < 300, gone.text
    await _run_handler(db, tenant_id, run_id)
    [file] = await _files(app)
    assert (file["state"], file["repeatable"]) == ("failed", False)
    assert "no longer exists" in file["problem"]

    closed = await _create_saved_report(app, {**values, "title": "Closed"})
    run_id = await _order(app, report_id=str(closed))
    user_id = seed["tenant_a"]["user_id"]
    role = await db.fetchval(
        "DELETE FROM core.user_role WHERE user_id = $1 RETURNING role_id", user_id
    )
    await _run_handler(db, tenant_id, run_id)
    await db.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        tenant_id,
        user_id,
        role,
    )
    file = (await _files(app))[0]
    assert file["problem"] == "You no longer have the rights this report needs."


async def test_a_report_without_fields_is_not_told_as_one_that_was_changed(
    seed: dict[str, Any], db: asyncpg.Connection, storage: Storage
) -> None:
    refused = await _request(
        _app(seed["tenant_a"]),
        "POST",
        RUNS,
        {"kind": "export", "format": "csv", "entity_key": WIDGET, "definition": {"fields": []}},
    )
    assert refused.status_code == 400
    assert refused.json()["detail"].startswith("This report has no fields.")


_SETTINGS = S3Settings(
    endpoint_url="http://s3.example", region="x", bucket="b", access_key="k", secret_key="s"
)


def _get_real_client(settings: S3Settings) -> Any:
    return get_s3_client(settings)
