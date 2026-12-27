"""Who may print invoices, and how much work many of them are (issue #535)."""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_core.data import TenantConnection
from erp_core.db import get_pool
from erp_core.events import HANDLER_SPEC_ATTRIBUTE, WorkerEvent
from erp_core.jobs import RetryPolicy
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.modules.features import invalidate_feature_cache
from erp_core.registries import build_engine_registries
from erp_core.services import get_service_registry, set_service_registry
from erp_core.storage import ensure_bucket, get_s3_client, s3_settings_from_env
from erp_core.testing import clear_module_enabled_cache
from erp_invoicing.fixtures import ensure_default_formats
from erp_invoicing.kinds import PURCHASE_INVOICE, SALES_INVOICE
from erp_printing import api, documents
from erp_printing.jobs import render_batch, render_pdf
from erp_worker.runner import run_event_handler
from fastapi import FastAPI
from invoicing_helpers import api_request, app_for, connect_admin, seed_invoice

pytestmark = pytest.mark.db

PRINTING = "/api/v1/m/printing"
LINES = [
    {"item": f"Chair {number}", "qty": "2", "rate": "10", "tax_rate": "27"} for number in range(5)
]


@pytest_asyncio.fixture
async def db() -> AsyncIterator[asyncpg.Connection]:
    connection = await connect_admin()
    yield connection
    await connection.close()


@pytest.fixture(scope="module")
def storage_bucket() -> None:
    """The configured bucket, created when missing as the API does at startup."""
    settings = s3_settings_from_env()
    if settings.endpoint_url and settings.bucket:
        ensure_bucket(get_s3_client(settings), settings.bucket)


@pytest_asyncio.fixture
async def shop(
    invoicing_tenants: dict[str, Any], db: asyncpg.Connection, storage_bucket: None
) -> AsyncIterator[dict[str, Any]]:
    """The billing tenant with printing and the formats invoicing ships."""
    before, tenant_id = get_service_registry(), invoicing_tenants["tenant_id"]
    await build_engine_registries()
    await db.execute(
        "INSERT INTO meta.tenant_module (tenant_id, module, state)"
        " VALUES ($1, 'printing', 'enabled')",
        tenant_id,
    )
    invalidate_feature_cache(str(tenant_id))
    clear_module_enabled_cache()
    await ensure_default_formats(TenantConnection(db, tenant_id), tenant_id=tenant_id)
    try:
        yield invoicing_tenants
    finally:
        set_service_registry(before)
        for table in ("print_input", "print_batch", "print_log", "print_job", "print_format"):
            await db.execute(f"DELETE FROM printing.{table} WHERE tenant_id = $1", tenant_id)  # noqa: S608


async def _call(app: FastAPI, method: str, path: str, *, status: int, **more: Any) -> Any:
    answer = await api_request(app, method, f"{PRINTING}{path}", **more)
    assert answer.status_code == status, answer.text
    return answer.json()


async def _work(tenant_id: UUID, print_id: str, *, batch: bool) -> None:
    """The worker's attempt at a queued print."""
    handler = render_batch if batch else render_pdf
    spec = getattr(handler, HANDLER_SPEC_ATTRIBUTE)
    await run_event_handler(
        await get_pool(),
        handler_name=handler.__qualname__,
        fn=handler,
        event=WorkerEvent(
            event_id=uuid.uuid4(),
            tenant_id=tenant_id,
            event_type=spec.event_type,
            entity_key=None,
            document_id=UUID(print_id),
            payload={"batch_id" if batch else "job_id": print_id},
            attempts=0,
        ),
        policy=RetryPolicy(max_attempts=spec.max_attempts),
        timeout_seconds=spec.timeout_seconds,
    )


