"""The print job: a row in ``labels.print_job`` and the worker that renders it.

The API pins the finished values, the template and the stock on the row, so
the worker reads no documents and needs no rights: what the requester could
not see is not there. When the job ends the pinned values are removed; the
row stays as the log of who printed what and when.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Final
from uuid import UUID, uuid4

from erp_core.events import WorkerEvent, on_event
from erp_core.outbox import emit_event
from erp_core.sdk import (
    NOW,
    Increment,
    Table,
    audit_table,
    insert,
    register_document_rules,
    update,
)
from erp_core.storage import attachment_key, get_s3_client, s3_settings_from_env

from erp_labels.layout import DOTS_PER_MM, Label, layout_label
from erp_labels.model import Definition, Stock, parse_definition, parse_stock
from erp_labels.pdf import render_pdf
from erp_labels.zpl import render_zpl

__all__ = ["CONTENT_TYPES", "PRINT_EVENT", "insert_job", "print_labels", "render"]

logger = logging.getLogger(__name__)

PRINT_EVENT: Final = "labels.print_requested"

CONTENT_TYPES: Final[dict[str, str]] = {
    "pdf": "application/pdf",
    "zpl": "application/octet-stream",
}

PRINT_JOB: Final = Table(
    "labels.print_job",
    columns=(
        "name",
        "requested_by",
        "entity_key",
        "document_ids",
        "sources",
        "template_key",
        "template_title",
        "stock_title",
        "format",
        "dpi",
        "label_count",
        "status",
        "pinned",
        "warnings",
        "error",
        "result_key",
        "result_size",
        "finished_at",
        "modified_at",
        "version",
        "deleted_at",
    ),
)
_JSON_COLUMNS: Final = ("sources", "warnings", "pinned")
register_document_rules(PRINT_JOB, lifecycle=True, version=True)
audit_table(PRINT_JOB)


class LabelsDoNotFitError(RuntimeError):
    """The pinned rows no longer give printable labels."""


def render(
    definition: Definition,
    stock: Stock,
    rows: list[tuple[dict[str, str], int]],
    *,
    output: str,
    dpi: int | None,
    start: int,
    title: str,
) -> bytes:
    """Lay out every row once and write the file."""
    scale = DOTS_PER_MM[dpi] if output == "zpl" and dpi else None
    labels: list[tuple[Label, int]] = []
    for values, copies in rows:
        label = layout_label(definition, stock, values, dots_per_mm=scale)
        failed = [issue.code for issue in label.issues if issue.level == "error"]
        if failed:
            raise LabelsDoNotFitError(f"a label cannot be printed: {failed[0]}")
        labels.append((label, copies))
    if output == "zpl":
        return render_zpl(labels, stock, dpi or 203)
    return render_pdf(labels, stock, title=title, start=start)


async def insert_job(
    connection: Any, *, tenant_id: UUID, user_id: UUID, values: dict[str, Any]
) -> UUID:
    """Queue a job: the row and the event that wakes the worker, together."""
    row = await insert(
        connection,
        PRINT_JOB,
        {
            **values,
            **{name: json.dumps(values[name]) for name in _JSON_COLUMNS},
            "name": f"LABELS-{uuid4().hex}",
            "requested_by": user_id,
            "status": "queued",
        },
        tenant_id=tenant_id,
    )
    job_id = UUID(str(row["id"]))
    await emit_event(
        connection,
        tenant_id=tenant_id,
        event_type=PRINT_EVENT,
        payload={"job_id": str(job_id)},
        entity_key="labels.PrintJob",
        document_id=job_id,
    )
    return job_id


async def _finish(connection: Any, job_id: UUID, tenant_id: UUID, values: dict[str, Any]) -> None:
    await update(
        connection,
        PRINT_JOB,
        job_id,
        {
            **values,
            "pinned": "{}",
            "finished_at": NOW,
            "modified_at": NOW,
            "version": Increment(1),
        },
        where={"status": "rendering"},
        tenant_id=tenant_id,
    )


def _store(key: str, data: bytes, content_type: str) -> None:
    settings = s3_settings_from_env()
    get_s3_client(settings).put_object(
        Bucket=settings.bucket, Key=key, Body=data, ContentType=content_type
    )


@on_event(PRINT_EVENT, timeout=300.0, retries=2)
async def print_labels(event: WorkerEvent, ctx: Any) -> dict[str, Any]:
    """Render a queued job and store the file.

    The claim (``queued`` -> ``rendering``) makes a redelivered event a
    no-op. A label that cannot be printed fails the job for good; anything
    else, such as storage that does not answer, rolls the claim back and is
    tried again.
    """
    job_id, tenant_id = UUID(str(event.payload["job_id"])), UUID(str(ctx.tenant_id))
    job = await update(
        ctx.connection,
        PRINT_JOB,
        job_id,
        {"status": "rendering", "modified_at": NOW, "version": Increment(1)},
        where={"status": "queued", "deleted_at": None},
        tenant_id=tenant_id,
    )
    if job is None:
        logger.info("label print job %s is already taken or finished", job_id)
        return {"skipped": "already_claimed"}
    pinned = json.loads(job["pinned"])
    output = str(job["format"])
    try:
        # Rendering is pure computation: off the event loop, so the worker
        # keeps its heartbeat while it draws thousands of labels.
        data = await asyncio.to_thread(
            render,
            parse_definition(pinned["definition"]),
            parse_stock(pinned["stock"]),
            [(row["values"], int(row["copies"])) for row in pinned["rows"]],
            output=output,
            dpi=job["dpi"],
            start=int(pinned["start"]),
            title=str(job["template_title"]),
        )
    except LabelsDoNotFitError as exc:
        await _finish(
            ctx.connection, job_id, tenant_id, {"status": "failed", "error": str(exc)[:2000]}
        )
        logger.warning("label print job %s failed: %s", job_id, exc)
        return {"job_id": str(job_id), "status": "failed"}
    key = attachment_key(str(tenant_id), "labels", str(job_id), f"labels.{output}")
    await asyncio.to_thread(_store, key, data, CONTENT_TYPES[output])
    await _finish(
        ctx.connection,
        job_id,
        tenant_id,
        {"status": "done", "result_key": key, "result_size": len(data)},
    )
    return {"job_id": str(job_id), "status": "done", "size": len(data)}
