r"""Run and export tests: job lifecycle, files, auth, notify (issue #53).

Every export (and every long report) runs as a job row: the API creates
the row plus the outbox wake-up in one transaction, the worker claims
exactly one pending row, renders CSV/XLSX into S3 under the tenant
prefix, marks the row done, and notifies with ``fallback=\"skip\"``.
Downloads only serve the requester (or a Tenant Admin); everyone else
reads the id as 404. Formula-injection cells stay inert in CSV.
"""

from __future__ import annotations

import csv
import io
import json
from collections.abc import AsyncIterator
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, NamedTuple
from uuid import UUID, uuid4

import asyncpg
import httpx
import pytest
from erp_core import errors
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.sdk.language import explain
from erp_reporting import exports as reporting_exports
from erp_reporting import service as reporting_service
from erp_reporting.groups import report_text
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
        if method == "GET":
            return await client.get(path)
        return await client.request(method, path, json=payload or {})


def _definition(**more: Any) -> dict[str, Any]:
    return {"fields": ["widget_name", "status"], "limit": 50, **more}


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
        assert sends[0][2].get("template") == "file_ready"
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


def _event(tenant_id: UUID, run_id: UUID, payload: str | None = None, *, attempts: int = 0) -> Any:
    from erp_core.events import WorkerEvent

    return WorkerEvent(
        event_id=run_id,
        tenant_id=tenant_id,
        event_type="reporting.export_requested",
        entity_key="reporting.ReportRun",
        document_id=run_id,
        payload=json.loads(payload) if payload else {"run_id": str(run_id)},
        attempts=attempts,
    )


