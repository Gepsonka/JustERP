r"""Run and export tests: job lifecycle, files, auth, notify (issue #53).

Every export (and every long report) runs as a job row: the API creates
the row plus the outbox wake-up in one transaction, the worker claims
exactly one pending row, renders CSV/XLSX into S3 under the tenant
prefix, marks the row done, and notifies with ``fallback=\"skip\"``.
Downloads only serve the requester (or a Tenant Admin); everyone else
reads the id as 404. Formula-injection cells stay inert in CSV.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import asyncpg
import httpx
import pytest
from erp_reporting import exports as reporting_exports
from erp_reporting import service as reporting_service
from reporting_helpers import (
    ADMIN_DSN,
    WIDGET,
    WIDGET_SQL,
    app_for,
    make_widget,
    write_query_repo,
)

pytestmark = pytest.mark.db

RUNS = "/api/v1/reporting/runs"


async def _admin() -> asyncpg.Connection:
    return await asyncpg.connect(ADMIN_DSN)


async def _request(
    app: Any, method: str, path: str, payload: dict[str, Any] | None = None
) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        if method == "POST":
            return await client.post(path, json=payload or {})
        return await client.get(path)


def _definition() -> dict[str, Any]:
    return {"fields": ["widget_name", "status"], "limit": 50}


async def test_create_run_and_status_flow(seed: dict[str, Any]) -> None:
    admin = await _admin()
    try:
        await make_widget(admin, seed["tenant_a"]["tenant_id"], "Acme")
        app = app_for(seed["tenant_a"])
        created = await _request(
            app,
            "POST",
            RUNS,
            {"kind": "run", "format": "csv", "entity_key": WIDGET, "definition": _definition()},
        )
        assert created.status_code == 202, created.text
        run_id = created.json()["run_id"]
        status = await _request(app, "GET", f"{RUNS}/{run_id}")
        assert status.status_code == 200, status.text
        assert status.json()["status"] == "pending"
        # Its results can be downloaded for a week.
        kept = await admin.fetchval(
            "SELECT expires_at - created_at FROM reporting.report_run WHERE id = $1", UUID(run_id)
        )
        assert abs(kept - timedelta(days=7)) < timedelta(minutes=1)
        # The outbox wake-up row rides in the same transaction.
        pending = await admin.fetchval(
            "SELECT COUNT(*) FROM events.outbox WHERE tenant_id = $1"
            " AND event_type = 'reporting.export_requested'",
            seed["tenant_a"]["tenant_id"],
        )
        assert pending == 1
    finally:
        await admin.close()


async def test_worker_renders_csv_to_s3_and_notifies(seed: dict[str, Any]) -> None:
    import os as _os

    if not _os.environ.get("S3_TEST_ENDPOINT", "").strip():
        pytest.skip("S3_TEST_ENDPOINT is not set")
    admin = await _admin()
    try:
        await make_widget(admin, seed["tenant_a"]["tenant_id"], "Acme", status="Active")
        app = app_for(seed["tenant_a"])
        created = await _request(
            app,
            "POST",
            RUNS,
            {
                "kind": "export",
                "format": "csv",
                "entity_key": WIDGET,
                "definition": _definition(),
            },
        )
        assert created.status_code == 202, created.text
        run_id = UUID(created.json()["run_id"])

        claimed = await reporting_service.claim_run(
            admin, run_id=run_id, tenant_id=seed["tenant_a"]["tenant_id"]
        )
        assert claimed is not None
        # A redelivered event never renders twice: the claim is gone.
        assert (
            await reporting_service.claim_run(
                admin, run_id=run_id, tenant_id=seed["tenant_a"]["tenant_id"]
            )
        ) is None
        # Back to pending so the handler exercises the full path.
        await admin.execute(
            "UPDATE reporting.report_run SET status = 'pending' WHERE id = $1", run_id
        )
        outcome, features = await _run_handler(admin, seed["tenant_a"]["tenant_id"], run_id)
        assert outcome["status"] == "done", outcome
        # The completion notice goes through notifications.send (skipped
        # without the module, recorded here through the stub).
        assert isinstance(features, _SkippedFeatures)
        sends = [call for call in features.calls if call[0] == "notifications.send"]
        assert len(sends) == 1, features.calls
        assert sends[0][2].get("template") == "reporting_run_done"
        assert str(run_id) in str(sends[0][2].get("context", {}))
        status = await _request(app, "GET", f"{RUNS}/{run_id}")
        assert status.json()["status"] == "done"
        assert status.json()["result_size"] > 0
        download = await _request(app, "GET", f"{RUNS}/{run_id}/download")
        assert download.status_code == 200, download.text
        assert download.json()["download_url"].startswith("http")
        # The finished CSV parses and carries the visible row.
        import csv as _csv
        import io as _io
        import urllib.request as _url

        with _url.urlopen(download.json()["download_url"]) as response:
            text = response.read().decode("utf-8-sig")
        rows = list(_csv.DictReader(_io.StringIO(text)))
        assert [row["widget_name"] for row in rows] == ["Acme"]
        # Claim-after-done stays claimed (idempotent).
        assert (
            await reporting_service.claim_run(
                admin, run_id=run_id, tenant_id=seed["tenant_a"]["tenant_id"]
            )
        ) is None
    finally:
        await admin.close()


def _event(tenant_id: UUID, run_id: UUID) -> Any:
    from erp_core.events import WorkerEvent

    return WorkerEvent(
        event_id=run_id,
        tenant_id=tenant_id,
        event_type="reporting.export_requested",
        entity_key="reporting.ReportRun",
        document_id=run_id,
        payload={"run_id": str(run_id)},
    )


class _SkippedFeatures:
    """Feature facade stub: every optional call degrades to a skip."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    async def available(self, feature: str) -> bool:
        return False

    async def call(self, feature: str, *args: Any, **kwargs: Any) -> None:
        self.calls.append((feature, args, dict(kwargs)))