@pytest.mark.parametrize("entity", [SALES_INVOICE, PURCHASE_INVOICE])
@pytest.mark.parametrize(
    ("person", "role"), [("clerk", "Invoicing User"), ("manager", "Invoicing Manager")]
)
async def test_invoicing_roles_print_without_any_other_role(
    shop: dict[str, Any], person: str, role: str, entity: str
) -> None:
    """Choosing, looking, one, many, a list, again, and fetching; the source stays closed."""
    app = app_for(shop["users"][person], (role,))
    admin = app_for(shop["users"]["admin"], ("Tenant Admin",))
    invoice = await seed_invoice(admin, entity, lines=LINES)
    about = {"entity": entity, "document_id": invoice["id"]}
    [offered] = await _call(app, "GET", "/formats/choices", status=200, params=about)
    assert set(offered) == {"id", "title", "is_default"}
    form = f"/formats/{offered['id']}"
    for kind in ("preview", "html"):
        page = await _call(app, "POST", f"{form}/{kind}", status=200, json=about)
        assert invoice["name"] in page["html"]

    for _again in range(2):
        job = await _call(app, "POST", f"{form}/render", status=202, json=about)
        await _work(shop["tenant_id"], job["job_id"], batch=False)
        job = await _call(app, "GET", f"/jobs/{job['job_id']}", status=200)
        assert job["status"] == "done"
        assert job["download_url"]
    many = {"entity": entity, "document_ids": [invoice["id"]], "format_id": offered["id"]}
    for path, body in (("batches", many), ("lists", {"entity": entity})):
        batch = await _call(app, "POST", f"/{path}/render", status=202, json=body)
        await _work(shop["tenant_id"], batch["batch_id"], batch=True)
        batch = await _call(app, "GET", f"/batches/{batch['batch_id']}", status=200)
        assert batch["status"] == "done"
        assert batch["download_url"]

    sample = {"entity": entity, "sample": True}
    await _call(app, "GET", "/formats", status=403)
    await _call(app, "GET", form, status=403)
    await _call(app, "GET", f"{form}/versions", status=403)
    await _call(app, "POST", f"{form}/preview", status=403, json=sample)
    await _call(app, "PATCH", form, status=403, json={"version": 1, "title": "Mine"})


# ---------------------------------------------------------------------------
# Many invoices
# ---------------------------------------------------------------------------
async def _copies(db: asyncpg.Connection, invoice: dict[str, Any], count: int) -> list[str]:
    """Copies of an invoice with its lines and taxes, much faster than writing them."""
    ids = [uuid.uuid4() for _ in range(count)]
    await db.execute(
        "INSERT INTO invoicing.sales_invoice SELECT (jsonb_populate_record(i, jsonb_build_object("
        "'id', c.id, 'name', 'COPY-' || c.id))).*"
        " FROM invoicing.sales_invoice i, unnest($2::uuid[]) AS c (id) WHERE i.id = $1",
        UUID(invoice["id"]),
        ids,
    )
    for table in ("sales_invoice_line", "sales_invoice_tax"):
        await db.execute(
            f"INSERT INTO invoicing.{table} SELECT (jsonb_populate_record(r, jsonb_build_object("  # noqa: S608
            "'id', gen_random_uuid(), 'name', gen_random_uuid(), 'parent_id', c.id))).*"
            f" FROM invoicing.{table} r, unnest($2::uuid[]) AS c (id) WHERE r.parent_id = $1",
            UUID(invoice["id"]),
            ids,
        )
    return [str(item) for item in ids]


async def _finish(db: asyncpg.Connection, batch_id: str) -> None:
    """The batch as the worker leaves it; what it draws does not matter here."""
    await db.execute(
        "UPDATE printing.print_batch SET status = 'done', done_count = total, result_key = 'a.zip',"
        " result_size = 1, result_mime = 'application/zip' WHERE id = $1",
        UUID(batch_id),
    )