class _SkippedFeatures:
    """Feature facade stub: every optional call degrades to a skip."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    async def available(self, feature: str) -> bool:
        return False

    async def call(self, feature: str, *args: Any, **kwargs: Any) -> None:
        self.calls.append((feature, args, dict(kwargs)))


async def _run_handler(
    connection: Any, tenant_id: UUID, run_id: UUID, *, attempts: int = 0
) -> tuple[dict[str, Any], _SkippedFeatures]:
    """Invoke the worker handler inside a transaction (like the runner)."""
    from erp_reporting import jobs as reporting_jobs

    class Ctx:
        features = _SkippedFeatures()

    ctx = Ctx()
    ctx.connection = connection  # type: ignore[attr-defined]
    ctx.tenant_id = tenant_id  # type: ignore[attr-defined]
    payload = await connection.fetchval(
        "SELECT payload::text FROM events.outbox WHERE document_id = $1"
        " AND event_type = 'reporting.export_requested'",
        run_id,
    )
    event = _event(tenant_id, run_id, payload, attempts=attempts)
    async with connection.transaction():
        outcome = await reporting_jobs.render_export(event, ctx)  # type: ignore[arg-type]
    assert isinstance(outcome, dict)
    return outcome, ctx.features


class FinishedFile(NamedTuple):
    """The cells of a written file, and what the run says about it."""

    cells: list[list[Any]]
    total: int
    found: int


async def _file_of(
    monkeypatch: pytest.MonkeyPatch, member: dict[str, Any], definition: dict[str, Any], kind: str
) -> FinishedFile:
    """Order the report, let the worker write the file, and read its cells."""
    from erp_reporting import jobs as reporting_jobs
    from openpyxl import load_workbook

    written: list[bytes] = []
    monkeypatch.setattr(
        reporting_jobs, "upload_result_bytes", lambda _s, _k, data, **_: written.append(data)
    )
    app = app_for(member)
    order = {"kind": "export", "format": kind, "entity_key": WIDGET, "definition": definition}
    created = await _request(app, "POST", RUNS, order)
    assert created.status_code == 202, created.text
    admin = await _admin()
    try:
        outcome, _ = await _run_handler(admin, member["tenant_id"], UUID(created.json()["run_id"]))
    finally:
        await admin.close()
    assert outcome["status"] == "done", outcome
    if kind == "csv":
        cells = list(csv.reader(io.StringIO(written[0].decode("utf-8-sig"))))
    else:
        sheet = load_workbook(io.BytesIO(written[0])).active
        assert sheet is not None
        cells = [list(row) for row in sheet.iter_rows(values_only=True)]
    status = (await _request(app, "GET", f"{RUNS}/{created.json()['run_id']}")).json()
    return FinishedFile(cells, status["total_rows"], status["found_rows"])


@pytest.fixture
async def scored(seed: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
    """Widgets of tenant A with a status, a custom number and a custom date."""
    member: dict[str, Any] = seed["tenant_a"]
    admin = await _admin()
    try:
        for name, fieldtype in (("score", "decimal"), ("due", "date")):
            await admin.execute(
                "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
                " VALUES ($1, $2, 'custom_field',"
                " jsonb_build_object('name', $3::text, 'type', $4::text, 'label', $3::text))",
                member["tenant_id"],
                WIDGET,
                name,
                fieldtype,
            )
        for name, status, custom in (
            ("A", "Active", {"score": "1.50", "due": "2026-01-10"}),
            ("B", "Active", {"score": "2.50", "due": "2026-01-20"}),
            ("C", "Lead", {"due": "2026-03-01"}),
            ("D", "Lead", {}),
            ("E", "Inactive", {"score": "7.25"}),
        ):
            widget_id = await make_widget(admin, member["tenant_id"], name, status=status)
            await admin.execute(
                "UPDATE t99.widget SET custom = $2::jsonb WHERE id = $1",
                widget_id,
                json.dumps(custom),
            )
        invalidate_all_cached()
        yield member
    finally:
        await admin.execute(
            "DELETE FROM meta.customization WHERE tenant_id = $1", member["tenant_id"]
        )
        invalidate_all_cached()
        await admin.close()


async def _screen(member: dict[str, Any], definition: dict[str, Any]) -> dict[str, Any]:
    order = {"entity": WIDGET, "definition": definition}
    answer = await _request(app_for(member), "POST", "/api/v1/reporting/run/builder", order)
    assert answer.status_code == 200, answer.text
    payload: dict[str, Any] = answer.json()
    return payload


async def test_a_grouped_report_has_its_groups_in_the_file(
    scored: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Issue #524: the file had neither columns nor rows. It shows what the screen shows."""
    definition = _definition(
        group_by="status",
        measures=[{"measure": "count"}, {"measure": "sum", "field": "score"}],
    )
    header = ["status", "count", "sum(score)"]
    cells, total, _ = await _file_of(monkeypatch, scored, definition, "csv")
    assert cells == [header, ["Active", "2", "4"], ["Inactive", "1", "7.25"], ["Lead", "2", "0"]]
    assert total == 3
    cells = (await _file_of(monkeypatch, scored, definition, "xlsx")).cells
    assert cells == [header, ["Active", 2, 4], ["Inactive", 1, 7.25], ["Lead", 2, 0]]

    # No group: the columns are there, in the file and on the screen.
    nothing = {**definition, "filters": {"field": "widget_name", "op": "=", "value": "None"}}
    assert await _file_of(monkeypatch, scored, nothing, "csv") == ([header], 0, 0)
    screen = await _screen(scored, nothing)
    assert screen["groups"] == screen["rows"] == []
    assert [column["name"] for column in screen["columns"]] == header