async def _run_handler(connection: Any, tenant_id: UUID, run_id: UUID) -> dict[str, Any]:
    """Invoke the worker handler inside a transaction (like the runner)."""
    from erp_reporting import jobs as reporting_jobs

    class Ctx:
        features = _SkippedFeatures()

    ctx = Ctx()
    ctx.connection = connection  # type: ignore[attr-defined]
    ctx.tenant_id = tenant_id  # type: ignore[attr-defined]
    async with connection.transaction():
        outcome = await reporting_jobs.render_export(_event(tenant_id, run_id), ctx)  # type: ignore[arg-type]
    assert isinstance(outcome, dict)
    return outcome, ctx.features


async def test_run_download_is_requester_only(seed: dict[str, Any]) -> None:
    admin = await _admin()
    try:
        app = app_for(seed["tenant_a"])
        created = await _request(
            app,
            "POST",
            RUNS,
            {"kind": "run", "format": "csv", "entity_key": WIDGET, "definition": _definition()},
        )
        run_id = created.json()["run_id"]
        stranger = app_for(seed["tenant_b"])
        assert (await _request(stranger, "GET", f"{RUNS}/{run_id}")).status_code == 404
        assert (await _request(stranger, "GET", f"{RUNS}/{run_id}/download")).status_code == 404
        # Same tenant but neither requester nor Tenant Admin: still 404.
        outsider = app_for(seed["seller"], ("Sales User",))
        assert (await _request(outsider, "GET", f"{RUNS}/{run_id}")).status_code == 404
        assert (await _request(outsider, "GET", f"{RUNS}/{run_id}/download")).status_code == 404
    finally:
        await admin.close()


async def test_pdf_export_rejected_at_create(seed: dict[str, Any]) -> None:
    """PDF is not wired in this slice: rejected at enqueue, never queued."""
    app = app_for(seed["tenant_a"])
    created = await _request(
        app,
        "POST",
        RUNS,
        {"kind": "export", "format": "pdf", "entity_key": WIDGET, "definition": _definition()},
    )
    assert created.status_code == 400, created.text
    assert "PDF" in created.text


