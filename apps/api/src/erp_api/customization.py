"""Tenant custom fields (issue #13, ``ARCHITECTURE.md`` §6.5, §8).

``GET/POST /api/v1/meta/{entity}/custom-fields`` and
``PATCH/DELETE .../{field_name}`` let Tenant Admins add a tenant-scoped
field that flows everywhere with no deploy: the compiler merges
``custom_field`` customizations into the compiled entity, values live in
the ``custom`` JSONB column, and the ETag fingerprint moves on every
change so cached metadata is refreshed.

Only users with the Tenant Admin role may write; reading the field list
needs the entity ``read`` grant. Tenant isolation comes from RLS on
``meta.customization`` plus per-request cache invalidation — another
tenant never sees or touches the field. Deleting a field deactivates it:
the row disappears from metadata but stored ``custom`` values stay, and
re-creating the same name re-activates it.
"""

from __future__ import annotations

import json
import re
from typing import Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.deps import CurrentContext, TransactionContext
from erp_core.metadata.compiler import (
    CompiledEntity,
    get_compiled_entity,
    invalidate_cached_entity,
)
from erp_core.permissions import PermissionStore, can, forbidden, require_module_allowed
from fastapi import Depends, status
from fastapi.routing import APIRouter
from pydantic import BaseModel, ConfigDict

from erp_api.models import STANDARD_COLUMNS
from erp_api.ratelimit import require_rate_limit

router = APIRouter(
    prefix="/api/v1/meta",
    tags=["customization"],
    dependencies=[Depends(require_rate_limit)],
)

_ADMIN_ROLE: Final = "Tenant Admin"

#: API-validated field names: snake_case, 2-41 chars. The compiler accepts
#: a wider shape; the API is stricter so generated form/list code stays sane.
_FIELD_NAME: Final = re.compile(r"^[a-z][a-z0-9_]{1,40}$")

#: Field types supported for tenant custom fields in this ticket.
_CUSTOM_TYPES: Final = frozenset({"data", "text", "int", "decimal", "check", "date", "select"})

_CUSTOMIZATION_KIND: Final = "custom_field"

_LABEL_MAX_LENGTH: Final = 120
_HELP_TEXT_MAX_LENGTH: Final = 500
_OPTIONS_MAX_COUNT: Final = 50
_OPTION_MAX_LENGTH: Final = 100


class CustomFieldCreate(BaseModel):
    """Body for creating one tenant custom field. Unknown fields rejected."""

    model_config = ConfigDict(extra="forbid")

    name: str
    type: str
    label: str
    options: list[str] | None = None
    required: bool = False
    in_list_view: bool = False
    in_filter: bool | None = None
    help_text: str | None = None


class CustomFieldPatch(BaseModel):
    """Body for updating one tenant custom field. Type and name are immutable."""

    model_config = ConfigDict(extra="forbid")

    label: str | None = None
    options: list[str] | None = None
    required: bool | None = None
    in_list_view: bool | None = None
    in_filter: bool | None = None
    help_text: str | None = None


class CustomFieldResponse(BaseModel):
    """One tenant custom field as stored for this tenant."""

    model_config = ConfigDict(extra="forbid")

    name: str
    type: str
    label: str
    options: list[str] | None = None
    required: bool = False
    in_list_view: bool = False
    in_filter: bool = False
    help_text: str | None = None
    orphaned: bool = False


def _coerce_payload(raw: Any) -> dict[str, Any] | None:
    """Coerce a stored ``meta.customization`` payload to a mapping.

    asyncpg returns JSONB as text without a codec registered, so both the
    parsed mapping and its serialized form arrive here. Corrupt JSON is a
    server bug, never a client error.
    """
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str) and raw:
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise errors.IntegrationError("Stored custom field is not valid JSON") from exc
        return dict(parsed) if isinstance(parsed, dict) else None
    return None


def _field_error(field: str, message: str) -> errors.ValidationError:
    return errors.ValidationError(
        f"Invalid custom field {field!r}: {message}",
        field_errors=[{"field": field, "message": message}],
    )


