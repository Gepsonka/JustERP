"""CSV/XLSX import/export tests for the optional module (issues #52, #223).

``POST /api/v1/import_export/import/{entity}`` stores an upload and returns a validation
preview (detected columns, suggested mapping, dry-run validation without
writing); ``POST .../{job_id}/run`` creates/updates each row through the
single write path, so hooks, validation, naming, permission checks, record
rules and audit behave exactly like the API. ``POST /api/v1/import_export/export/{entity}``
pages through the list endpoint and stores a sanitized file. The suite
covers parsing (BOM, delimiters, quoting, empty cells, duplicate headers),
mapping suggestions, dry-run vs real run, the validate-hook acceptance
criterion, permission denial, hidden fields, tenant isolation, formula
injection, zip-bomb guards, update mode, atomicity, and the job lifecycle.
"""

from __future__ import annotations

import io
import os
import uuid
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import asyncpg
import httpx
import pytest
import pytest_asyncio
from erp_core.controllers import ControllerRegistry
from erp_core.data import WriteEvent, write_hooks
from erp_core.db import close_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.errors import ValidationError
from erp_core.hooks import HookRegistry
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.sdk import EngineRegistries
from erp_core.testing import (
    clear_module_enabled_cache,
    create_app,
    create_identity_user,
    delete_identity_user,
)
from erp_import_export import limits, mapping, parse
from fastapi import FastAPI
from scratch import drop_widget, ensure_widget

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")

pytestmark = pytest.mark.db

WIDGET = "t99.Widget"
IMPORT = f"/api/v1/import_export/import/{WIDGET}"
EXPORT = f"/api/v1/import_export/export/{WIDGET}"

CSV_TWO_ROWS = (
    b"Widget name,Email,Status\nAcme Corp,acme@example.com,Active\nBeta Ltd,beta@example.com,Lead\n"
)


async def _make_member(admin: asyncpg.Connection, tag: str, roles: list[str]) -> dict[str, Any]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    email = f"tr52-{tag}-{user_id.hex}@test.example"
    slug = f"t52-{tag}-{tenant_id.hex[:12]}"
    await create_identity_user(admin, user_id, email)
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Transfer52 {tag}",
        slug,
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
    for role in roles:
        await admin.execute(
            "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, $3)",
            uuid.uuid4(),
            tenant_id,
            role,
        )
        role_id = await admin.fetchval(
            "SELECT id FROM core.role WHERE tenant_id = $1 AND name = $2", tenant_id, role
        )
        await admin.execute(
            "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
            tenant_id,
            user_id,
            role_id,
        )
    return {"tenant_id": tenant_id, "user_id": user_id, "roles": roles}


async def _add_user(
    admin: asyncpg.Connection, tenant_id: UUID, tag: str, role: str
) -> dict[str, UUID]:
    user_id = uuid.uuid4()
    await create_identity_user(admin, user_id, f"tr52-{tag}-{user_id.hex}@test.example")
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)',
        user_id,
        tenant_id,
    )
    role_id = await admin.fetchval(
        "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, $3) RETURNING id",
        uuid.uuid4(),
        tenant_id,
        role,
    )
    await admin.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        tenant_id,
        user_id,
        role_id,
    )
    return {"tenant_id": tenant_id, "user_id": user_id}


