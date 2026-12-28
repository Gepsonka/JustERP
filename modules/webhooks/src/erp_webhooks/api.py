"""Outbound webhook endpoints (issue #55, ``ARCHITECTURE.md`` §13.4).

Moved into the optional ``webhooks`` module (issue #222): the routes below
are relative — the module registers this router, and the API mounts it at
the stable ``api_prefix`` (``/api/v1/webhooks``) plus the default module
mount (``/api/v1/m/webhooks``).

Tenant Admin only (``webhooks.WebhookSubscription`` grants): the generic
resource API already covers subscription CRUD through metadata, while
this router holds the operations the generic API cannot express —
a secret that is shown once, a live event-type catalog, deliveries, and
the test/redeliver buttons the admin UI offers.
"""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID, uuid4

from erp_core.deps import CurrentContext, TransactionContext
from erp_core.errors import NotFound, ValidationError
from erp_core.permissions import require_permission
from erp_core.sdk import EngineHandle, EngineRegistries, create_document, get_engine_registries
from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from erp_webhooks import catalog, service
from erp_webhooks.catalog import validate_event_types
from erp_webhooks.config import get_webhook_settings
from erp_webhooks.delivery import TEST_EVENT_TYPE, send_job
from erp_webhooks.secrets import key_state
from erp_webhooks.service import SUBSCRIPTION_ENTITY

#: Module router with paths relative to the mount point (``ARCHITECTURE.md``
#: §10.6): authentication, tenant scoping, rate limits and the per-tenant
#: enablement guard come from the mount itself, so routes only declare
#: their own permission grants.
router = APIRouter()

RegistriesContext = Annotated[EngineRegistries, Depends(get_engine_registries)]

ReadGrant = Annotated[CurrentContext, Depends(require_permission(SUBSCRIPTION_ENTITY, "read"))]
CreateGrant = Annotated[CurrentContext, Depends(require_permission(SUBSCRIPTION_ENTITY, "create"))]
WriteGrant = Annotated[CurrentContext, Depends(require_permission(SUBSCRIPTION_ENTITY, "write"))]


class SubscriptionCreate(BaseModel):
    """Create a subscription; the secret comes back once in the response."""

    model_config = {"extra": "forbid"}

    title: str = Field(min_length=1, max_length=200)
    target_url: str = Field(min_length=1, max_length=2048)
    event_types: list[str] = Field(min_length=1, max_length=50)
    active: bool = True


class SubscriptionResponse(BaseModel):
    """A subscription document (never includes secret material)."""

    model_config = {"extra": "ignore"}

    id: str
    title: str | None = None
    target_url: str
    event_types: list[str]
    active: bool


class SecretResponse(BaseModel):
    """A freshly generated secret — shown once, never stored in plain."""

    secret: str


def _engine(
    ctx: CurrentContext, tx: TransactionContext, registries: EngineRegistries
) -> EngineHandle:
    return EngineHandle.for_request(ctx, tx, registries)


def _redact(document: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(document.get("id")),
        "title": document.get("title"),
        "target_url": document.get("target_url"),
        "event_types": list(document.get("event_types") or []),
        "active": bool(document.get("active", True)),
    }


async def _get_subscription_or_404(
    tx: TransactionContext, tenant_id: UUID, subscription_id: UUID
) -> dict[str, Any]:
    subscription = await service.get_subscription(
        tx.connection, tenant_id=tenant_id, subscription_id=subscription_id
    )
    if subscription is None:
        raise NotFound(f"Unknown webhook subscription {subscription_id}")
    return subscription


@router.get("/event-types")
async def list_event_types(ctx: ReadGrant, tx: TransactionContext) -> JSONResponse:
    """Event types the outbox really emits (for the subscription form).

    Standard lifecycle types for every active entity; custom ``ctx.emit``
    events are subscribed by exact name. Tenant-independent catalog data.
    """
    del ctx
    rows = await tx.connection.fetch("SELECT key FROM meta.entity WHERE is_active ORDER BY key")
    entity_keys = [str(row["key"]) for row in rows]
    return JSONResponse(
        content={
            "event_types": catalog.standard_event_types(entity_keys),
            "server_key": key_state(get_webhook_settings()),
        }
    )