def _clean_label(label: Any) -> str:
    if not isinstance(label, str) or not label.strip():
        raise _field_error("label", "label must be a non-empty string")
    cleaned = label.strip()
    if len(cleaned) > _LABEL_MAX_LENGTH:
        raise _field_error("label", f"label must be at most {_LABEL_MAX_LENGTH} characters")
    return cleaned


def _clean_help_text(help_text: str | None) -> str | None:
    if help_text is None:
        return None
    if not isinstance(help_text, str):
        raise _field_error("help_text", "help_text must be a string")
    cleaned = help_text.strip()
    if not cleaned:
        return None
    if len(cleaned) > _HELP_TEXT_MAX_LENGTH:
        raise _field_error(
            "help_text", f"help_text must be at most {_HELP_TEXT_MAX_LENGTH} characters"
        )
    return cleaned


def _clean_select_options(field_type: str, options: list[str] | None) -> list[str] | None:
    if field_type != "select":
        if options is not None:
            raise _field_error("options", "options are only supported for select fields")
        return None
    if not isinstance(options, list) or not options:
        raise _field_error("options", "select fields need a non-empty options list")
    if len(options) > _OPTIONS_MAX_COUNT:
        raise _field_error("options", f"select fields support at most {_OPTIONS_MAX_COUNT} options")
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in options:
        if not isinstance(raw, str) or not raw.strip():
            raise _field_error("options", "select options must be non-empty strings")
        choice = raw.strip()
        if len(choice) > _OPTION_MAX_LENGTH:
            raise _field_error(
                "options", f"select options must be at most {_OPTION_MAX_LENGTH} characters"
            )
        if choice in seen:
            raise _field_error("options", f"duplicate select option {choice!r}")
        seen.add(choice)
        cleaned.append(choice)
    return cleaned


def _check_name(name: Any, *, existing: set[str]) -> str:
    if not isinstance(name, str) or _FIELD_NAME.match(name) is None:
        raise _field_error("name", "name must match ^[a-z][a-z0-9_]{1,40}$")
    if name in STANDARD_COLUMNS:
        raise _field_error("name", f"name {name!r} is reserved")
    if name in existing:
        raise _field_error("name", f"field {name!r} already exists")
    return name


def _check_type(field_type: Any) -> str:
    if not isinstance(field_type, str) or field_type not in _CUSTOM_TYPES:
        raise _field_error("type", f"type must be one of {sorted(_CUSTOM_TYPES)}")
    return field_type


def _payload_to_response(payload: dict[str, Any], *, orphaned: bool = False) -> CustomFieldResponse:
    options = payload.get("options")
    choices: list[str] | None = None
    if isinstance(options, dict):
        raw_choices = options.get("choices", options.get("options"))
        if isinstance(raw_choices, list) and all(isinstance(item, str) for item in raw_choices):
            choices = [str(item) for item in raw_choices]
    description = payload.get("description")
    return CustomFieldResponse(
        name=str(payload.get("name")),
        type=str(payload.get("type")),
        label=str(payload.get("label")),
        options=choices,
        required=bool(payload.get("required", False)),
        in_list_view=bool(payload.get("in_list_view", False)),
        in_filter=bool(payload.get("in_filter", False)),
        help_text=str(description) if isinstance(description, str) and description else None,
        orphaned=orphaned,
    )


def _response_to_payload(
    response: CustomFieldResponse,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "name": response.name,
        "type": response.type,
        "label": response.label,
        "options": {"choices": list(response.options)} if response.options is not None else {},
        "required": response.required,
        "in_list_view": response.in_list_view,
        "in_filter": response.in_filter,
    }
    if response.help_text is not None:
        payload["description"] = response.help_text
    return payload


async def _require_admin(
    entity: str, ctx: CurrentContext, tx: TransactionContext
) -> None:
    if _ADMIN_ROLE not in ctx.roles:
        raise forbidden(entity, "write")
    # Admin rights stop at blocked modules too (issue #92).
    await require_module_allowed(
        tx,
        PermissionStore(),
        tenant_id=UUID(ctx.tenant_id),
        user_id=UUID(ctx.user_id),
        entity_key=entity,
    )