@pytest_asyncio.fixture
async def seed() -> AsyncIterator[dict[str, Any]]:
    admin = await asyncpg.connect(ADMIN_DSN)
    await ensure_widget(admin)
    tenant_a = await _make_member(admin, "a", ["Tenant Admin"])
    tenant_b = await _make_member(admin, "b", ["Tenant Admin"])
    viewer = await _add_user(admin, tenant_a["tenant_id"], "viewer", "Visitor")
    # Read-only role on the widget: list/reads allowed, writes denied.
    await admin.execute(
        "INSERT INTO meta.permission"
        " (entity_key, role, permlevel, module,"
        "  can_read, can_write, can_create, can_delete, can_submit, can_cancel)"
        " VALUES ('t99.Widget', 'Visitor', 0, 't99', TRUE, FALSE, FALSE, FALSE, FALSE, FALSE)"
    )
    for tenant in (tenant_a, tenant_b):
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, 'import_export', 'enabled')",
            tenant["tenant_id"],
        )
    clear_module_enabled_cache()
    try:
        yield {"tenant_a": tenant_a, "tenant_b": tenant_b, "viewer": viewer}
    finally:
        try:
            await admin.execute(
                "DELETE FROM meta.permission WHERE entity_key = 't99.Widget' AND role = 'Visitor'"
            )
            await admin.execute("UPDATE meta.field SET permlevel = 0 WHERE entity_key = $1", WIDGET)
            await admin.execute(
                "DELETE FROM meta.permission WHERE entity_key = $1 AND permlevel = 1",
                WIDGET,
            )
            for tenant in (tenant_a, tenant_b):
                await admin.execute(
                    "DELETE FROM meta.tenant_module"
                    " WHERE tenant_id = $1 AND module = 'import_export'",
                    tenant["tenant_id"],
                )
                for table in (
                    "import_export.transfer_job",
                    "t99.widget",
                    "core.naming_counter",
                    "events.outbox",
                    "core.user_role",
                    "core.role",
                    "audit.change_log",
                ):
                    await admin.execute(
                        f"DELETE FROM {table} WHERE tenant_id = $1", tenant["tenant_id"]
                    )
                await admin.execute('DELETE FROM core."user" WHERE id = $1', tenant["user_id"])
                await admin.execute("DELETE FROM core.user WHERE id = $1", viewer["user_id"])
                await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant["tenant_id"])
                await delete_identity_user(admin, tenant["user_id"])
            await delete_identity_user(admin, viewer["user_id"])
        finally:
            await drop_widget(admin)
            invalidate_all_cached()
            await admin.close()


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()


def _ctx_for(member: dict[str, Any], roles: tuple[str, ...]) -> RequestContext:
    return RequestContext(
        user_id=str(member["user_id"]),
        tenant_id=str(member["tenant_id"]),
        roles=roles,
        platform_admin=False,
        principal_type="user",
        scopes=(),
    )


def _app_for(
    member: dict[str, Any],
    roles: tuple[str, ...] = ("Tenant Admin",),
    registries: EngineRegistries | None = None,
) -> FastAPI:
    app = create_app()

    def _override() -> RequestContext:
        return _ctx_for(member, roles)

    app.dependency_overrides[get_request_context] = _override
    if registries is not None:
        app.state.engine_registries = registries
    return app


def _widget_registries(hook: Any = None, event: str = "validate") -> EngineRegistries:
    hooks = HookRegistry()
    if hook is not None:
        hooks.register(WIDGET, event, hook)  # type: ignore[arg-type]
    hooks.freeze(module_order=["t99"])
    controllers = ControllerRegistry()
    controllers.freeze(module_order=["t99"])
    return EngineRegistries(
        controllers=controllers, hooks=hooks, order=("t99",), dependencies={"t99": ()}
    )


