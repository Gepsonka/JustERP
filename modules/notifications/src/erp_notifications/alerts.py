"""Platform events an administrator must hear about (issue #424).

``core.workflow_invalid``: a module upgrade left the tenant's own approval
workflow invalid, so the entity's documents cannot be submitted, cancelled or
moved until someone fixes it. ``core.workflow_steps_offered``: the module's
workflow gained steps that the tenant's own copy lacks; nothing stops. Every
Tenant Admin gets one in-app message.
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from erp_core import errors
from erp_core.events import EventHandlerRegistry, WorkerEvent, on_event
from erp_core.i18n import kernel_translate
from erp_core.metadata.customizations import WORKFLOW_INVALID_EVENT, WORKFLOW_STEPS_EVENT

from erp_notifications.service import CHANNEL_IN_APP, notify

logger = logging.getLogger(__name__)

__all__ = ["announce_workflow_steps", "handlers", "warn_invalid_workflow"]

#: Module-local registry, loaded through ``ctx.jobs.load`` like the jobs.
handlers = EventHandlerRegistry()


@on_event(WORKFLOW_INVALID_EVENT, registry=handlers)
async def warn_invalid_workflow(event: WorkerEvent, ctx: Any) -> dict[str, Any]:
    """Tell every Tenant Admin which workflow blocks its documents, and why."""
    return await _tell_administrators(
        ctx,
        title="workflow.invalid.title",
        message="error.code.workflow_invalid",
        args={
            "entity": str(event.payload.get("entity")),
            "problem": str(event.payload.get("reason")),
        },
    )


@on_event(WORKFLOW_STEPS_EVENT, registry=handlers)
async def announce_workflow_steps(event: WorkerEvent, ctx: Any) -> dict[str, Any]:
    """Tell every Tenant Admin which steps the module's workflow gained."""
    return await _tell_administrators(
        ctx,
        title="workflow.offers.title",
        message="workflow.offers.message",
        args={
            "entity": str(event.payload.get("entity")),
            "steps": ", ".join(str(step) for step in event.payload.get("steps") or []),
        },
    )


async def _tell_administrators(
    ctx: Any, *, title: str, message: str, args: dict[str, Any]
) -> dict[str, Any]:
    """One in-app message to every Tenant Admin, in the company's language."""
    tenant_id = UUID(str(ctx.tenant_id))
    language = str(
        await ctx.connection.fetchval(
            "SELECT default_language FROM core.tenant WHERE id = $1", tenant_id
        )
        or "en"
    )
    try:
        result = await notify(
            ctx.connection,
            tenant_id=tenant_id,
            template="admin_warning",
            context={
                "title": kernel_translate(title, language=language, args=args),
                "message": kernel_translate(message, language=language, args=args),
            },
            role="Tenant Admin",
            channels=[CHANNEL_IN_APP],
        )
    except errors.ValidationError as exc:
        # No administrator to tell: a retry would not find one either.
        logger.warning("nobody told about a workflow of tenant %s: %s", tenant_id, exc)
        return {"notified": 0}
    return {"notified": len(result.ids)}