async def test_expired_run_hides_results(seed: dict[str, Any]) -> None:
    """Result links stop working after the 7-day expiry window."""
    admin = await _admin()
    try:
        app = app_for(seed["tenant_a"])
        created = await _request(
            app,
            "POST",
            RUNS,
            {"kind": "run", "format": "csv", "entity_key": WIDGET, "definition": _definition()},
        )
        assert created.status_code == 202, created.text
        run_id = UUID(created.json()["run_id"])
        await admin.execute(
            "UPDATE reporting.report_run SET expires_at = now() - interval '1 day' WHERE id = $1",
            run_id,
        )
        status = await _request(app, "GET", f"{RUNS}/{run_id}")
        assert status.json()["expired"] is True
        assert (await _request(app, "GET", f"{RUNS}/{run_id}/download")).status_code == 404
    finally:
        await admin.close()


def test_csv_neutralizes_formulas() -> None:
    rendered = reporting_exports.render_csv(
        ["name"],
        [
            {"name": "=1+1"},
            {"name": "+2"},
            {"name": "-3"},
            {"name": "@x"},
            {"name": "\t=1+1"},
            {"name": "\r=1+1"},
            {"name": " =1+1"},
            {"name": "Acme"},
        ],
    )
    text = rendered.data.decode("utf-8-sig")
    for formula in ("'=1+1", "'+2", "'-3", "'@x", "'\t=1+1", "'\r=1+1", "' =1+1"):
        assert formula in text, formula
    assert "\nAcme\n" in text or text.endswith("\nAcme\r\n") or ",Acme" in text


def test_xlsx_neutralizes_formulas() -> None:
    from openpyxl import load_workbook

    values = ["=1+1", "+2", "-3", "@x", "\t=cmd|' /C calc'!A0", "\r=1+1", "Acme", None]
    rendered = reporting_exports.render_xlsx(["name"], [{"name": value} for value in values])
    import io as _io

    workbook = load_workbook(filename=_io.BytesIO(rendered.data))
    sheet = workbook.active
    assert sheet is not None
    cells = [sheet.cell(row=index, column=1).value for index in range(2, 2 + len(values))]
    kinds = [sheet.cell(row=index, column=1).data_type for index in range(2, 2 + len(values))]
    assert "f" not in kinds, kinds
    assert cells[0] == "'=1+1"
    assert cells[4] == "'\t=cmd|' /C calc'!A0"
    assert cells[6] == "Acme"
    assert cells[7] is None


def test_xlsx_renders_header_and_rows() -> None:
    rendered = reporting_exports.render_xlsx(["name"], [{"name": "Acme"}, {"name": None}])
    assert rendered.data[:2] == b"PK"


async def test_export_applies_record_rules(seed: dict[str, Any]) -> None:
    """Exports render with the requester's visibility (record rules apply)."""
    from erp_core.controllers import ControllerRegistry
    from erp_core.db import EngineTransaction
    from erp_core.hooks import HookRegistry
    from erp_core.sdk import EngineHandle, EngineRegistries
    from reporting_helpers import add_record_rule

    admin = await _admin()
    try:
        await make_widget(
            admin, seed["tenant_a"]["tenant_id"], "Mine", owner_id=seed["seller"]["user_id"]
        )
        await make_widget(admin, seed["tenant_a"]["tenant_id"], "Theirs")
        await add_record_rule(
            admin,
            roles=["Sales User"],
            filter={"field": "owner_id", "op": "=", "value": "$user.id"},
        )
        async with admin.transaction():
            tx = EngineTransaction(admin, tenant_id=seed["tenant_a"]["tenant_id"])
            engine = EngineHandle(
                tx=tx,
                registries=EngineRegistries(controllers=ControllerRegistry(), hooks=HookRegistry()),
                tenant_id=seed["tenant_a"]["tenant_id"],
                user_id=seed["seller"]["user_id"],
                roles=("Sales User",),
            )
            claimed = reporting_service.RunState(
                id=UUID(int=4),
                tenant_id=seed["tenant_a"]["tenant_id"],
                kind="export",
                format="csv",
                report_id=None,
                query_name=None,
                entity_key=WIDGET,
                params={},
                definition={"fields": ["widget_name"], "limit": 50},
                requested_by=seed["seller"]["user_id"],
            )
            rendered = await reporting_service.execute_run(engine, claimed)
        import csv as _csv
        import io as _io

        rows = list(_csv.DictReader(_io.StringIO(rendered.data.decode("utf-8-sig"))))
        assert [row["widget_name"] for row in rows] == ["Mine"]
    finally:
        await admin.execute("DELETE FROM meta.record_rule WHERE module = 't99'")
        from erp_core.metadata.compiler import invalidate_all_cached

        invalidate_all_cached()
        await admin.close()