async def _request(app: FastAPI, method: str, path: str, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


async def _upload(app: FastAPI, payload: bytes, filename: str) -> httpx.Response:
    return await _request(
        app, "POST", IMPORT, files={"file": (filename, payload, "application/octet-stream")}
    )


async def _widget_count(member: dict[str, Any]) -> int:
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        count = await admin.fetchval(
            "SELECT count(*) FROM t99.widget WHERE tenant_id = $1", member["tenant_id"]
        )
        return int(count or 0)
    finally:
        await admin.close()


def _xlsx_bytes(rows: list[list[Any]]) -> bytes:
    from openpyxl import Workbook  # type: ignore[import-untyped]

    workbook = Workbook()
    try:
        sheet = workbook.active
        assert sheet is not None
        for row in rows:
            sheet.append(row)
        buffer = io.BytesIO()
        workbook.save(buffer)
        return buffer.getvalue()
    finally:
        workbook.close()


# ---------------------------------------------------------------------------
# Parsing (no database)
# ---------------------------------------------------------------------------


def test_parse_csv_bom_semicolon_and_quoting() -> None:
    payload = (
        "﻿Widget name;Email;Status\n"
        '"Acme, Corp";acme@example.com;Active\n'
        "Beta;beta@example.com;Lead\n"
    ).encode()
    parsed = parse.parse_file("widgets.csv", payload)
    assert parsed.format == "csv"
    assert parsed.columns == ["Widget name", "Email", "Status"]
    assert parsed.rows[0] == (2, ["Acme, Corp", "acme@example.com", "Active"])


def test_parse_csv_tab_delimiter() -> None:
    payload = b"Widget name\tEmail\nAcme\tacme@example.com\n"
    parsed = parse.parse_file("widgets.csv", payload)
    assert parsed.columns == ["Widget name", "Email"]
    assert parsed.rows[0] == (2, ["Acme", "acme@example.com"])


def test_parse_csv_empty_cells_become_none() -> None:
    parsed = parse.parse_file("w.csv", b"Widget name,Email\nAcme,\n")
    assert parsed.rows[0] == (2, ["Acme", None])


def test_parse_csv_duplicate_headers_rejected() -> None:
    try:
        parse.parse_file("w.csv", b"Email,Email\n")
    except ValidationError as exc:
        assert "duplicate column header" in str(exc)
    else:  # pragma: no cover - the parser must reject duplicates
        raise AssertionError("duplicate headers accepted")


def test_parse_csv_blank_header_rejected() -> None:
    try:
        parse.parse_file("w.csv", b"Widget name,,Email\n")
    except ValidationError as exc:
        assert "blank column header" in str(exc)
    else:  # pragma: no cover - the parser must reject blank headers
        raise AssertionError("blank header accepted")


def test_parse_csv_too_many_columns_rejected(monkeypatch: Any) -> None:
    monkeypatch.setattr(limits, "MAX_IMPORT_COLUMNS", 2)
    try:
        parse.parse_file("w.csv", b"a,b,c\n1,2,3\n")
    except ValidationError as exc:
        assert "column" in str(exc).lower()
    else:  # pragma: no cover - the cap must hold
        raise AssertionError("column cap not enforced")


def test_suggest_mapping_matches_label_then_name() -> None:
    fields = [
        {"name": "widget_name", "label": "Widget name"},
        {"name": "email", "label": "Email"},
        {"name": "status", "label": "Status"},
    ]
    assert mapping.suggest_mapping(["Widget NAME", "EMAIL", "Unmapped"], fields) == {
        "Widget NAME": "widget_name",
        "EMAIL": "email",
        "Unmapped": None,
    }


async def test_the_preview_speaks_the_callers_language(seed: dict[str, Any]) -> None:
    """Columns are found by the label on screen, the English one and the name (#512)."""
    app = _app_for(seed["tenant_a"])
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        named = await _request(
            app,
            "POST",
            "/api/v1/meta/string-overrides",
            json={
                "target": f"{WIDGET}.fields.widget_name.label",
                "language": "hu",
                "value": "Megnevezés",
            },
        )
        assert named.status_code == 201, named.text
        for header, language in (
            ("Megnevezés", "hu"),
            ("Widget name", "hu"),
            ("widget_name", "hu"),
            ("Widget name", "en"),
        ):
            preview = await _request(
                app,
                "POST",
                IMPORT,
                files={"file": ("w.csv", f"{header}\nAcme\n".encode(), "text/csv")},
                headers={"accept-language": language},
            )
            assert preview.status_code == 201, preview.text
            body = preview.json()
            assert body["suggested_mapping"] == {header: "widget_name"}
            [label] = [f["label"] for f in body["fields"] if f["name"] == "widget_name"]
            assert label == ("Megnevezés" if language == "hu" else "Widget name")
    finally:
        await admin.execute(
            "DELETE FROM meta.customization WHERE tenant_id = $1 AND kind = 'string_override'",
            seed["tenant_a"]["tenant_id"],
        )
        await admin.close()


def test_coerce_value_types() -> None:
    from datetime import date
    from decimal import Decimal

    reader = mapping.Reader()
    assert mapping.coerce_value({"name": "n", "type": "int"}, "42", reader) == 42
    assert mapping.coerce_value({"name": "n", "type": "decimal"}, "3.5", reader) == Decimal("3.5")
    assert mapping.coerce_value({"name": "n", "type": "check"}, "yes", reader) is True
    assert mapping.coerce_value({"name": "n", "type": "date"}, "2026-03-04", reader) == date(
        2026, 3, 4
    )
    select_field = {"name": "s", "type": "select", "options": {"choices": ["Active"]}}
    assert mapping.coerce_value(select_field, "Active", reader) == "Active"
    try:
        mapping.coerce_value(select_field, "Bogus", reader)
    except ValueError as exc:
        assert "Bogus" in str(exc)
    else:  # pragma: no cover - unknown choices must fail
        raise AssertionError("unknown select choice accepted")


def test_an_export_quotes_formulas_and_leaves_negative_amounts_alone() -> None:
    data = parse.render_csv(["=Name", "Balance"], [["-A1", "-1250.50"], ["@x", "-3"]])
    assert data.decode("utf-8-sig") == "'=Name,Balance\r\n'-A1,-1250.50\r\n'@x,-3\r\n"


def test_render_csv_bom_and_quoting() -> None:
    data = parse.render_csv(["a", "b"], [["x,y", "'=danger"]])
    assert data.startswith("﻿".encode())
    assert b'"x,y"' in data


def test_xlsx_formulas_are_never_evaluated() -> None:
    # A freshly written workbook has no cached formula results: openpyxl in
    # data-only mode reads None (never a computed value). Imports treat the
    # cell as empty data — formulas are never executed on import either.
    payload = _xlsx_bytes([["Widget name", "Notes"], ["Acme", "=1+1"]])
    parsed = parse.parse_file("w.xlsx", payload)
    assert parsed.format == "xlsx"
    assert parsed.columns == ["Widget name", "Notes"]
    assert parsed.rows[0] == (2, ["Acme", None])


def test_xlsx_wrong_magic_rejected() -> None:
    try:
        parse.parse_file("w.xlsx", b"Widget name\nAcme\n")
    except ValidationError as exc:
        assert "XLSX" in str(exc)
    else:  # pragma: no cover - extension alone must not pass
        raise AssertionError("non-XLSX bytes accepted as .xlsx")


def test_xlsx_uncompressed_cap_rejected(monkeypatch: Any) -> None:
    payload = _xlsx_bytes([["Widget name"], ["Acme"]])
    monkeypatch.setattr(limits, "MAX_XLSX_UNCOMPRESSED_BYTES", 10)
    try:
        parse.parse_file("w.xlsx", payload)
    except ValidationError as exc:
        assert "Uncompressed" in str(exc) or "uncompressed" in str(exc).lower()
    else:  # pragma: no cover - the zip-bomb guard must fire
        raise AssertionError("oversized archive accepted")


def test_render_xlsx_sanitizes_formulas() -> None:
    from openpyxl import load_workbook

    data = parse.render_xlsx(["Notes"], [["=1+1"], ["plain"]])
    assert data[:2] == b"PK"
    workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        sheet = workbook.active
        assert sheet is not None
        values = [row[0].value for row in sheet.iter_rows(min_row=2, values_only=False)]
        assert values[0] == "'=1+1"
        assert values[1] == "plain"
    finally:
        workbook.close()


# ---------------------------------------------------------------------------
# Preview + run (single write path)
# ---------------------------------------------------------------------------


async def test_preview_suggests_mapping_and_dry_runs(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    preview = await _upload(app, CSV_TWO_ROWS, "widgets.csv")
    assert preview.status_code == 201, preview.text
    body = preview.json()
    assert body["columns"] == ["Widget name", "Email", "Status"]
    assert body["suggested_mapping"] == {
        "Widget name": "widget_name",
        "Email": "email",
        "Status": "status",
    }
    assert body["validation"] == {
        "rows_checked": 2,
        "valid": 2,
        "invalid": 0,
        "row_errors": [],
    }
    # The dry run must not write: the preview allocated nothing.
    assert await _widget_count(seed["tenant_a"]) == 0


async def test_run_creates_rows_and_reports_progress(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    job_id = (await _upload(app, CSV_TWO_ROWS, "widgets.csv")).json()["job"]["id"]
    uploaded = (await _request(app, "GET", f"{IMPORT}/{job_id}")).json()
    kept = datetime.fromisoformat(uploaded["expires_at"]) - datetime.fromisoformat(
        uploaded["created_at"]
    )
    assert abs(kept - timedelta(days=limits.RESULT_TTL_DAYS)) < timedelta(minutes=1)
    run = await _request(
        app,
        "POST",
        f"{IMPORT}/{job_id}/run",
        json={
            "column_mapping": {"Widget name": "widget_name", "Email": "email", "Status": "status"}
        },
    )
    assert run.status_code == 200, run.text
    assert run.json()["summary"] == {
        "created": 2,
        "updated": 0,
        "failed": 0,
        "total": 2,
        "truncated_report": False,
    }
    assert await _widget_count(seed["tenant_a"]) == 2

    status = await _request(app, "GET", f"{IMPORT}/{job_id}")
    assert status.status_code == 200
    assert status.json()["status"] == "done"
    assert status.json()["done_rows"] == 2

    listed = await _request(app, "GET", "/api/v1/resource/t99.Widget")
    names = sorted(item["widget_name"] for item in listed.json()["items"])
    assert names == ["Acme Corp", "Beta Ltd"]

    rerun = await _request(app, "POST", f"{IMPORT}/{job_id}/run", json={"column_mapping": {}})
    assert rerun.status_code == 400


async def test_job_bookkeeping_writes_do_not_grow_with_rows(seed: dict[str, Any]) -> None:
    """The transfer job row costs the same few writes for 2 rows as for 40 (#356).

    Each imported row is its own document create (the lifecycle runs per
    row by design); the job record around them is written a fixed number
    of times, never once per row.
    """
    app = _app_for(seed["tenant_a"])
    events: list[WriteEvent] = []

    async def record(event: WriteEvent) -> None:
        events.append(event)

    registration = write_hooks.register("import_export.transfer_job", record, when="after")
    shapes: list[list[tuple[str, int]]] = []
    try:
        for count in (2, 40):
            rows = "".join(
                f"Widget {count}-{index},w{count}-{index}@example.com\n" for index in range(count)
            )
            payload = ("Widget name,Email\n" + rows).encode()
            events.clear()
            job_id = (await _upload(app, payload, "w.csv")).json()["job"]["id"]
            run = await _request(
                app,
                "POST",
                f"{IMPORT}/{job_id}/run",
                json={"column_mapping": {"Widget name": "widget_name", "Email": "email"}},
            )
            assert run.status_code == 200, run.text
            assert run.json()["summary"]["created"] == count
            shapes.append([(event.op, len(event.changes)) for event in events])
    finally:
        registration.remove()
    assert shapes[0] == shapes[1]
    assert shapes[0] == [("insert", 1), ("update", 1), ("update", 1)]
    assert await _widget_count(seed["tenant_a"]) == 42


async def test_validate_hook_rejects_row_like_the_api(seed: dict[str, Any]) -> None:
    async def _reject_inactive(doc: dict[str, Any], ctx: Any) -> None:
        if doc.get("status") == "Inactive":
            raise ValidationError(
                "inactive widgets need approval",
                field_errors=[{"field": "status", "message": "inactive widgets need approval"}],
            )

    app = _app_for(seed["tenant_a"], registries=_widget_registries(_reject_inactive))
    payload = (
        b"Widget name,Email,Status\nAcme,acme@example.com,Active\nOld,old@example.com,Inactive\n"
    )
    preview = (await _upload(app, payload, "w.csv")).json()
    assert preview["validation"]["valid"] == 1
    assert preview["validation"]["invalid"] == 1
    row_errors = preview["validation"]["row_errors"]
    assert row_errors[0]["row"] == 3
    assert "inactive widgets need approval" in row_errors[0]["errors"][0]["message"]

    job_id = preview["job"]["id"]
    run = await _request(
        app,
        "POST",
        f"{IMPORT}/{job_id}/run",
        json={"column_mapping": preview["suggested_mapping"]},
    )
    assert run.status_code == 200, run.text
    assert run.json()["summary"]["created"] == 1
    assert run.json()["summary"]["failed"] == 1
    assert run.json()["has_error_report"] is True

    report = await _request(app, "GET", f"{IMPORT}/{job_id}/errors")
    assert report.status_code == 200
    text = report.text
    assert "inactive widgets need approval" in text
    assert "status" in text
    # The report carries the failed row plus row/field/message — nothing else.
    assert "Beta" not in text
    assert await _widget_count(seed["tenant_a"]) == 1

    # The same hook rejects a direct API create: one write path.
    direct = await _request(
        app,
        "POST",
        "/api/v1/resource/t99.Widget",
        json={"widget_name": "Nope", "status": "Inactive"},
    )
    assert direct.status_code == 400


async def test_update_mode_matches_by_key(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    job_id = (await _upload(app, CSV_TWO_ROWS, "w.csv")).json()["job"]["id"]
    await _request(
        app,
        "POST",
        f"{IMPORT}/{job_id}/run",
        json={
            "column_mapping": {"Widget name": "widget_name", "Email": "email", "Status": "status"}
        },
    )
    update_csv = b"Email,Phone\nacme@example.com,+100\nnobody@example.com,+200\n"
    update_id = (await _upload(app, update_csv, "u.csv")).json()["job"]["id"]
    run = await _request(
        app,
        "POST",
        f"{IMPORT}/{update_id}/run",
        json={
            "column_mapping": {"Email": "email", "Phone": "phone"},
            "mode": "update",
            "key_field": "email",
        },
    )
    assert run.status_code == 200, run.text
    assert run.json()["summary"]["updated"] == 1
    assert run.json()["summary"]["failed"] == 1

    listed = await _request(app, "GET", "/api/v1/resource/t99.Widget")
    phones = {
        item["email"]: item["phone"] for item in listed.json()["items"] if item["email"] is not None
    }
    assert phones["acme@example.com"] == "+100"

    # An empty cell keeps the value: it is no request to empty the field (#449).
    blank_csv = b"Email,Phone,Name\nacme@example.com,,Renamed\n"
    blank_id = (await _upload(app, blank_csv, "b.csv")).json()["job"]["id"]
    run = await _request(
        app,
        "POST",
        f"{IMPORT}/{blank_id}/run",
        json={
            "column_mapping": {"Email": "email", "Phone": "phone", "Name": "widget_name"},
            "mode": "update",
            "key_field": "email",
        },
    )
    assert run.json()["summary"]["updated"] == 1, run.text
    listed = await _request(app, "GET", "/api/v1/resource/t99.Widget")
    assert {(item["widget_name"], item["phone"]) for item in listed.json()["items"]} >= {
        ("Renamed", "+100")
    }


@pytest.mark.parametrize("field", ["docstatus", "workflow_state"])
@pytest.mark.parametrize("mode", ["create", "update"])
async def test_lifecycle_columns_cannot_be_imported(
    seed: dict[str, Any], field: str, mode: str
) -> None:
    """A file must not submit or approve documents (issue #410)."""
    app = _app_for(seed["tenant_a"])
    await _request(app, "POST", "/api/v1/resource/t99.Widget", json={"widget_name": "Acme"})
    job_id = (await _upload(app, b"Widget name,Status\nAcme,1\n", "widgets.csv")).json()["job"][
        "id"
    ]
    run = await _request(
        app,
        "POST",
        f"{IMPORT}/{job_id}/run",
        json={
            "column_mapping": {"Widget name": "widget_name", "Status": field},
            "mode": mode,
            **({"key_field": "widget_name"} if mode == "update" else {}),
        },
    )
    assert run.status_code == 400, run.text
    listed = await _request(app, "GET", "/api/v1/resource/t99.Widget")
    assert [(item["docstatus"], item["workflow_state"]) for item in listed.json()["items"]] == [
        (0, None)
    ]


async def test_atomic_import_rolls_everything_back(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    payload = b"Widget name,Email\n,missing-name@example.com\nGood,good@example.com\n"
    job_id = (await _upload(app, payload, "w.csv")).json()["job"]["id"]
    run = await _request(
        app,
        "POST",
        f"{IMPORT}/{job_id}/run",
        json={
            "column_mapping": {"Widget name": "widget_name", "Email": "email"},
            "atomic": True,
        },
    )
    assert run.status_code == 400, run.text
    assert await _widget_count(seed["tenant_a"]) == 0

    status = await _request(app, "GET", f"{IMPORT}/{job_id}")
    assert status.json()["status"] in ("preview", "running")


async def test_unknown_mapping_target_rejected(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    job_id = (await _upload(app, CSV_TWO_ROWS, "w.csv")).json()["job"]["id"]
    run = await _request(
        app,
        "POST",
        f"{IMPORT}/{job_id}/run",
        json={"column_mapping": {"Widget name": "no_such_field"}},
    )
    assert run.status_code == 400


async def test_reader_cannot_import(seed: dict[str, Any]) -> None:
    app = _app_for(seed["viewer"], roles=("Visitor",))
    preview = await _upload(app, CSV_TWO_ROWS, "w.csv")
    assert preview.status_code == 403


async def test_hidden_field_neither_exported_nor_importable(seed: dict[str, Any]) -> None:
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.execute(
            "UPDATE meta.field SET permlevel = 1 WHERE entity_key = $1 AND fieldname = 'notes'",
            WIDGET,
        )
        invalidate_all_cached()
        app = _app_for(seed["tenant_a"])
        created = await _request(
            app,
            "POST",
            "/api/v1/resource/t99.Widget",
            json={"widget_name": "Secret", "notes": "hidden"},
        )
        assert created.status_code in (201, 400)

        export = await _request(app, "POST", EXPORT, json={"format": "csv"})
        assert export.status_code == 201, export.text
        download = await _request(app, "GET", f"{EXPORT}/{export.json()['job_id']}/download")
        assert download.status_code == 200
        header = download.text.splitlines()[0]
        assert "notes" not in header.lower()

        job_id = (await _upload(app, CSV_TWO_ROWS, "w.csv")).json()["job"]["id"]
        run = await _request(
            app,
            "POST",
            f"{IMPORT}/{job_id}/run",
            json={
                "column_mapping": {
                    "Widget name": "widget_name",
                    "Email": "email",
                    "Status": "notes",
                }
            },
        )
        assert run.status_code == 400
    finally:
        await admin.execute("UPDATE meta.field SET permlevel = 0 WHERE entity_key = $1", WIDGET)
        invalidate_all_cached()
        await admin.close()


async def test_jobs_are_tenant_isolated(seed: dict[str, Any]) -> None:
    app_a = _app_for(seed["tenant_a"])
    app_b = _app_for(seed["tenant_b"])
    job_id = (await _upload(app_a, CSV_TWO_ROWS, "w.csv")).json()["job"]["id"]

    assert (await _request(app_b, "GET", f"{IMPORT}/{job_id}")).status_code == 404
    assert (await _request(app_b, "GET", f"{IMPORT}/{job_id}/errors")).status_code == 404

    export = await _request(app_a, "POST", EXPORT, json={"format": "csv"})
    export_id = export.json()["job_id"]
    other = await _request(app_b, "GET", f"{EXPORT}/{export_id}/download")
    assert other.status_code == 404


async def test_only_requester_or_admin_downloads(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    export = await _request(app, "POST", EXPORT, json={"format": "csv"})
    export_id = export.json()["job_id"]

    viewer_app = _app_for(seed["viewer"], roles=("Visitor",))
    assert (await _request(viewer_app, "GET", f"{EXPORT}/{export_id}/download")).status_code == 404
    assert (await _request(app, "GET", f"{EXPORT}/{export_id}/download")).status_code == 200


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------


async def test_export_csv_respects_filters_and_sanitizes(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    await _request(app, "POST", "/api/v1/resource/t99.Widget", json={"widget_name": "Acme"})
    await _request(
        app,
        "POST",
        "/api/v1/resource/t99.Widget",
        json={"widget_name": '=HYPERLINK("http://evil.example")', "status": "Active"},
    )
    export = await _request(
        app,
        "POST",
        EXPORT,
        json={"format": "csv", "columns": ["widget_name", "status"], "limit": 100},
    )
    assert export.status_code == 201, export.text
    body = export.json()
    assert body["summary"]["rows"] == 2
    assert body["summary"]["format"] == "csv"

    download = await _request(app, "GET", f"{EXPORT}/{body['job_id']}/download")
    assert download.status_code == 200
    assert download.headers["content-type"].startswith("text/csv")
    lines = download.text.lstrip("﻿").splitlines()
    assert lines[0] == "widget_name,status"
    # Formula-injection guard: the cell is prefixed so sheets never execute it.
    assert "'=HYPERLINK" in download.text


async def test_export_xlsx_download(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    await _request(app, "POST", "/api/v1/resource/t99.Widget", json={"widget_name": "Acme"})
    export = await _request(app, "POST", EXPORT, json={"format": "xlsx"})
    assert export.status_code == 201, export.text
    download = await _request(app, "GET", f"{EXPORT}/{export.json()['job_id']}/download")
    assert download.status_code == 200
    assert download.content[:2] == b"PK"


async def test_export_rejects_bad_format_and_limit(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    assert (await _request(app, "POST", EXPORT, json={"format": "pdf"})).status_code == 400
    assert (await _request(app, "POST", EXPORT, json={"limit": 0})).status_code == 400
    assert (
        await _request(app, "POST", EXPORT, json={"columns": ["no_such_field"]})
    ).status_code == 400


async def test_reader_cannot_export_without_read_right(seed: dict[str, Any]) -> None:
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.execute(
            "UPDATE meta.permission SET can_read = FALSE"
            " WHERE entity_key = 't99.Widget' AND role = 'Visitor'"
        )
        invalidate_all_cached()
        viewer_app = _app_for(seed["viewer"], roles=("Visitor",))
        assert (
            await _request(viewer_app, "POST", EXPORT, json={"format": "csv"})
        ).status_code == 403
    finally:
        await admin.execute(
            "UPDATE meta.permission SET can_read = TRUE"
            " WHERE entity_key = 't99.Widget' AND role = 'Visitor'"
        )
        invalidate_all_cached()
        await admin.close()


async def test_import_xlsx_end_to_end(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    payload = _xlsx_bytes([["Widget name", "Email"], ["Xlsx Corp", "xlsx@example.com"]])
    preview = await _upload(app, payload, "widgets.xlsx")
    assert preview.status_code == 201, preview.text
    assert preview.json()["validation"]["valid"] == 1
    run = await _request(
        app,
        "POST",
        f"{IMPORT}/{preview.json()['job']['id']}/run",
        json={"column_mapping": preview.json()["suggested_mapping"]},
    )
    assert run.status_code == 200, run.text
    assert run.json()["summary"]["created"] == 1
    assert await _widget_count(seed["tenant_a"]) == 1


async def test_upload_rejects_wrong_extension_content(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    forged = await _upload(app, b"Widget name\nAcme\n", "evil.xlsx")
    assert forged.status_code == 400


async def test_update_mode_coerces_typed_columns(seed: dict[str, Any]) -> None:
    """Update-mode imports share the PATCH coercion (issue #277, item 2).

    Updating only ``rate`` leaves the stored ``rate_date`` string in the
    merged document: without the shared coercion the write fails, and an
    out-of-range value is a field-named 400 instead of a 500.
    """
    admin = await asyncpg.connect(ADMIN_DSN)
    tenant_id = seed["tenant_a"]["tenant_id"]
    try:
        await admin.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state)"
            " VALUES ($1, 'masterdata', 'enabled')",
            tenant_id,
        )
        clear_module_enabled_cache()
        invalidate_all_cached()
        app = _app_for(seed["tenant_a"])
        usd = (
            await _request(
                app,
                "POST",
                "/api/v1/resource/masterdata.Currency",
                json={"code": "USD", "currency_name": "US Dollar"},
            )
        ).json()
        eur = (
            await _request(
                app,
                "POST",
                "/api/v1/resource/masterdata.Currency",
                json={"code": "EUR", "currency_name": "Euro"},
            )
        ).json()
        rate = (
            await _request(
                app,
                "POST",
                "/api/v1/resource/masterdata.CurrencyRate",
                json={
                    "from_currency": usd["id"],
                    "to_currency": eur["id"],
                    "rate_date": "2026-03-01",
                    "rate": "0.90",
                    "source": "ECB",
                },
            )
        ).json()
        payload = b"Source,Rate\nECB,0.95\n"
        upload = await _request(
            app,
            "POST",
            "/api/v1/import_export/import/masterdata.CurrencyRate",
            files={"file": ("rates.csv", payload, "application/octet-stream")},
        )
        assert upload.status_code == 201, upload.text
        job_id = upload.json()["job"]["id"]
        run = await _request(
            app,
            "POST",
            f"/api/v1/import_export/import/masterdata.CurrencyRate/{job_id}/run",
            json={
                "column_mapping": {"Source": "source", "Rate": "rate"},
                "mode": "update",
                "key_field": "source",
            },
        )
        assert run.status_code == 200, run.text
        assert run.json()["summary"]["updated"] == 1
        reread = (
            await _request(app, "GET", f"/api/v1/resource/masterdata.CurrencyRate/{rate['id']}")
        ).json()
        assert reread["rate"] == "0.95"
        assert reread["rate_date"] == "2026-03-01"

        bad = b"Source,Rate\nECB,1e999999999\n"
        bad_upload = await _request(
            app,
            "POST",
            "/api/v1/import_export/import/masterdata.CurrencyRate",
            files={"file": ("bad.csv", bad, "application/octet-stream")},
        )
        assert bad_upload.status_code == 201, bad_upload.text
        bad_id = bad_upload.json()["job"]["id"]
        bad_run = await _request(
            app,
            "POST",
            f"/api/v1/import_export/import/masterdata.CurrencyRate/{bad_id}/run",
            json={
                "column_mapping": {"Source": "source", "Rate": "rate"},
                "mode": "update",
                "key_field": "source",
            },
        )
        assert bad_run.status_code == 200, bad_run.text
        assert bad_run.json()["summary"]["failed"] == 1
        report = await _request(
            app, "GET", f"/api/v1/import_export/import/masterdata.CurrencyRate/{bad_id}/errors"
        )
        assert report.status_code == 200, report.text
        assert "rate" in report.text, report.text
    finally:
        try:
            for table in ("masterdata.currency_rate", "masterdata.currency"):
                await admin.execute(f"DELETE FROM {table} WHERE tenant_id = $1", tenant_id)
            await admin.execute(
                "DELETE FROM meta.tenant_module WHERE tenant_id = $1 AND module = 'masterdata'",
                tenant_id,
            )
        finally:
            clear_module_enabled_cache()
            invalidate_all_cached()
            await admin.close()