async def test_a_report_grouped_by_date_has_the_periods_in_the_file(
    scored: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two measures of the same name keep a column each."""
    definition = _definition(group_by="due", bucket="month", measures=[{"measure": "count"}] * 2)
    labels = [group["label"] for group in (await _screen(scored, definition))["groups"]]
    assert len(labels) == 3
    assert labels[-1] == "Not set"
    cells = (await _file_of(monkeypatch, scored, definition, "csv")).cells
    counts = ["2", "1", "2"]
    assert cells == [
        ["due", "count", "count_"],
        *([label, count, count] for label, count in zip(labels, counts, strict=True)),
    ]


async def test_a_report_without_columns_gets_no_empty_file(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _another_shape(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return {"series": [1, 2, 3]}

    monkeypatch.setattr(reporting_service, "_payload_for", _another_shape)
    claimed = SimpleNamespace(params={}, language="hu")
    with pytest.raises(errors.ValidationError, match="no table") as refused:
        await reporting_service.execute_run_payload(None, claimed, None)  # type: ignore[arg-type]
    assert explain(refused.value, language="hu") == [
        {"field": "", "message": report_text("reporting.runs.no_table", "hu")}
    ]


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
            {"name": "-A3"},
            {"name": Decimal("-1250.50")},
            {"name": "@x"},
            {"name": "\t=1+1"},
            {"name": "\r=1+1"},
            {"name": " =1+1"},
            {"name": "Acme"},
        ],
    )
    text = rendered.data.decode("utf-8-sig")
    for formula in ("'=1+1", "'+2", "'-A3", "'@x", "'\t=1+1", "'\r=1+1", "' =1+1"):
        assert formula in text, formula
    assert "-1250.50" in text.splitlines()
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
                language="en",
            )
            source = await reporting_service.source_of(engine, claimed)
            rendered = await reporting_service.execute_run(engine, claimed, source)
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
    """The notice goes through ``notifications.send``, in the person's language."""
    from types import SimpleNamespace

    from erp_reporting import service as _service

    features = _SkippedFeatures()
    holder = SimpleNamespace(connection=None, features=features)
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
        language="hu",
    )
    await _service.notify_run_done(holder, claimed, _service.RenderedRun(b"", "report.csv", 5, 12))
    assert len(features.calls) == 1
    name, _args, kwargs = features.calls[0]
    assert name == "notifications.send"
    assert kwargs.get("template") == "file_ready"
    assert kwargs["context"]["title"] == "Elkészült a jelentés"
    assert "CSV" in kwargs["context"]["message"]
    assert "12 rekordból 5" in kwargs["context"]["message"]
    assert kwargs.get("recipients") == [str(claimed.requested_by)]
    assert kwargs.get("fallback") == "skip"


async def test_a_refused_notification_leaves_a_finished_run_alone() -> None:
    """The report is done; nobody may see it as failed because of the message."""
    from types import SimpleNamespace

    from erp_reporting import service as _service

    class Refusing:
        async def call(self, *_args: Any, **_kwargs: Any) -> None:
            raise errors.ValidationError("Unknown notification template")

    holder = SimpleNamespace(connection=None, features=Refusing())
    claimed = SimpleNamespace(
        id=UUID(int=1),
        tenant_id=UUID(int=2),
        requested_by=UUID(int=3),
        format="csv",
        language="en",
    )
    whole = _service.RenderedRun(b"", "report.csv", 5, 5)
    await _service.notify_run_done(holder, claimed, whole)  # type: ignore[arg-type]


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
        assert sends[0][2].get("template") == "file_ready"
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
    """Whether the run lets this person at its file; there is no storage behind it."""
    from erp_reporting import runs

    async def _stored(*_args: Any) -> None:
        return None

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(runs, "require_stored", _stored)
        patch.setattr(runs, "download_url_for_run", lambda *_a, **_k: "http://f.example")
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
        assert outcome["error"] == "You no longer have the rights this report needs."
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


async def test_editing_the_saved_report_does_not_open_a_finished_file(
    seed: dict[str, Any],
) -> None:
    """The file is judged by what it shows, not by what the report shows now."""
    from erp_core.metadata.compiler import invalidate_all_cached

    admin = await _admin()
    try:
        tenant_id = seed["tenant_a"]["tenant_id"]
        await make_widget(admin, tenant_id, "Acme")
        app = app_for(seed["tenant_a"])
        saved = await _request(
            app,
            "POST",
            "/api/v1/resource/reporting.Report",
            {
                "title": f"Widgets {tenant_id}",
                "kind": "builder",
                "entity_key": WIDGET,
                "definition": _definition(),
                "allowed_roles": [],
            },
        )
        assert saved.status_code == 201, saved.text
        report = saved.json()
        run_id = await _finished_run(admin, app, tenant_id, {"report_id": report["id"]})
        await admin.execute(
            "UPDATE meta.field SET permlevel = 1 WHERE entity_key = $1 AND fieldname = 'status'",
            WIDGET,
        )
        invalidate_all_cached()
        assert not await _can_download(app, run_id)
        edited = await _request(
            app,
            "PATCH",
            f"/api/v1/resource/reporting.Report/{report['id']}",
            {"definition": {"fields": ["widget_name"]}, "version": report["version"]},
        )
        assert edited.status_code == 200, edited.text
        assert not await _can_download(app, run_id)
        # Ordered again, the report leaves the field out.
        again = await _finished_run(admin, app, tenant_id, {"report_id": report["id"]})
        assert await _can_download(app, again)
        # Whom the report is closed to has no file of it either.
        await admin.execute(
            "UPDATE reporting.report SET allowed_roles = '[\"Sales Manager\"]' WHERE id = $1",
            UUID(report["id"]),
        )
        assert not await _can_download(app, again)
    finally:
        await admin.execute("UPDATE meta.field SET permlevel = 0 WHERE entity_key = $1", WIDGET)
        invalidate_all_cached()
        await admin.close()