@contextmanager
def _asked(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """What the printing routes ask the database from here on, without signing in."""
    queries: list[str] = []
    really, over = api._engine, False

    def _log(query: Any) -> None:
        # The connection goes back to the pool with its loggers.
        if not over:
            queries.append(query.query)

    def _logged(ctx: Any, tx: Any, registries: Any) -> Any:
        tx.connection.add_query_logger(_log)
        return really(ctx, tx, registries)

    with monkeypatch.context() as patched:
        patched.setattr(api, "_engine", _logged)
        yield queries
    over = True


async def test_two_hundred_invoices_take_no_more_queries_than_twenty(
    shop: dict[str, Any], db: asyncpg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = app_for(shop["users"]["clerk"], ("Invoicing User",))
    invoice = await seed_invoice(app, SALES_INVOICE, lines=LINES)
    ids = await _copies(db, invoice, 200)
    # The number of invoices is what differs, not what a first request looks up once.
    counts: list[tuple[int, int]] = []
    for selected in (ids[:2], ids[:20], ids):
        body = {"entity": SALES_INVOICE, "document_ids": selected, "mode": "zip"}
        with _asked(monkeypatch) as ordering:
            batch = await _call(app, "POST", "/batches/render", status=202, json=body)
        kept = await db.fetchval(
            "SELECT content FROM printing.print_input WHERE print_id = $1", UUID(batch["batch_id"])
        )
        rows = json.loads(kept)["rows"]
        assert [row["id"] for row in rows] == selected
        assert all(len(row["lines"]) == len(LINES) and row["tax_breakdown"] for row in rows)
        await _finish(db, batch["batch_id"])
        with _asked(monkeypatch) as asking:
            await _call(app, "GET", f"/batches/{batch['batch_id']}", status=200)
        counts.append((len(ordering), len(asking)))
    _, few, many = counts
    assert many == few
    assert many[0] <= 60
    assert many[1] <= 30
    # The status looks at no invoice: the rights and the ids tell enough.
    assert not [query for query in asking if "sales_invoice_line" in query]

    # One of them gone, and the file is gone at once.
    await db.execute("DELETE FROM invoicing.sales_invoice WHERE id = $1", UUID(ids[150]))
    await _call(app, "GET", f"/batches/{batch['batch_id']}", status=404)


async def test_too_many_lines_are_refused_before_they_are_read(
    shop: dict[str, Any], db: asyncpg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = app_for(shop["users"]["clerk"], ("Invoicing User",))
    invoice = await seed_invoice(app, SALES_INVOICE, lines=LINES)
    ids = await _copies(db, invoice, 3)
    rows = 3 * (len(LINES) + 1)  # one tax rate each
    body = {"entity": SALES_INVOICE, "document_ids": ids}
    monkeypatch.setattr(documents, "MAX_ROWS", rows - 1)
    with _asked(monkeypatch) as queries:
        refused = await _call(app, "POST", "/batches/render", status=400, json=body)
    assert "Select fewer" in refused["detail"]
    about_lines = [query for query in queries if "sales_invoice_line" in query]
    assert len(about_lines) == 1
    assert "count(*)" in about_lines[0]
    monkeypatch.setattr(documents, "MAX_ROWS", rows)
    await _call(app, "POST", "/batches/render", status=202, json=body)


async def test_a_share_that_opened_the_lines_counts_until_it_ends(
    shop: dict[str, Any], db: asyncpg.Connection
) -> None:
    """The role reads invoices without their lines; a share of one shows its lines too."""
    clerk = shop["users"]["clerk"]
    app = app_for(clerk, ("Invoicing User",))
    admin = app_for(shop["users"]["admin"], ("Tenant Admin",))
    ids = [(await seed_invoice(admin, SALES_INVOICE, lines=LINES))["id"] for _ in range(2)]
    change = (
        "UPDATE meta.permission SET can_read = $1 WHERE role = 'Invoicing User'"
        " AND entity_key = 'invoicing.SalesInvoiceLine'"
    )
    await db.execute(change, False)
    invalidate_all_cached()
    try:
        await db.execute(
            "INSERT INTO core.doc_share (tenant_id, entity_key, document_id, shared_with_user_id)"
            " VALUES ($1, $2, $3, $4)",
            shop["tenant_id"],
            SALES_INVOICE,
            UUID(ids[1]),
            clerk["user_id"],
        )
        body = {"entity": SALES_INVOICE, "document_ids": ids}
        batch = await _call(app, "POST", "/batches/render", status=202, json=body)
        kept = await db.fetchval(
            "SELECT content FROM printing.print_input WHERE print_id = $1", UUID(batch["batch_id"])
        )
        plain, shared = json.loads(kept)["rows"]
        assert "item" not in plain["lines"][0]
        assert shared["lines"][0]["item"] == "Chair 0"
        await _finish(db, batch["batch_id"])
        await _call(app, "GET", f"/batches/{batch['batch_id']}", status=200)
        await db.execute("DELETE FROM core.doc_share WHERE document_id = $1", UUID(ids[1]))
        await _call(app, "GET", f"/batches/{batch['batch_id']}", status=404)
    finally:
        await db.execute(change, True)
        await db.execute("DELETE FROM core.doc_share WHERE tenant_id = $1", shop["tenant_id"])
        invalidate_all_cached()