async def test_notify_run_done_uses_notifications_send() -> None:
    """The completion notice goes through ``notifications.send`` (skip fallback)."""
    from erp_reporting import service as _service

    features = _SkippedFeatures()

    class Holder:
        connection = None

    holder = Holder()
    holder.features = features  # type: ignore[attr-defined]
    claimed = _service.RunState(
        id=UUID(int=1),
        tenant_id=UUID(int=2),
        kind="export",
        format="csv",
        report_id=None,
        query_name=None,
        entity_key=WIDGET,
        params={},
        definition={"fields": ["widget_name"], "limit": 5},
        requested_by=UUID(int=3),
    )
    await _service.notify_run_done(holder, claimed)
    assert len(features.calls) == 1
    name, _args, kwargs = features.calls[0]
    assert name == "notifications.send"
    assert kwargs.get("template") == "reporting_run_done"
    assert kwargs.get("recipients") == [str(claimed.requested_by)]
    assert kwargs.get("fallback") == "skip"


async def test_a_refused_notification_leaves_a_finished_run_alone() -> None:
    """The report is done; nobody may see it as failed because of the message."""
    from types import SimpleNamespace

    from erp_core import errors
    from erp_reporting import service as _service

    class Refusing:
        async def call(self, *_args: Any, **_kwargs: Any) -> None:
            raise errors.ValidationError("Unknown notification template")

    holder = SimpleNamespace(connection=None, features=Refusing())
    claimed = SimpleNamespace(
        id=UUID(int=1), tenant_id=UUID(int=2), requested_by=UUID(int=3), format="csv"
    )
    await _service.notify_run_done(holder, claimed)  # type: ignore[arg-type]


def test_export_key_is_tenant_namespaced(seed: dict[str, Any]) -> None:
    key = reporting_exports.export_storage_key(seed["tenant_a"]["tenant_id"], UUID(int=1), "csv")
    assert key.startswith(f"reporting/{seed['tenant_a']['tenant_id']}/")


async def _create_saved_report(app: Any, body: dict[str, Any]) -> UUID:
    import httpx as _httpx

    transport = _httpx.ASGITransport(app=app)
    async with _httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post("/api/v1/resource/reporting.Report", json=body)
    assert response.status_code == 201, response.text
    return UUID(response.json()["id"])


async def test_export_by_query_name(seed: dict[str, Any], tmp_path: Any, monkeypatch: Any) -> None:
    """A job that names only ``query_name`` resolves the entity (no 500)."""
    from erp_reporting import query_reports as _queries

    admin = await _admin()
    try:
        await make_widget(admin, seed["tenant_a"]["tenant_id"], "Acme", status="Active")
        write_query_repo(tmp_path, WIDGET_SQL)
        monkeypatch.setattr(_queries, "_repo_root", lambda: tmp_path)
        import erp_reporting.service as _service

        monkeypatch.setattr(_service._queries, "_repo_root", lambda: tmp_path)
        app = app_for(seed["tenant_a"])
        created = await _request(
            app,
            "POST",
            RUNS,
            {"kind": "export", "format": "csv", "query_name": "t99.widgets_by_status"},
        )
        assert created.status_code == 202, created.text
        run_id = UUID(created.json()["run_id"])
        row = await admin.fetchrow(
            "SELECT entity_key FROM reporting.report_run WHERE id = $1", run_id
        )
        assert row is not None
        assert row["entity_key"] == WIDGET
        outcome, features = await _run_handler(admin, seed["tenant_a"]["tenant_id"], run_id)
        assert outcome["status"] == "done", outcome
        # The completion notice goes through notifications.send (skipped
        # without the module, recorded here through the stub).
        assert isinstance(features, _SkippedFeatures)
        sends = [call for call in features.calls if call[0] == "notifications.send"]
        assert len(sends) == 1, features.calls
        assert sends[0][2].get("template") == "reporting_run_done"
        assert str(run_id) in str(sends[0][2].get("context", {}))
        status = await _request(app, "GET", f"{RUNS}/{run_id}")
        assert status.json()["status"] == "done"
        download = await _request(app, "GET", f"{RUNS}/{run_id}/download")
        assert download.status_code == 200, download.text
    finally:
        await admin.close()