async def test_the_file_holds_the_report_whose_rights_were_checked(
    seed: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The worker looks the report up once: an edit in between changes nothing."""
    from erp_reporting import access

    admin = await _admin()
    try:
        tenant_id = seed["tenant_a"]["tenant_id"]
        await make_widget(admin, tenant_id, "Acme", status="Active")
        app = app_for(seed["tenant_a"])
        saved = await _request(
            app,
            "POST",
            "/api/v1/resource/reporting.Report",
            {
                "title": f"Widgets {tenant_id}",
                "kind": "builder",
                "entity_key": WIDGET,
                "definition": {"fields": ["widget_name"]},
                "allowed_roles": [],
            },
        )
        assert saved.status_code == 201, saved.text
        check = access.require_export

        async def _checked_then_edited(engine: Any, source: Any) -> None:
            await check(engine, source)
            await admin.execute(
                "UPDATE reporting.report SET definition = $2 WHERE id = $1",
                UUID(saved.json()["id"]),
                '{"fields": ["status"]}',
            )

        ordered = await _request(
            app,
            "POST",
            RUNS,
            {"kind": "export", "format": "csv", "report_id": saved.json()["id"]},
        )
        assert ordered.status_code == 202, ordered.text
        run_id = UUID(ordered.json()["run_id"])
        monkeypatch.setattr(access, "require_export", _checked_then_edited)
        files: list[bytes] = []
        outcome = await _render(admin, tenant_id, run_id, files)
        assert outcome["status"] == "done", outcome
        assert files[0].decode("utf-8-sig").splitlines() == ["widget_name", "Acme"]
        shown = await admin.fetchval(
            "SELECT shown->'definition' FROM reporting.run_content WHERE run_id = $1", run_id
        )
        assert json.loads(shown) == {"fields": ["widget_name"]}
    finally:
        await admin.close()


async def test_runs_are_not_changed_or_read_by_others_through_the_record_api(
    seed: dict[str, Any],
) -> None:
    """The reporting API and the worker write them; the record API shows one's own."""
    maker = app_for(seed["seller"], ("Sales Manager",))
    colleague = app_for(seed["tenant_a"], ("Sales Manager",))
    administrator = app_for(seed["tenant_a"])
    ordered = await _request(
        maker,
        "POST",
        RUNS,
        {"kind": "export", "format": "csv", "entity_key": WIDGET, "definition": _definition()},
    )
    assert ordered.status_code == 202, ordered.text
    records = "/api/v1/resource/reporting.ReportRun"
    record = f"{records}/{ordered.json()['run_id']}"

    assert (await _request(maker, "GET", record)).status_code == 200
    assert (await _request(administrator, "GET", record)).status_code == 200
    assert (await _request(colleague, "GET", record)).status_code == 404
    assert (await _request(colleague, "GET", records)).json()["items"] == []
    version = (await _request(maker, "GET", record)).json()["version"]
    for app in (maker, colleague, administrator):
        changed = await _request(
            app, "PATCH", record, {"entity_key": "crm.Customer", "version": version}
        )
        assert changed.status_code in (403, 404), changed.text
        gone = await _request(app, "DELETE", record, {"version": version})
        assert gone.status_code in (403, 404), gone.text
        made = await _request(app, "POST", records, {"entity_key": WIDGET, "kind": "run"})
        assert made.status_code == 403, made.text


async def test_a_right_to_export_own_records_gives_no_report_file(seed: dict[str, Any]) -> None:
    """A report has no way to stop at them, at the order and at the download."""
    from erp_core.metadata.compiler import invalidate_all_cached

    admin = await _admin()
    try:
        tenant_id = seed["tenant_a"]["tenant_id"]
        await make_widget(admin, tenant_id, "Theirs")
        # Reads everything by one role, exports only what is theirs by the other.
        app = app_for(seed["seller"], ("Sales User", "Sales Manager"))
        await admin.execute(
            "UPDATE core.role SET name = 'Sales Manager' WHERE id IN"
            " (SELECT role_id FROM core.user_role WHERE user_id = $1)",
            seed["seller"]["user_id"],
        )
        order = {"entity_key": WIDGET, "definition": _definition()}
        run_id = await _finished_run(admin, app, tenant_id, order)
        assert await _can_download(app, run_id)
        await admin.execute(
            "UPDATE meta.permission SET if_owner = TRUE"
            " WHERE entity_key = $1 AND role = 'Sales Manager'",
            WIDGET,
        )
        invalidate_all_cached()
        refused = await _request(app, "POST", RUNS, {"kind": "export", "format": "csv", **order})
        assert refused.status_code == 403, refused.text
        assert not await _can_download(app, run_id)
    finally:
        await admin.execute(
            "UPDATE meta.permission SET if_owner = FALSE WHERE entity_key = $1", WIDGET
        )
        invalidate_all_cached()
        await admin.close()


async def test_a_query_report_needs_the_right_on_every_type_it_reads(
    seed: dict[str, Any],
) -> None:
    from dataclasses import replace

    from erp_core.controllers import ControllerRegistry
    from erp_core.db import EngineTransaction
    from erp_core.hooks import HookRegistry
    from erp_core.sdk import EngineHandle, EngineRegistries
    from erp_reporting import access
    from erp_reporting.query_reports import load_query_report
    from erp_reporting.sources import ReportSource

    query = replace(
        load_query_report("reporting.runs_by_status"),
        entity="exchange_rates.FetchedRate",
        reads=("exchange_rates.FetchedRate",),
    )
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
            assert await access.may_export(engine, ReportSource(query.entity, query=query))
            wider = replace(query, reads=(*query.reads, "masterdata.Currency"))
            assert not await access.may_export(engine, ReportSource(wider.entity, query=wider))
    finally:
        await admin.close()


async def test_who_left_the_tenant_gets_no_file(seed: dict[str, Any]) -> None:
    """Their roles are still there; being a member is a question of its own."""
    admin = await _admin()
    try:
        tenant_id = seed["tenant_a"]["tenant_id"]
        ordered = await _request(
            app_for(seed["tenant_a"]),
            "POST",
            RUNS,
            {"kind": "export", "format": "csv", "entity_key": WIDGET, "definition": _definition()},
        )
        run_id = UUID(ordered.json()["run_id"])
        await admin.execute(
            "INSERT INTO core.tenant_member (tenant_id, user_id, is_active, deactivated_at)"
            " VALUES ($1, $2, FALSE, now()) ON CONFLICT (tenant_id, user_id)"
            " DO UPDATE SET is_active = FALSE, deactivated_at = now()",
            tenant_id,
            seed["tenant_a"]["user_id"],
        )
        files: list[bytes] = []
        outcome = await _render(admin, tenant_id, run_id, files)
        assert outcome["status"] == "failed", outcome
        assert outcome["error"] == "You no longer have the rights this report needs."
        assert files == []
    finally:
        await admin.close()


async def _render(
    admin: asyncpg.Connection, tenant_id: UUID, run_id: UUID, files: list[bytes]
) -> dict[str, Any]:
    """Let the worker's code write the run's file into ``files`` instead of S3."""
    from erp_reporting import jobs as reporting_jobs

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(reporting_jobs, "s3_settings_from_env", lambda: None)
        patch.setattr(
            reporting_jobs, "upload_result_bytes", lambda _s, _k, data, **_kw: files.append(data)
        )
        outcome, _features = await _run_handler(admin, tenant_id, run_id)
    return outcome
