"""The print job: a row in ``labels.print_job`` and the worker that renders it.

The API pins the finished values, the template and the stock on the row, so
the worker reads no documents and needs no rights: what the requester could
not see is not there. When the job ends the pinned values are removed; the
row stays as the log of who printed what and when.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Final
from uuid import UUID, uuid4

from erp_core import errors
from erp_core.events import WorkerEvent, on_event
from erp_core.jobs import JobRegistry, ScheduleRegistry, scheduled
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
from erp_core.sdk.files import wait_for_files
from erp_core.storage import attachment_key, get_s3_client, s3_settings_from_env

from erp_labels.layout import DOTS_PER_MM, Label, layout_label
from erp_labels.limits import Budget, TooHeavyError
from erp_labels.model import Definition, Stock, parse_definition, parse_stock
from erp_labels.pdf import render_pdf
from erp_labels.service import in_thread
from erp_labels.zpl import render_zpl

__all__ = [
    "CONTENT_TYPES",
    "MODULE",
    "PRINT_EVENT",
    "end_waiting",
    "fail_forgotten",
    "insert_job",
    "print_labels",
    "render",
]

logger = logging.getLogger(__name__)

# Of this module: the worker takes them over when the module registers.
_jobs = JobRegistry()
_schedules = ScheduleRegistry()

MODULE: Final = "labels"
PRINT_EVENT: Final = "labels.print_requested"

#: For the layout and the file. Under the 60 s after which the queue hands a
#: message to a second worker.
RENDER_SECONDS: Final = 40.0
#: Storage that stays silent for this long fails the attempt.
_STORE_SECONDS: Final = 15.0
#: Never reached by the two above; the runner's own safety net.
_HANDLER_SECONDS: Final = 180.0
_ATTEMPTS: Final = 3
#: After this a job is given up. All attempts take a few minutes, the rest is
#: for a queue that is behind or a worker that was down.
WAIT_MINUTES: Final = 30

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
        "error",
        "result_key",
        "result_size",
        "finished_at",
        "modified_at",
        "version",
        "deleted_at",
    ),
)
_JSON_COLUMNS: Final = ("sources", "pinned")
register_document_rules(PRINT_JOB, lifecycle=True, version=True)
# The audit trail is for ever: it records who printed, not the printed values.
audit_table(PRINT_JOB, redact=("pinned",))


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
    budget: Budget,
) -> bytes:
    """Lay out every row once and write the file."""
    scale = DOTS_PER_MM[dpi] if output == "zpl" and dpi else None
    labels: list[tuple[Label, int]] = []
    for values, copies in rows:
        label = layout_label(definition, stock, values, dots_per_mm=scale)
        budget.add(label, values)
        failed = [issue.code for issue in label.issues if issue.level == "error"]
        if failed:
            raise LabelsDoNotFitError(f"a label cannot be printed: {failed[0]}")
        labels.append((label, copies))
    if output == "zpl":
        return render_zpl(labels, stock, dpi or 203, check=budget.check)
    return render_pdf(labels, stock, title=title, start=start, check=budget.check)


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
        records=(),
        entity_key="labels.PrintJob",
        document_id=job_id,
    )
    return job_id


def _failed(reason: str) -> dict[str, Any]:
    """A failure; the client translates the reason (``labels.jobs.error.*``)."""
    return {"status": "failed", "error": reason}


async def _finish(
    connection: Any, job_id: UUID, tenant_id: UUID, values: dict[str, Any], *, was: str
) -> None:
    """End a job that is still in the state ``was``, and forget what it printed."""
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
        where={"status": was, "deleted_at": None},
        tenant_id=tenant_id,
    )


def _store(key: str, data: bytes, content_type: str) -> None:
    settings = s3_settings_from_env()
    get_s3_client(settings, timeout_seconds=_STORE_SECONDS).put_object(
        Bucket=settings.bucket, Key=key, Body=data, ContentType=content_type
    )


async def _produce(job: Any, tenant_id: UUID) -> dict[str, Any]:
    """Render and store the file of a claimed job; returns what the row keeps."""
    pinned = json.loads(job["pinned"])
    output = str(job["format"])
    budget = Budget(
        seconds=RENDER_SECONDS,
        dots_per_mm=DOTS_PER_MM[job["dpi"]] if output == "zpl" else None,
    )

    def work() -> tuple[str, int]:
        data = render(
            parse_definition(pinned["definition"]),
            parse_stock(pinned["stock"]),
            [(row["values"], int(row["copies"])) for row in pinned["rows"]],
            output=output,
            dpi=job["dpi"],
            start=int(pinned["start"]),
            title=str(job["template_title"]),
            budget=budget,
        )
        key = attachment_key(str(tenant_id), "labels", str(job["id"]), f"labels.{output}")
        _store(key, data, CONTENT_TYPES[output])
        return key, len(data)

    # Off the event loop, so the worker keeps its heartbeat while it draws.
    key, size = await in_thread(work, budget)
    return {"status": "done", "result_key": key, "result_size": size}


@on_event(PRINT_EVENT, timeout=_HANDLER_SECONDS, retries=_ATTEMPTS - 1)
async def print_labels(event: WorkerEvent, ctx: Any) -> dict[str, Any]:
    """Render a queued job and store the file.

    The claim (``queued`` -> ``rendering``) makes a redelivered event a
    no-op. Labels that cannot be printed fail the job for good; anything
    else, such as storage that does not answer, rolls the claim back and is
    tried again. The last attempt fails the job, so nobody waits for ever.
    :func:`fail_forgotten` ends what no attempt could end.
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
    try:
        outcome = await _produce(job, tenant_id)
    except TooHeavyError:
        outcome = _failed("too_heavy")
    except (LabelsDoNotFitError, errors.ValidationError) as exc:
        # The message of a validation error can quote the template: log the type.
        reason = exc if isinstance(exc, LabelsDoNotFitError) else type(exc).__name__
        logger.warning("label print job %s cannot be printed: %s", job_id, reason)
        outcome = _failed("not_printable")
    except Exception:
        if event.attempts + 1 < _ATTEMPTS:
            raise
        logger.exception("label print job %s failed in its last attempt", job_id)
        outcome = _failed("no_file")
    await _finish(ctx.connection, job_id, tenant_id, outcome, was="rendering")
    return {"job_id": str(job_id), "status": outcome["status"]}