async def test_saved_builder_report_runs_successfully(seed: dict[str, Any]) -> None:
    admin = await _admin()
    try:
        await make_widget(admin, seed["tenant_a"]["tenant_id"], "Acme")
        app = app_for(seed["tenant_a"])
        report_id = await _create_saved_report(
            app,
            {
                "title": "Widgets",
                "kind": "builder",
                "entity_key": WIDGET,
                "definition": {"fields": ["widget_name"], "limit": 50},
                "allowed_roles": [],
            },
        )
        inline = await _request(app, "POST", f"/api/v1/reporting/run/report/{report_id}", {})
        assert inline.status_code == 200, inline.text
        assert {row["widget_name"] for row in inline.json()["rows"]} == {"Acme"}
        created = await _request(app, "POST", RUNS, {"kind": "run", "report_id": str(report_id)})
        assert created.status_code == 202, created.text
        run_id = UUID(created.json()["run_id"])
        outcome, _ = await _run_handler(admin, seed["tenant_a"]["tenant_id"], run_id)
        assert outcome["status"] == "done", outcome
    finally:
        await admin.close()


async def test_deleted_saved_report_marks_run_failed(seed: dict[str, Any]) -> None:
    """A run whose report (or grant) is gone fails instead of retrying forever."""
    admin = await _admin()
    try:
        app = app_for(seed["tenant_a"])
        report_id = await _create_saved_report(
            app,
            {
                "title": "Gone",
                "kind": "builder",
                "entity_key": WIDGET,
                "definition": {"fields": ["widget_name"], "limit": 10},
                "allowed_roles": [],
            },
        )
        created = await _request(app, "POST", RUNS, {"kind": "run", "report_id": str(report_id)})
        assert created.status_code == 202, created.text
        run_id = UUID(created.json()["run_id"])
        await admin.execute("DELETE FROM reporting.report WHERE id = $1", report_id)
        outcome, _ = await _run_handler(admin, seed["tenant_a"]["tenant_id"], run_id)
        assert outcome["status"] == "failed", outcome
        status = await _request(app, "GET", f"{RUNS}/{run_id}")
        assert status.json()["status"] == "failed"
        assert status.json()["error"]
    finally:
        await admin.close()


async def test_saved_query_report_runs_successfully(
    seed: dict[str, Any], tmp_path: Any, monkeypatch: Any
) -> None:
    from erp_reporting import query_reports as _queries

    admin = await _admin()
    try:
        await make_widget(admin, seed["tenant_a"]["tenant_id"], "Acme")
        write_query_repo(tmp_path, WIDGET_SQL)
        monkeypatch.setattr(_queries, "_repo_root", lambda: tmp_path)
        import erp_reporting.service as _service

        monkeypatch.setattr(_service._queries, "_repo_root", lambda: tmp_path)
        app = app_for(seed["tenant_a"])
        report_id = await _create_saved_report(
            app,
            {
                "title": "Widgets by status",
                "kind": "query",
                "entity_key": WIDGET,
                "query_name": "t99.widgets_by_status",
                "definition": {},
                "allowed_roles": [],
            },
        )
        inline = await _request(app, "POST", f"/api/v1/reporting/run/report/{report_id}", {})
        assert inline.status_code == 200, inline.text
        assert {row["widget_name"] for row in inline.json()["rows"]} == {"Acme"}
        created = await _request(app, "POST", RUNS, {"kind": "run", "report_id": str(report_id)})
        assert created.status_code == 202, created.text
        run_id = UUID(created.json()["run_id"])
        outcome, _ = await _run_handler(admin, seed["tenant_a"]["tenant_id"], run_id)
        assert outcome["status"] == "done", outcome
    finally:
        await admin.close()