async def _compiled_for_customization(
    entity: str, ctx: CurrentContext, tx: TransactionContext
) -> CompiledEntity:
    """Load the compiled entity, rejecting unknown and child entities."""
    document, _etag = await get_compiled_entity(
        tx, tenant_id=UUID(ctx.tenant_id), entity_key=entity
    )
    if document.is_child:
        raise errors.ValidationError(
            f"Entity {entity!r} does not support custom fields",
            field_errors=[{"field": "entity", "message": "child entities cannot be customized"}],
        )
    return document


async def _require_read(entity: str, ctx: CurrentContext, tx: TransactionContext) -> None:
    store = PermissionStore()
    await require_module_allowed(
        tx,
        store,
        tenant_id=UUID(ctx.tenant_id),
        user_id=UUID(ctx.user_id),
        entity_key=entity,
    )
    bundle = await store.for_entity(
        tx.connection, tenant_id=UUID(ctx.tenant_id), entity_key=entity
    )
    if not can(
        bundle,
        roles=ctx.roles,
        user_id=ctx.user_id,
        entity_key=entity,
        right="read",
        for_create=False,
    ):
        raise forbidden(entity, "read")


def _created_by(ctx: CurrentContext) -> UUID | None:
    try:
        return UUID(ctx.user_id)
    except ValueError:
        return None


@router.get(
    "/{entity}/custom-fields",
    response_model=list[CustomFieldResponse],
    summary="List the tenant's custom fields for one entity",
    responses={
        403: {"description": "Missing the entity read grant."},
        404: {"description": "Unknown entity."},
    },
)
async def list_custom_fields(
    entity: str, ctx: CurrentContext, tx: TransactionContext
) -> list[CustomFieldResponse]:
    """Return this tenant's custom fields for ``entity`` (§6.5, §8)."""
    await _compiled_for_customization(entity, ctx, tx)
    await _require_read(entity, ctx, tx)
    rows = await tx.connection.fetch(
        "select payload, is_orphaned from meta.customization"
        " where target = $1 and kind = $2 order by created_at",
        entity,
        _CUSTOMIZATION_KIND,
    )
    fields: list[CustomFieldResponse] = []
    for row in rows:
        payload = _coerce_payload(row["payload"])
        if payload is not None:
            fields.append(_payload_to_response(payload, orphaned=bool(row["is_orphaned"])))
    return fields


@router.post(
    "/{entity}/custom-fields",
    response_model=CustomFieldResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Add a tenant custom field",
    responses={
        400: {"description": "Invalid name, type, label, or options."},
        403: {"description": "Missing the Tenant Admin role."},
        404: {"description": "Unknown entity."},
    },
)
async def create_custom_field(
    entity: str, body: CustomFieldCreate, ctx: CurrentContext, tx: TransactionContext
) -> CustomFieldResponse:
    """Create one tenant custom field; it merges into metadata on next read."""
    await _require_admin(entity, ctx, tx)
    document = await _compiled_for_customization(entity, ctx, tx)
    existing = {field.name for field in document.fields}
    name = _check_name(body.name, existing=existing)
    field_type = _check_type(body.type)
    label = _clean_label(body.label)
    options = _clean_select_options(field_type, body.options)
    in_list_view = bool(body.in_list_view)
    in_filter = bool(body.in_filter) if body.in_filter is not None else in_list_view
    response = CustomFieldResponse(
        name=name,
        type=field_type,
        label=label,
        options=options,
        required=bool(body.required),
        in_list_view=in_list_view,
        in_filter=in_filter,
        help_text=_clean_help_text(body.help_text),
    )
    stored = _response_to_payload(response)
    # Write-time validation through the shared kind registry (same function
    # the compiler uses), so a malformed payload fails here, not at compile.
    from erp_core.metadata.customizations import validate_customization_payload

    validate_customization_payload(
        _CUSTOMIZATION_KIND, stored, source=f"custom field {name!r} on {entity!r}"
    )
    await tx.connection.execute(
        "insert into meta.customization (tenant_id, target, kind, payload, created_by)"
        " values ($1::uuid, $2, $3, $4::jsonb, $5)",
        ctx.tenant_id,
        entity,
        _CUSTOMIZATION_KIND,
        json.dumps(stored),
        _created_by(ctx),
    )
    invalidate_cached_entity(tenant_id=ctx.tenant_id, entity_key=entity)
    return response