@router.post("/subscriptions", status_code=201)
async def create_subscription(
    body: SubscriptionCreate,
    ctx: CreateGrant,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> JSONResponse:
    """Create a subscription and return its secret — shown once."""
    try:
        event_types = validate_event_types(list(body.event_types))
    except ValueError as exc:
        raise ValidationError(f"Invalid event_types: {exc}") from exc
    engine = _engine(ctx, tx, registries)
    document = await create_document(
        engine,
        SUBSCRIPTION_ENTITY,
        {
            "title": body.title,
            "target_url": body.target_url,
            "event_types": event_types,
            "active": body.active,
        },
    )
    subscription_id = UUID(str(document["id"]))
    secret = await service.provision_secret(
        tx.connection,
        tenant_id=UUID(ctx.tenant_id),
        subscription_id=subscription_id,
        settings=get_webhook_settings(),
    )
    content = _redact(document)
    content["secret"] = secret
    return JSONResponse(status_code=201, content=content)


@router.post("/subscriptions/{subscription_id}/secret/rotate")
async def rotate_secret(
    subscription_id: UUID, ctx: WriteGrant, tx: TransactionContext
) -> JSONResponse:
    """Replace a subscription's secret; the new value is shown once."""
    tenant_id = UUID(ctx.tenant_id)
    await _get_subscription_or_404(tx, tenant_id, subscription_id)
    secret = await service.provision_secret(
        tx.connection,
        tenant_id=tenant_id,
        subscription_id=subscription_id,
        settings=get_webhook_settings(),
    )
    return JSONResponse(content={"secret": secret})


@router.post("/subscriptions/{subscription_id}/test", status_code=202)
async def send_test_event(
    subscription_id: UUID, ctx: WriteGrant, tx: TransactionContext
) -> JSONResponse:
    """Enqueue a signed ``webhooks.test`` delivery for this subscription."""
    tenant_id = UUID(ctx.tenant_id)
    subscription = await _get_subscription_or_404(tx, tenant_id, subscription_id)
    if not subscription["active"]:
        raise ValidationError("Subscription is disabled; enable it before testing.")
    if (
        await service.get_secret(
            tx.connection,
            tenant_id=tenant_id,
            subscription_id=subscription_id,
            settings=get_webhook_settings(),
        )
        is None
    ):
        raise ValidationError("No secret provisioned; rotate the secret before testing.")
    event_id = uuid4()
    delivery_id, _ = await service.create_delivery(
        tx.connection,
        tenant_id=tenant_id,
        subscription_id=subscription_id,
        event_id=event_id,
        event_type=TEST_EVENT_TYPE,
        payload={"payload": {"message": "test delivery from the subscription form"}},
    )
    await send_job(
        tx.connection,
        queue="webhooks",
        handler="webhooks.deliver",
        tenant_id=tenant_id,
        payload={"args": [str(delivery_id)]},
        event_id=delivery_id,
    )
    return JSONResponse(
        status_code=202, content={"delivery_id": str(delivery_id), "status": "pending"}
    )


@router.get("/subscriptions/{subscription_id}/deliveries")
async def list_subscription_deliveries(
    subscription_id: UUID,
    ctx: ReadGrant,
    tx: TransactionContext,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> JSONResponse:
    """Recent deliveries for one subscription (secret-free by construction)."""
    tenant_id = UUID(ctx.tenant_id)
    await _get_subscription_or_404(tx, tenant_id, subscription_id)
    rows = await service.list_deliveries(
        tx.connection, tenant_id=tenant_id, subscription_id=subscription_id, limit=limit
    )
    settings = get_webhook_settings()
    has_secret = await service.has_secret(
        tx.connection, tenant_id=tenant_id, subscription_id=subscription_id
    )
    return JSONResponse(
        content={
            "server_key": key_state(settings),
            "secret_configured": has_secret,
            "secret_readable": await service.can_read_secret(
                tx.connection,
                tenant_id=tenant_id,
                subscription_id=subscription_id,
                settings=settings,
            ),
            "deliveries": [
                {
                    "delivery_id": str(row["delivery_id"]),
                    "event_id": str(row["event_id"]),
                    "event_type": row["event_type"],
                    "status": row["status"],
                    "attempts": row["attempts"],
                    "next_attempt_at": row["next_attempt_at"].isoformat()
                    if row["next_attempt_at"] is not None
                    else None,
                    "last_status_code": row["last_status_code"],
                    "last_error": row["last_error"],
                    "emptied_at": row["emptied_at"].isoformat()
                    if row["emptied_at"] is not None
                    else None,
                    "created_at": row["created_at"].isoformat(),
                    "updated_at": row["updated_at"].isoformat(),
                }
                for row in rows
            ],
        }
    )


@router.post("/deliveries/{delivery_id}/redeliver", status_code=202)
async def redeliver_delivery(
    delivery_id: UUID, ctx: WriteGrant, tx: TransactionContext
) -> JSONResponse:
    """Reset a delivery to pending now (same stable delivery id)."""
    tenant_id = UUID(ctx.tenant_id)
    try:
        row, event_id = await service.redeliver(
            tx.connection, tenant_id=tenant_id, delivery_id=delivery_id
        )
    except LookupError as exc:
        raise NotFound(str(exc)) from exc
    await send_job(
        tx.connection,
        queue="webhooks",
        handler="webhooks.deliver",
        tenant_id=tenant_id,
        payload={"args": [str(delivery_id)]},
        event_id=event_id,
    )
    return JSONResponse(
        status_code=202, content={"delivery_id": str(delivery_id), "status": row["status"]}
    )


__all__ = ["router"]