async def end_waiting(connection: Any, *, tenant_id: UUID) -> None:
    """End every label print of the tenant that has no file yet, and forget its values.

    For anonymization (the ``labels.end_waiting`` feature): labels of another
    document can show the person too, so all of them end. A worker that draws one
    right now holds its row: this waits until the file is there. New prints are
    held off until the caller's transaction ends (``hold_off_erasure``).
    """
    await wait_for_files(connection, tenant_id=tenant_id, module=MODULE)
    rows = await connection.fetch(
        "SELECT id FROM labels.print_job WHERE tenant_id = $1 AND status = 'queued'"
        " AND deleted_at IS NULL ORDER BY id FOR UPDATE",
        tenant_id,
    )
    for row in rows:
        await _finish(connection, row["id"], tenant_id, _failed("expired"), was="queued")


@scheduled(
    "*/10 * * * *",
    name="labels.fail_forgotten",
    queue="default",
    timeout=300.0,
    retries=1,
    base_delay_seconds=60.0,
    backoff="constant",
    registry=_jobs,
    schedule_registry=_schedules,
)
async def fail_forgotten(ctx: Any) -> None:
    """End the jobs that have waited too long, whatever became of their event.

    An attempt that is cut off, by a timeout or because the worker died, is
    rolled back and cannot write down that it failed.
    """
    tenant_id = UUID(str(ctx.tenant_id))
    rows = await ctx.connection.fetch(
        "SELECT id FROM labels.print_job WHERE tenant_id = $1 AND status = 'queued'"
        " AND deleted_at IS NULL AND created_at < now() - make_interval(mins => $2)",
        tenant_id,
        WAIT_MINUTES,
    )
    for row in rows:
        await _finish(ctx.connection, row["id"], tenant_id, _failed("expired"), was="queued")
    if rows:
        logger.warning("%d label print job(s) waited too long and failed", len(rows))