# ---------------------------------------------------------------------------
# The export right (issue #492)
# ---------------------------------------------------------------------------


async def _finished_run(admin: asyncpg.Connection, app: Any, tenant_id: UUID, run: Any) -> UUID:
    """Order a run and let the worker's code finish it, without S3."""
    from erp_reporting import jobs as reporting_jobs

    created = await _request(app, "POST", RUNS, {"kind": "export", "format": "csv", **run})
    assert created.status_code == 202, created.text
    run_id = UUID(created.json()["run_id"])
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(reporting_jobs, "s3_settings_from_env", lambda: None)
        patch.setattr(reporting_jobs, "upload_result_bytes", lambda *_args, **_kwargs: None)
        outcome, _features = await _run_handler(admin, tenant_id, run_id)
    assert outcome["status"] == "done", outcome
    return run_id


async def _can_download(app: Any, run_id: UUID) -> bool:
    from erp_reporting import api as reporting_api

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(reporting_api, "download_url_for_run", lambda *_a, **_k: "http://f.example")
        response = await _request(app, "GET", f"{RUNS}/{run_id}/download")
    assert response.status_code in (200, 404), response.text
    return response.status_code == 200


@pytest.mark.parametrize(
    ("role", "may_export"),
    [("Tenant Admin", True), ("Sales Manager", True), ("Sales User", False)],
)
async def test_a_report_file_needs_the_export_right(
    seed: dict[str, Any], role: str, may_export: bool
) -> None:
    """Whoever reads the records reads the report; the file is an export of them."""
    app = app_for(seed["seller"], (role,))
    shown = await _request(
        app,
        "POST",
        "/api/v1/reporting/run/builder",
        {"entity": WIDGET, "definition": _definition()},
    )
    assert shown.status_code == 200, shown.text
    assert shown.json()["can_export"] is may_export
    for kind in ("run", "export"):  # Both write a file.
        ordered = await _request(
            app,
            "POST",
            RUNS,
            {"kind": kind, "format": "csv", "entity_key": WIDGET, "definition": _definition()},
        )
        assert ordered.status_code == (202 if may_export else 403), ordered.text


async def test_a_file_of_linked_records_needs_the_right_on_them_too(seed: dict[str, Any]) -> None:
    """``link.field`` columns take the other record type's data along."""
    from erp_core.controllers import ControllerRegistry
    from erp_core.db import EngineTransaction
    from erp_core.hooks import HookRegistry
    from erp_core.sdk import EngineHandle, EngineRegistries
    from erp_reporting import access
    from erp_reporting.sources import ReportSource

    admin = await _admin()
    try:
        async with admin.transaction():
            engine = EngineHandle(
                tx=EngineTransaction(admin, tenant_id=seed["tenant_a"]["tenant_id"]),
                registries=EngineRegistries(controllers=ControllerRegistry(), hooks=HookRegistry()),
                tenant_id=seed["tenant_a"]["tenant_id"],
                user_id=seed["seller"]["user_id"],
                roles=("Accounts Manager",),
            )
            own = ReportSource("exchange_rates.FetchedRate", definition={"fields": ["name"]})
            assert await access.may_export(engine, own)
            linked = ReportSource(
                "exchange_rates.FetchedRate", definition={"fields": ["name", "from_currency.name"]}
            )
            assert not await access.may_export(engine, linked)
    finally:
        await admin.close()