@router.patch(
    "/{entity}/custom-fields/{field_name}",
    response_model=CustomFieldResponse,
    summary="Update a tenant custom field (type and name are immutable)",
    responses={
        400: {"description": "Invalid label, options, or flags."},
        403: {"description": "Missing the Tenant Admin role."},
        404: {"description": "Unknown entity or field."},
    },
)
async def update_custom_field(
    entity: str,
    field_name: str,
    body: CustomFieldPatch,
    ctx: CurrentContext,
    tx: TransactionContext,
) -> CustomFieldResponse:
    """Update label, options, required, list visibility, or help text."""
    await _require_admin(entity, ctx, tx)
    await _compiled_for_customization(entity, ctx, tx)
    row = await tx.connection.fetchrow(
        "select id, payload from meta.customization"
        " where target = $1 and kind = $2 and payload->>'name' = $3",
        entity,
        _CUSTOMIZATION_KIND,
        field_name,
    )
    if row is None:
        raise errors.NotFound(f"Unknown custom field {field_name!r} on {entity!r}")
    payload = _coerce_payload(row["payload"])
    if payload is None:
        raise errors.NotFound(f"Unknown custom field {field_name!r} on {entity!r}")
    current = _payload_to_response(payload)
    label = _clean_label(body.label) if body.label is not None else current.label
    if body.options is not None:
        options = _clean_select_options(current.type, body.options)
    else:
        options = current.options
        if current.type == "select" and not options:
            raise _field_error("options", "select fields need a non-empty options list")
    in_list_view = (
        bool(body.in_list_view) if body.in_list_view is not None else current.in_list_view
    )
    if body.in_filter is not None:
        in_filter = bool(body.in_filter)
    elif body.in_list_view is not None:
        in_filter = in_list_view
    else:
        in_filter = current.in_filter
    updated = CustomFieldResponse(
        name=current.name,
        type=current.type,
        label=label,
        options=options,
        required=bool(body.required) if body.required is not None else current.required,
        in_list_view=in_list_view,
        in_filter=in_filter,
        help_text=_clean_help_text(body.help_text)
        if body.help_text is not None
        else current.help_text,
    )
    await tx.connection.execute(
        "update meta.customization set payload = $1::jsonb, updated_at = now() where id = $2",
        json.dumps(_response_to_payload(updated)),
        row["id"],
    )
    invalidate_cached_entity(tenant_id=ctx.tenant_id, entity_key=entity)
    return updated


@router.delete(
    "/{entity}/custom-fields/{field_name}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Deactivate a tenant custom field (stored values stay)",
    responses={
        403: {"description": "Missing the Tenant Admin role."},
        404: {"description": "Unknown entity or field."},
    },
)
async def delete_custom_field(
    entity: str, field_name: str, ctx: CurrentContext, tx: TransactionContext
) -> None:
    """Remove the customization row; ``custom`` values stay in the JSONB."""
    await _require_admin(entity, ctx, tx)
    await _compiled_for_customization(entity, ctx, tx)
    deleted = await tx.connection.execute(
        "delete from meta.customization where target = $1 and kind = $2 and payload->>'name' = $3",
        entity,
        _CUSTOMIZATION_KIND,
        field_name,
    )
    # asyncpg DELETE returns e.g. "DELETE 1".
    if deleted.split()[-1] == "0":
        raise errors.NotFound(f"Unknown custom field {field_name!r} on {entity!r}")
    invalidate_cached_entity(tenant_id=ctx.tenant_id, entity_key=entity)
    return None
