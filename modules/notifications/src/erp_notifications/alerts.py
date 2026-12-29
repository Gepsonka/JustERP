"""Platform events an administrator must hear about (issue #424).

``core.workflow_invalid``: a module upgrade left the tenant's own approval
workflow invalid, so the entity's documents cannot be submitted, cancelled or
moved until someone fixes it. ``core.workflow_steps_offered``: the module's
workflow gained steps that the tenant's own copy lacks; nothing stops. Every
Tenant Admin gets one in-app message.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any
from uuid import UUID

from erp_core import errors
from erp_core.custom_entities.applied import entity_facts
from erp_core.events import EventHandlerRegistry, WorkerEvent, on_event
from erp_core.i18n import LocalizedText, Message, kernel_translate
from erp_core.i18n.metadata_labels import label_catalogs, label_path_for_entity, resolve_label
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
        entity=str(event.payload["entity"]),
        args={"problem": _problem(event.payload["problem"])},
    )


def _problem(payload: Mapping[str, Any]) -> LocalizedText:
    """What is wrong, as the event carries it."""
    messages = [Message(item["key"], item["args"]) for item in payload["messages"]]
    return LocalizedText(payload["source"], messages)


@on_event(WORKFLOW_STEPS_EVENT, registry=handlers)
async def announce_workflow_steps(event: WorkerEvent, ctx: Any) -> dict[str, Any]:
    """Tell every Tenant Admin which steps the module's workflow gained."""
    return await _tell_administrators(
        ctx,
        title="workflow.offers.title",
        message="workflow.offers.message",
        entity=str(event.payload["entity"]),
        args={"steps": LocalizedText(", ".join(event.payload["steps"]))},
    )


async def _tell_administrators(
    ctx: Any, *, title: str, message: str, entity: str, args: Mapping[str, LocalizedText]
) -> dict[str, Any]:
    """One in-app message to every Tenant Admin, in the company's language."""
    tenant_id = UUID(str(ctx.tenant_id))
    language = str(
        await ctx.connection.fetchval(
            "SELECT default_language FROM core.tenant WHERE id = $1", tenant_id
        )
        or "en"
    )
    texts = {name: value.text(language) for name, value in args.items()}
    texts["entity"] = await _entity_label(ctx.connection, tenant_id, entity, language)
    try:
        result = await notify(
            ctx.connection,
            tenant_id=tenant_id,
            template="admin_warning",
            context={
                "title": kernel_translate(title, language=language, args=texts),
                "message": kernel_translate(message, language=language, args=texts),
            },
            role="Tenant Admin",
            channels=[CHANNEL_IN_APP],
            records=(),
        )
    except errors.ValidationError as exc:
        # No administrator to tell: a retry would not find one either.
        logger.warning("nobody told about a workflow of tenant %s: %s", tenant_id, exc)
        return {"notified": 0}
    return {"notified": len(result.ids)}


async def _entity_label(connection: Any, tenant_id: UUID, entity: str, language: str) -> str:
    """What the company's screens call the entity."""
    facts = await entity_facts(connection, tenant_id=tenant_id, keys=[entity])
    return resolve_label(
        label_path_for_entity(entity),
        facts[entity].label if entity in facts else entity,
        language=language,
        catalogs=label_catalogs(entity, language),
    )