async def test_the_export_right_of_a_service_account_is_its_scope(seed: dict[str, Any]) -> None:
    """The check behind a report file knows scopes, though accounts can't order one yet."""
    from erp_core.controllers import ControllerRegistry
    from erp_core.db import EngineTransaction
    from erp_core.errors import PermissionDenied
    from erp_core.hooks import HookRegistry
    from erp_core.permissions import PermissionStore
    from erp_core.sdk import EngineHandle, EngineRegistries
    from erp_core.service_accounts import AccountAccess, Guarantor, Scope
    from erp_reporting import access
    from erp_reporting.sources import ReportSource

    rate, currency = "exchange_rates.FetchedRate", "masterdata.Currency"
    linked = ReportSource(rate, definition={"fields": ["name", "from_currency.name"]})
    person = Guarantor(seed["tenant_a"]["user_id"], ("Tenant Admin",))
    admin = await _admin()

    def engine_with(**actions: set[str]) -> EngineHandle:
        account = AccountAccess(
            account_id=uuid4(),
            user_id=uuid4(),
            name="Reports",
            scopes=(
                Scope(rate, frozenset({"read", *actions["rate"]})),
                Scope(currency, frozenset({"read", *actions["currency"]})),
            ),
            guarantors=(person,),
        )
        return EngineHandle(
            tx=EngineTransaction(admin, tenant_id=seed["tenant_a"]["tenant_id"]),
            registries=EngineRegistries(controllers=ControllerRegistry(), hooks=HookRegistry()),
            tenant_id=seed["tenant_a"]["tenant_id"],
            user_id=account.user_id,
            permissions=PermissionStore(account=account),
        )

    try:
        both = engine_with(rate={"export"}, currency={"export"})
        await access.require_export(both, linked)
        assert not await access.may_export(both, linked)  # nobody writes the file for it
        with pytest.raises(PermissionDenied, match=currency):
            await access.require_export(engine_with(rate={"export"}, currency=set()), linked)
    finally:
        await admin.close()


async def test_a_queued_file_is_written_with_the_rights_of_the_moment(
    seed: dict[str, Any],
) -> None:
    """The order was allowed; the role is gone before the worker gets to it."""
    admin = await _admin()
    try:
        tenant_id = seed["tenant_a"]["tenant_id"]
        app = app_for(seed["tenant_a"])
        created = await _request(
            app,
            "POST",
            RUNS,
            {"kind": "export", "format": "csv", "entity_key": WIDGET, "definition": _definition()},
        )
        run_id = UUID(created.json()["run_id"])
        await admin.execute(
            "DELETE FROM core.user_role WHERE user_id = $1", seed["tenant_a"]["user_id"]
        )
        outcome, _features = await _run_handler(admin, tenant_id, run_id)
        assert outcome["status"] == "failed"
        assert "'export'" in outcome["error"]
    finally:
        await admin.close()


async def test_a_finished_file_is_gone_with_the_rights_it_needs(seed: dict[str, Any]) -> None:
    from erp_core.metadata.compiler import invalidate_all_cached
    from reporting_helpers import add_record_rule

    admin = await _admin()
    try:
        tenant_id = seed["tenant_a"]["tenant_id"]
        await make_widget(admin, tenant_id, "Acme")
        app = app_for(seed["tenant_a"])
        run_id = await _finished_run(
            admin, app, tenant_id, {"entity_key": WIDGET, "definition": _definition()}
        )
        assert await _can_download(app, run_id)
        assert not await _can_download(app_for(seed["tenant_a"], ("Sales User",)), run_id)

        await admin.execute(
            "UPDATE meta.field SET permlevel = 1 WHERE entity_key = $1 AND fieldname = 'status'",
            WIDGET,
        )
        invalidate_all_cached()
        assert not await _can_download(app, run_id)
        await admin.execute("UPDATE meta.field SET permlevel = 0 WHERE entity_key = $1", WIDGET)
        invalidate_all_cached()
        assert await _can_download(app, run_id)

        await add_record_rule(
            admin,
            roles=["Tenant Admin"],
            filter={"field": "widget_name", "op": "!=", "value": "Acme"},
        )
        assert not await _can_download(app, run_id)
        # Written under the rule, the file shows nothing the rule hides.
        ruled = await _finished_run(
            admin, app, tenant_id, {"entity_key": WIDGET, "definition": _definition()}
        )
        assert await _can_download(app, ruled)
    finally:
        await admin.execute("UPDATE meta.field SET permlevel = 0 WHERE entity_key = $1", WIDGET)
        await admin.execute("DELETE FROM meta.record_rule WHERE module = 't99'")
        invalidate_all_cached()
        await admin.close()
