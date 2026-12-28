"""Tenant custom fields (issue #13, ``ARCHITECTURE.md`` §6.5, §8).

``GET/POST /api/v1/meta/{entity}/custom-fields`` and
``PATCH/DELETE .../{field_name}`` let Tenant Admins add a tenant-scoped
field that flows everywhere with no deploy: the compiler merges
``custom_field`` customizations into the compiled entity, values live in
the ``custom`` JSONB column, and the ETag fingerprint moves on every
change so cached metadata is refreshed.

Only users with the Tenant Admin role may write; reading the field list
needs the entity ``read`` grant. Tenant isolation comes from the engine's tenant scoping of
``meta.customization`` plus per-request cache invalidation — another
tenant never sees or touches the field. Deleting a field deactivates it:
the row disappears from metadata but stored ``custom`` values stay, and
re-creating the same name re-activates it.
"""

from __future__ import annotations

import json
import re
from typing import Annotated, Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.custom_entities.names import is_custom
from erp_core.custom_values import default_problem
from erp_core.data import NOW, In, delete, delete_where, insert, update
from erp_core.deps import CurrentContext, TransactionContext
from erp_core.engine import EngineHandle
from erp_core.i18n.metadata_labels import select_choices
from erp_core.metadata.compiler import (
    CompiledEntity,
    CompiledField,
    documents_with_rows_of,
    get_compiled_entity,
    invalidate_cached_entity,
)
from erp_core.metadata.custom_fields import (
    OldValues,
    check_new_field,
    field_deleted,
    old_values,
    one_field_per_name,
    refuse_existing,
    start_clearing,
)
from erp_core.metadata.customizations import ROW_COLUMN_NAMES
from erp_core.permissions import PermissionStore, can, forbidden, require_module_allowed
from erp_core.registries import EngineRegistries, get_engine_registries
from erp_core.tables import CUSTOMIZATION
from fastapi import Depends, status
from fastapi.routing import APIRouter
from pydantic import BaseModel, ConfigDict

from erp_api.companies import created_by
from erp_api.i18n import CallerLanguage
from erp_api.models import STANDARD_COLUMNS
from erp_api.ratelimit import require_rate_limit
from erp_api.resource.links import check_link_values

RegistriesContext = Annotated[EngineRegistries, Depends(get_engine_registries)]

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
_CUSTOM_TYPES: Final = frozenset(
    {"data", "text", "int", "decimal", "check", "date", "select", "link"}
)

_CUSTOMIZATION_KIND: Final = "custom_field"

#: Clears the orphan flag once a customization targets something live again.
_LIVE_AGAIN: Final[dict[str, Any]] = {
    "is_orphaned": False,
    "orphan_reason": None,
    "orphaned_at": None,
}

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
    #: The entity a link points to, shipped or made in the app.
    target: str | None = None
    required: bool = False
    in_list_view: bool = False
    in_filter: bool | None = None
    help_text: str | None = None
    #: Left out, it is on if the field brings back values of one that had it on.
    personal_data: bool | None = None
    #: What a new record or row holds if it says nothing about the field.
    default: str | int | float | bool | None = None


class CustomFieldPatch(BaseModel):
    """Body for updating one tenant custom field. Type and name are immutable."""

    model_config = ConfigDict(extra="forbid")

    label: str | None = None
    options: list[str] | None = None
    required: bool | None = None
    in_list_view: bool | None = None
    in_filter: bool | None = None
    help_text: str | None = None
    personal_data: bool | None = None
    #: Sent as ``null`` or empty text, it removes the default.
    default: str | int | float | bool | None = None


class CustomFieldValuesResponse(BaseModel):
    """The values stored under one custom field name, whether the field exists or not."""

    model_config = ConfigDict(extra="forbid")

    #: Records with a value, those in the trash and cancelled ones included.
    records: int
    #: The type of the deleted field the values come from; null while the field
    #: exists, and when nobody knows.
    deleted_type: str | None = None
    #: The values are being cleared; ``records`` still have one.
    clearing: bool = False
    #: The deleted field held personal data. A field that brings the values
    #: back does too, unless it is created with ``personal_data: false``.
    personal_data: bool = False


class ClearCustomFieldValues(BaseModel):
    """Body for clearing the values of a deleted custom field."""

    model_config = ConfigDict(extra="forbid")

    #: The number of records the administrator confirmed. 409 if it changed.
    records: int


class CustomFieldResponse(BaseModel):
    """One tenant custom field as stored for this tenant."""

    model_config = ConfigDict(extra="forbid")

    name: str
    type: str
    label: str
    options: list[str] | None = None
    #: The entity a link points to.
    target: str | None = None
    required: bool = False
    in_list_view: bool = False
    in_filter: bool = False
    help_text: str | None = None
    #: Anonymizing a record removes the field's value.
    personal_data: bool = False
    default: str | int | float | bool | None = None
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


def _check_name(name: Any, *, existing: set[str], row: bool = False) -> str:
    """A name for a new custom field; ``row`` says that it is one of a row type."""
    if not isinstance(name, str) or _FIELD_NAME.match(name) is None:
        raise _field_error("name", "name must match ^[a-z][a-z0-9_]{1,40}$")
    if name in STANDARD_COLUMNS or (row and name in ROW_COLUMN_NAMES):
        raise _field_error("name", f"name {name!r} is reserved")
    if name in existing:
        raise _field_error("name", f"field {name!r} already exists")
    return name


def _check_type(field_type: Any) -> str:
    if not isinstance(field_type, str) or field_type not in _CUSTOM_TYPES:
        raise _field_error("type", f"type must be one of {sorted(_CUSTOM_TYPES)}")
    return field_type


async def _check_target(
    field_type: str, target: str | None, ctx: CurrentContext, tx: TransactionContext
) -> str | None:
    """The entity a link field points to: one with documents of its own, that the caller reads."""
    if field_type != "link":
        if target is not None:
            raise _field_error("target", "only link fields have a target")
        return None
    if target is None:
        raise _field_error("target", "link fields need the entity they point to")
    try:
        document, _etag = await get_compiled_entity(
            tx, tenant_id=UUID(ctx.tenant_id), entity_key=target
        )
        await _require_read(target, ctx, tx)
    except (errors.NotFound, errors.PermissionDenied) as exc:
        raise _field_error("target", f"there is no entity {target!r} to link to") from exc
    if document.is_child or document.singleton:
        raise _field_error("target", f"{target!r} has no documents to link to")
    return target


def _choices_key(options: dict[str, Any]) -> str:
    """Where ``options`` has the choices; a file may call them ``options`` too."""
    return "options" if "options" in options and "choices" not in options else "choices"


def _payload_to_response(payload: dict[str, Any], *, orphaned: bool = False) -> CustomFieldResponse:
    options = payload.get("options")
    choices: list[str] | None = None
    if isinstance(options, dict):
        raw_choices = options.get(_choices_key(options))
        if isinstance(raw_choices, list) and all(isinstance(item, str) for item in raw_choices):
            choices = [str(item) for item in raw_choices]
    # A configuration file may write the help text as a module does.
    description = payload.get("description") or (
        options.get("help") if isinstance(options, dict) else None
    )
    return CustomFieldResponse(
        name=str(payload.get("name")),
        type=str(payload.get("type")),
        label=str(payload.get("label") or payload.get("name")),
        options=choices,
        target=payload.get("target"),
        required=bool(payload.get("required", False)),
        in_list_view=bool(payload.get("in_list_view", False)),
        in_filter=bool(payload.get("in_filter", False)),
        help_text=str(description) if isinstance(description, str) and description else None,
        personal_data=bool(payload.get("personal_data", False)),
        # A file may give a field type this API doesn't offer a list or an object.
        default=default
        if isinstance(default := payload.get("default"), str | int | float | bool)
        else None,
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
        "personal_data": response.personal_data,
    }
    if response.target is not None:
        payload["target"] = response.target
    if response.help_text is not None:
        payload["description"] = response.help_text
    if response.default is not None:
        payload["default"] = response.default
    return payload


def _edited(
    payload: dict[str, Any], current: CustomFieldResponse, body: CustomFieldPatch
) -> dict[str, Any]:
    """``payload`` with the changes of ``body``; a value it already has is not checked."""
    wanted = {
        name: value
        for name, value in body.model_dump(exclude_none=True, exclude={"default"}).items()
        if value != getattr(current, name)
    }
    if "in_list_view" in wanted and body.in_filter is None:
        wanted["in_filter"] = wanted["in_list_view"]
    stored = {**payload, **wanted}
    if "label" in wanted:
        stored["label"] = _clean_label(wanted["label"])
    if "options" in wanted:
        old = payload.get("options") or {}
        choices = _clean_select_options(current.type, wanted["options"])
        stored["options"] = {**old, _choices_key(old): choices}
    if "help_text" in wanted:
        text = _clean_help_text(stored.pop("help_text"))
        stored["description"] = text
        if text is None:
            del stored["description"]
        # One help text: else clearing it would bring the other one back.
        options = stored.get("options")
        if isinstance(options, dict) and "help" in options:
            stored["options"] = {key: value for key, value in options.items() if key != "help"}
    if "default" in body.model_fields_set:
        if body.default is None or body.default == "":
            stored.pop("default", None)
        else:
            stored["default"] = body.default
    return stored


async def _require_admin(entity: str, ctx: CurrentContext, tx: TransactionContext) -> None:
    if _ADMIN_ROLE not in ctx.roles:
        raise forbidden(entity, "write")
    # Admin rights stop at blocked modules too (issue #92).
    await require_module_allowed(
        tx,
        PermissionStore.for_context(ctx),
        tenant_id=UUID(ctx.tenant_id),
        user_id=UUID(ctx.user_id),
        entity_key=entity,
    )


async def _compiled_for_customization(
    entity: str, ctx: CurrentContext, tx: TransactionContext, *, rows: bool = False
) -> CompiledEntity:
    """Load the compiled entity, rejecting unknown ones.

    Row types are rejected too unless ``rows``: they take custom fields, but
    have no views, naming or workflow of their own to customize.
    """
    document, _etag = await get_compiled_entity(
        tx, tenant_id=UUID(ctx.tenant_id), entity_key=entity
    )
    if document.is_child and not rows:
        raise errors.ValidationError(
            f"Entity {entity!r} does not support custom fields",
            field_errors=[{"field": "entity", "message": "child entities cannot be customized"}],
        )
    return document


def _refuse_made_entity(entity: str) -> None:
    """An entity made in the app has one definition: it is changed there, not on top of it."""
    if is_custom(entity):
        message = f"{entity} was made in the app: change its definition instead"
        raise errors.ValidationError(
            message,
            field_errors=[{"field": "entity", "message": message}],
            code="change_the_definition",
            params={"entity": entity},
        )


async def _sound_documents(
    row_type: str, ctx: CurrentContext, tx: TransactionContext
) -> dict[str, CompiledEntity]:
    """The documents with a table of ``row_type`` that work as they are now."""
    found: dict[str, CompiledEntity] = {}
    for key in await documents_with_rows_of(tx.connection, row_type):
        try:
            found[key] = await _compiled_for_customization(key, ctx, tx, rows=True)
        except (errors.ValidationError, errors.NotFound):
            continue  # broken already, or gone: deleting a field is no worse for it
    return found


async def _require_read(entity: str, ctx: CurrentContext, tx: TransactionContext) -> None:
    store = PermissionStore.for_context(ctx)
    await require_module_allowed(
        tx,
        store,
        tenant_id=UUID(ctx.tenant_id),
        user_id=UUID(ctx.user_id),
        entity_key=entity,
    )
    bundle = await store.for_entity(tx.connection, tenant_id=UUID(ctx.tenant_id), entity_key=entity)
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
    """Audit actor for customization writes (shared kernel helper)."""
    return created_by(ctx)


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
    await _compiled_for_customization(entity, ctx, tx, rows=True)
    await _require_read(entity, ctx, tx)
    rows = await tx.connection.fetch(
        "select payload, is_orphaned from meta.customization"
        " where tenant_id = $3::uuid and target = $1 and kind = $2 order by created_at, id",
        entity,
        _CUSTOMIZATION_KIND,
        ctx.tenant_id,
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
        400: {
            "description": "Invalid name, type, label, or options, or records have values of"
            " a deleted field of this name with another type."
        },
        403: {"description": "Missing the Tenant Admin role."},
        404: {"description": "Unknown entity."},
    },
)
async def create_custom_field(
    entity: str, body: CustomFieldCreate, ctx: CurrentContext, tx: TransactionContext
) -> CustomFieldResponse:
    """Create one tenant custom field; it merges into metadata on next read.

    Records can still have values of a deleted field of the same name. With the
    same type they come back. With another type the field is refused (400, with
    ``details.old_values``) until they are cleared.
    """
    await _require_admin(entity, ctx, tx)
    _refuse_made_entity(entity)
    document = await _compiled_for_customization(entity, ctx, tx, rows=True)
    existing = {field.name for field in document.fields}
    name = _check_name(body.name, existing=existing, row=document.is_child)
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
        target=await _check_target(field_type, body.target, ctx, tx),
        required=bool(body.required),
        in_list_view=in_list_view,
        in_filter=in_filter,
        help_text=_clean_help_text(body.help_text),
        personal_data=body.personal_data is True,
        default=None if body.default == "" else body.default,
    )
    stored = _response_to_payload(response)
    # Write-time validation through the shared kind registry (same function
    # the compiler uses), so a malformed payload fails here, not at compile.
    from erp_core.metadata.customizations import validate_customization_payload

    validate_customization_payload(
        _CUSTOMIZATION_KIND, stored, source=f"custom field {name!r} on {entity!r}"
    )
    personal = await check_new_field(
        tx.connection,
        tenant_id=UUID(ctx.tenant_id),
        entity_key=entity,
        name=name,
        fieldtype=field_type,
    )
    if personal and body.personal_data is None:
        response.personal_data = stored["personal_data"] = True
    with one_field_per_name(name):
        await insert(
            tx.connection,
            CUSTOMIZATION,
            {
                "target": entity,
                "kind": _CUSTOMIZATION_KIND,
                "payload": json.dumps(stored),
                "created_by": _created_by(ctx),
            },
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
    """Change what the body names; everything else stays as it is stored.

    A configuration file can set more on a field than this API knows, so the
    stored definition is edited, never written anew.
    """
    await _require_admin(entity, ctx, tx)
    await _compiled_for_customization(entity, ctx, tx, rows=True)
    row = await tx.connection.fetchrow(
        "select id, payload from meta.customization"
        " where tenant_id = $4::uuid and target = $1 and kind = $2 and payload->>'name' = $3"
        " for update",
        entity,
        _CUSTOMIZATION_KIND,
        field_name,
        ctx.tenant_id,
    )
    if row is None:
        raise errors.NotFound(f"Unknown custom field {field_name!r} on {entity!r}")
    payload = _coerce_payload(row["payload"])
    if payload is None:
        raise errors.NotFound(f"Unknown custom field {field_name!r} on {entity!r}")
    current = _payload_to_response(payload)
    stored = _edited(payload, current, body)
    # Also against the choices as they are now: removing the one that is the
    # default is refused until the default changes with it.
    from erp_core.metadata.customizations import validate_customization_payload

    validate_customization_payload(
        _CUSTOMIZATION_KIND, stored, source=f"custom field {field_name!r} on {entity!r}"
    )
    await update(
        tx.connection,
        CUSTOMIZATION,
        row["id"],
        {"payload": json.dumps(stored), "updated_at": NOW},
    )
    invalidate_cached_entity(tenant_id=ctx.tenant_id, entity_key=entity)
    return _payload_to_response(stored)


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
    """Remove the field; the records keep their values, and its index is dropped.

    Creating a field with the same name and type brings the values back.
    Refused while a workflow state locks the field.
    """
    await _require_admin(entity, ctx, tx)
    before = await _compiled_for_customization(entity, ctx, tx, rows=True)
    # A row type's field shows in the tables of its documents too.
    documents = {entity: before}
    if before.is_child:
        documents |= await _sound_documents(entity, ctx, tx)
    # The JSON payload predicate is a read; the rows it finds are deleted by id.
    matched = await tx.connection.fetch(
        "select id, payload from meta.customization where tenant_id = $4::uuid"
        " and target = $1 and kind = $2 and payload->>'name' = $3 order by created_at, id"
        " for update",
        entity,
        _CUSTOMIZATION_KIND,
        field_name,
        ctx.tenant_id,
    )
    if not matched:
        raise errors.NotFound(f"Unknown custom field {field_name!r} on {entity!r}")
    await delete_where(tx.connection, CUSTOMIZATION, {"id": In([item["id"] for item in matched])})
    await field_deleted(
        tx.connection,
        tenant_id=UUID(ctx.tenant_id),
        entity_key=entity,
        field=_coerce_payload(matched[0]["payload"]) or {},
        actor=_created_by(ctx),
    )
    invalidate_cached_entity(tenant_id=ctx.tenant_id, entity_key=entity)
    for key, was in documents.items():
        # A layout that still names the field fails here, and raising undoes the delete.
        after = await _compiled_for_customization(key, ctx, tx, rows=True)
        if after.workflow_problem is not None and was.workflow_problem is None:
            # The workflow would block every document.
            raise _field_error(
                "name",
                f"custom field {field_name!r} is locked by the approval workflow of {key!r}:"
                " remove the lock in the workflow designer first",
            )


def _values_response(old: OldValues) -> CustomFieldValuesResponse:
    return CustomFieldValuesResponse(
        records=old.records,
        deleted_type=old.fieldtype,
        clearing=old.clearing,
        personal_data=old.personal_data,
    )


@router.get(
    "/{entity}/custom-fields/{field_name}/values",
    response_model=CustomFieldValuesResponse,
    summary="Count the records with a value under a custom field name",
    responses={
        403: {"description": "Missing the Tenant Admin role."},
        404: {"description": "Unknown entity."},
    },
)
async def count_custom_field_values(
    entity: str, field_name: str, ctx: CurrentContext, tx: TransactionContext
) -> CustomFieldValuesResponse:
    """How many records have a value, for a field that exists or was deleted."""
    await _require_admin(entity, ctx, tx)
    _refuse_made_entity(entity)
    await _compiled_for_customization(entity, ctx, tx, rows=True)
    return _values_response(
        await old_values(
            tx.connection, tenant_id=UUID(ctx.tenant_id), entity_key=entity, name=field_name
        )
    )


@router.post(
    "/{entity}/custom-fields/{field_name}/clear-values",
    response_model=CustomFieldValuesResponse,
    summary="Clear the values of a deleted custom field",
    responses={
        400: {"description": "The field exists; delete it first."},
        403: {"description": "Missing the Tenant Admin role."},
        404: {"description": "Unknown entity."},
        409: {"description": "Another number of records has a value now."},
    },
)
async def clear_custom_field_values(
    entity: str,
    field_name: str,
    body: ClearCustomFieldValues,
    ctx: CurrentContext,
    tx: TransactionContext,
) -> CustomFieldValuesResponse:
    """Remove a deleted field's values from every record, for good.

    A small number is done at once. Otherwise the worker goes on in the
    background: the answer says how many records are left.
    """
    await _require_admin(entity, ctx, tx)
    _refuse_made_entity(entity)
    document = await _compiled_for_customization(entity, ctx, tx, rows=True)
    if any(field.name == field_name for field in document.fields):
        refuse_existing(entity, field_name)
    return _values_response(
        await start_clearing(
            tx.connection,
            tenant_id=UUID(ctx.tenant_id),
            entity_key=entity,
            name=field_name,
            records=body.records,
            actor=_created_by(ctx),
        )
    )


# ---------------------------------------------------------------------------
# Form layout (view_patch) and field property overrides (issue #41).
#
# The Customize dialog's "Form layout" and field-manager tabs build on
# these endpoints. They follow the custom-field style above: tenant-scoped
# through the engine's tenant scoping of ``meta.customization``, ``Tenant Admin`` for writes, the
# shared kind registry plus the patch engine for validation (reusing the
# same functions the compiler calls, never a parallel mechanism), and
# cache invalidation on every write (the audit trail comes from the
# kernel audit hook on the table, like custom fields).
#
# A tenant holds at most one ``view_patch`` row per view (Save upserts it;
# Reset deletes it) and at most one ``property_override`` row per
# (field, property) pair. Renaming a label in the layout editor is a
# ``set_props`` view op on the element (the form renderer prefers the
# element label, like the list does) — not a property override — so one
# saved patch carries the whole layout change.
# ---------------------------------------------------------------------------

_VIEW_PATCH_KIND: Final = "view_patch"
_PROPERTY_OVERRIDE_KIND: Final = "property_override"
_WORKFLOW_KIND: Final = "workflow"

#: Properties the field manager lets a tenant override on a module-defined
#: field. The engine accepts a wider set (``unique``, ``permlevel``,
#: ``max_length``, ``options``); those stay API-locked and are shown as
#: locked in the UI with the reason, so the surface here stays to what a
#: no-code admin can safely change. ``type``/``target``/``storage`` are
#: structural and always rejected (immutability errors, not silent skips).
_OVERRIDABLE_PROPERTIES: Final = frozenset(
    {"label", "required", "read_only", "in_list_view", "in_filter", "default"}
)


class ViewPatchCreate(BaseModel):
    """Body for creating the tenant's patch for one view. Unknown fields rejected."""

    model_config = ConfigDict(extra="forbid")

    view: str
    operations: list[dict[str, Any]]


class ViewPatchUpdate(BaseModel):
    """Body for replacing the tenant's patch for one view. Unknown fields rejected."""

    model_config = ConfigDict(extra="forbid")

    operations: list[dict[str, Any]]


class ViewPatchResponse(BaseModel):
    """The tenant's patch for one view."""

    model_config = ConfigDict(extra="forbid")

    id: str
    view: str
    target: str
    operations: list[dict[str, Any]]
    orphaned: bool = False


class PropertyOverrideCreate(BaseModel):
    """Body for overriding one property of a module-defined field."""

    model_config = ConfigDict(extra="forbid")

    field: str
    property: str
    value: Any


class PropertyOverrideUpdate(BaseModel):
    """Body for changing an existing property override."""

    model_config = ConfigDict(extra="forbid")

    value: Any


class PropertyOverrideResponse(BaseModel):
    """One property override on a module-defined field."""

    model_config = ConfigDict(extra="forbid")

    id: str
    field: str
    property: str
    value: Any
    orphaned: bool = False


class WorkflowPutRequest(BaseModel):
    """Replace the tenant's workflow for one entity (full replacement).

    ``states`` and ``transitions`` follow the module YAML shape
    (``schemas/workflow.schema.json``); the entity is the URL target.
    Unknown fields rejected.
    """

    model_config = ConfigDict(extra="forbid")

    workflow: str | None = None
    states: list[dict[str, Any]]
    transitions: list[dict[str, Any]]


class WorkflowResponse(BaseModel):
    """The effective workflow: module base plus the tenant override."""

    model_config = ConfigDict(extra="forbid")

    entity: str
    workflow: dict[str, Any] | None
    base: dict[str, Any] | None
    customized: bool = False
    #: The tenant's workflow is invalid, and why. While it is, the entity's
    #: documents cannot be submitted, cancelled or moved.
    orphaned: bool = False
    orphan_reason: str | None = None


class CustomizationItem(BaseModel):
    """One tenant customization row in entity scope (any kind)."""

    model_config = ConfigDict(extra="forbid")

    id: str
    kind: str
    target: str
    payload: dict[str, Any]
    orphaned: bool = False
    orphan_reason: str | None = None


class CustomizationPreviewRequest(BaseModel):
    """Preview a patch, override or workflow without persisting it.

    ``kind`` is ``view_patch`` (needs ``view`` + ``operations``),
    ``property_override`` (needs ``field`` + ``property`` + ``value``) or
    ``workflow`` (needs ``workflow`` with ``states`` + ``transitions``).
    """

    model_config = ConfigDict(extra="forbid")

    kind: str
    view: str | None = None
    operations: list[dict[str, Any]] | None = None
    field: str | None = None
    property: str | None = None
    value: Any = None
    workflow: dict[str, Any] | None = None


class RepointRequest(BaseModel):
    """Re-point an orphaned customization at a live target.

    ``view_patch`` rows take ``target`` (a view short name or full key);
    ``property_override`` rows take ``field`` (a live module-defined field).
    """

    model_config = ConfigDict(extra="forbid")

    target: str | None = None
    field: str | None = None


def _view_key(entity: str, view: Any) -> str:
    """Normalize a view reference to its full key (``"{entity}.form"``).

    Accepts the short name (``"form"``) or the full key; anything outside
    the entity's namespace is rejected so one entity can never patch
    another entity's view.
    """
    if not isinstance(view, str) or not view.strip():
        raise _field_error("view", "view must be a non-empty string")
    short = view.strip()
    if "." in short:
        if short != entity and not short.startswith(entity + "."):
            raise _field_error("view", f"view {short!r} does not belong to {entity!r}")
        return short
    return f"{entity}.{short}"


def _short_view(entity: str, target: str) -> str:
    """The UI-facing view name (``"form"`` for ``"{entity}.form"``)."""
    if target.startswith(entity + "."):
        return target[len(entity) + 1 :]
    return target


def _as_validation_error(exc: Exception, *, field: str) -> errors.ValidationError:
    """Convert a patch-engine failure into the 400 envelope the UI renders."""
    ref = getattr(exc, "ref", None)
    return errors.ValidationError(
        str(exc),
        field_errors=[{"field": str(ref) if ref else field, "message": str(exc)}],
    )


def _view_patch_payload(operations: Any, *, source: str) -> dict[str, Any]:
    """Registry-validate an operations list; returns the stored payload shape."""
    from erp_core.metadata.customizations import validate_customization_payload

    validated = validate_customization_payload(
        _VIEW_PATCH_KIND, {"operations": operations}, source=source
    )
    assert isinstance(validated, dict)
    return {"operations": validated["operations"]}


async def _compiled_view(
    entity: str, view_key: str, ctx: CurrentContext, tx: TransactionContext
) -> CompiledEntity:
    """Load the compiled entity, raising a 400 when the view is unknown."""
    document = await _compiled_for_customization(entity, ctx, tx)
    if all(view.key != view_key for view in document.views.values()):
        raise _field_error("view", f"unknown view {view_key!r} for {entity!r}")
    return document


def _dry_run_view_patch(
    document: CompiledEntity, view_key: str, operations: list[dict[str, Any]], *, source: str
) -> list[dict[str, Any]]:
    """Apply ops to the compiled layout; rejects anything that would break it."""
    from erp_core.metadata.patches import apply_view_patch

    view = next(view for view in document.views.values() if view.key == view_key)
    try:
        patched = apply_view_patch(
            {"key": view.key, "view_type": view.view_type, "layout": view.layout},
            operations,
            source=source,
        )
    except Exception as exc:
        raise _as_validation_error(exc, field="operations") from exc
    layout = patched.get("layout")
    if not isinstance(layout, list):
        raise _field_error("operations", "patched view has no layout list")
    return [dict(item) for item in layout if isinstance(item, dict)]


async def _document_without(
    entity: str, ctx: CurrentContext, tx: TransactionContext, *, skip_ids: list[str]
) -> CompiledEntity:
    """Compile the entity ignoring the given customization rows (base for edits)."""
    document, _etag = await get_compiled_entity(
        tx,
        tenant_id=UUID(ctx.tenant_id),
        entity_key=entity,
        skip_customization_ids=skip_ids,
    )
    return document


def _override_base_value(prop: str, field: CompiledField) -> Any:
    """The module-level value an override tightens from (``max_length`` lives in options)."""
    if prop == "max_length":
        options = field.options or {}
        return options.get("max_length")
    return {
        "label": field.label,
        "required": field.required,
        "read_only": field.read_only,
        "unique": field.unique,
        "permlevel": field.permlevel,
        "default": field.default,
        "options": field.options,
        "in_list_view": field.in_list_view,
        "in_filter": field.in_filter,
        "type": field.type,
        "target": field.target,
        "storage": field.storage,
    }[prop]


def _check_override(prop: str, base: Any, value: Any, *, source: str) -> None:
    """Shape-check then tighten-only-check one override value (both 400 on failure)."""
    from erp_core.metadata.customizations import (
        check_tightening,
        validate_property_override_value,
    )

    try:
        validate_property_override_value(prop, value, source=source)
    except errors.ValidationError as exc:
        raise errors.ValidationError(
            str(exc), field_errors=[{"field": "value", "message": str(exc)}]
        ) from exc
    try:
        check_tightening(prop, base, value, source=source)
    except Exception as exc:
        raise _as_validation_error(exc, field="value") from exc


async def _check_default(
    engine: EngineHandle, document: CompiledEntity, field: CompiledField, value: Any
) -> None:
    """A default fits its field, and on a link it follows the rule of a link in a form (#571)."""
    problem = default_problem(field.type, value, select_choices(field.options))
    if problem is not None:
        message = f"default of {field.name!r}: {problem}"
        raise errors.ValidationError(message, field_errors=[{"field": "value", "message": message}])
    if field.type == "link" and value is not None:
        linked = document.model_copy(update={"fields": [field]})
        await check_link_values(engine, linked, {field.name: value})


def _compiled_field(document: CompiledEntity, field_name: Any, *, source: str) -> CompiledField:
    """Find a module-defined field; custom fields and unknown names are 400."""
    if not isinstance(field_name, str) or not field_name:
        raise _field_error("field", "field must be a non-empty string")
    field = next((item for item in document.fields if item.name == field_name), None)
    if field is None:
        raise _field_error("field", f"unknown field {field_name!r}")
    if field.storage == "custom" or field.module == "tenant":
        raise _field_error(
            "field", f"field {field_name!r} is a custom field: edit it on the Fields tab"
        )
    return field


def _check_overridable(prop: Any) -> str:
    """Restrict overrides to the field-manager surface (structural props stay locked)."""
    if not isinstance(prop, str) or prop not in _OVERRIDABLE_PROPERTIES:
        raise _field_error(
            "property",
            f"property {prop!r} cannot be overridden here"
            f" (overridable: {sorted(_OVERRIDABLE_PROPERTIES)})",
        )
    return prop


def _view_patch_to_response(
    row_id: Any, target: str, payload: dict[str, Any], *, entity: str, orphaned: bool
) -> ViewPatchResponse:
    operations = payload.get("operations")
    return ViewPatchResponse(
        id=str(row_id),
        view=_short_view(entity, target),
        target=target,
        operations=[dict(op) for op in operations] if isinstance(operations, list) else [],
        orphaned=orphaned,
    )


def _override_to_response(
    row_id: Any, payload: dict[str, Any], *, orphaned: bool
) -> PropertyOverrideResponse:
    return PropertyOverrideResponse(
        id=str(row_id),
        field=str(payload.get("field")),
        property=str(payload.get("property")),
        value=payload.get("value"),
        orphaned=orphaned,
    )


def _orphan_state(row: Any, document: CompiledEntity, language: str) -> dict[str, Any]:
    """``orphaned`` and ``orphan_reason`` of one customization row.

    The compiler decides for a workflow, on every read; the flag that an
    upgrade left decides for the other kinds.
    """
    if str(row["kind"]) == _WORKFLOW_KIND:
        problem = document.workflow_problem
        reason = problem.text(language) if problem is not None else None
        return {"orphaned": problem is not None, "orphan_reason": reason}
    return {"orphaned": bool(row["is_orphaned"]), "orphan_reason": row["orphan_reason"]}


@router.get(
    "/{entity}/customizations",
    response_model=list[CustomizationItem],
    summary="List the tenant's customizations for one entity",
    responses={
        403: {"description": "Missing the entity read grant."},
        404: {"description": "Unknown entity."},
    },
)
async def list_customizations(
    entity: str,
    ctx: CurrentContext,
    tx: TransactionContext,
    language: CallerLanguage,
    kind: str | None = None,
) -> list[CustomizationItem]:
    """Return this tenant's customization rows in entity scope (any kind)."""
    document = await _compiled_for_customization(entity, ctx, tx)
    await _require_read(entity, ctx, tx)
    if kind is not None and kind not in (
        "view_patch",
        "property_override",
        "custom_field",
        "workflow",
    ):
        raise _field_error("kind", f"unknown customization kind {kind!r}")
    query = (
        "select id, kind, target, payload, is_orphaned, orphan_reason"
        " from meta.customization where tenant_id = $2::uuid"
        " and (target = $1 or target like $1 || '.%')"
    )
    args: list[Any] = [entity, ctx.tenant_id]
    if kind is not None:
        query += " and kind = $3"
        args.append(kind)
    query += " order by created_at, id"
    rows = await tx.connection.fetch(query, *args)
    items: list[CustomizationItem] = []
    for row in rows:
        payload = _coerce_payload(row["payload"])
        items.append(
            CustomizationItem(
                id=str(row["id"]),
                kind=str(row["kind"]),
                target=str(row["target"]),
                payload=payload if payload is not None else {},
                **_orphan_state(row, document, language),
            )
        )
    return items


@router.post(
    "/{entity}/view-patches",
    response_model=ViewPatchResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Save the tenant's patch for one view (one row per view)",
    responses={
        400: {"description": "Invalid view, operations, or a patch already exists."},
        403: {"description": "Missing the Tenant Admin role."},
        404: {"description": "Unknown entity."},
    },
)
async def create_view_patch(
    entity: str, body: ViewPatchCreate, ctx: CurrentContext, tx: TransactionContext
) -> ViewPatchResponse:
    """Validate ops against the compiled layout, then store them as one row."""
    await _require_admin(entity, ctx, tx)
    _refuse_made_entity(entity)
    view_key = _view_key(entity, body.view)
    document = await _compiled_view(entity, view_key, ctx, tx)
    existing = await tx.connection.fetch(
        "select id from meta.customization"
        " where tenant_id = $3::uuid and target = $1 and kind = $2",
        view_key,
        _VIEW_PATCH_KIND,
        ctx.tenant_id,
    )
    if existing:
        raise errors.ValidationError(
            f"View {view_key!r} already has a patch: update it instead",
            field_errors=[{"field": "view", "message": "a patch already exists"}],
        )
    stored = _view_patch_payload(
        body.operations, source=f"view patch for {view_key!r} on {entity!r}"
    )
    _dry_run_view_patch(
        document, view_key, stored["operations"], source=f"view patch for {view_key!r}"
    )
    row = await insert(
        tx.connection,
        CUSTOMIZATION,
        {
            "target": view_key,
            "kind": _VIEW_PATCH_KIND,
            "payload": json.dumps(stored),
            "created_by": _created_by(ctx),
        },
    )
    invalidate_cached_entity(tenant_id=ctx.tenant_id, entity_key=entity)
    return _view_patch_to_response(row["id"], view_key, stored, entity=entity, orphaned=False)


@router.patch(
    "/{entity}/view-patches/{view}",
    response_model=ViewPatchResponse,
    summary="Replace the tenant's patch for one view",
    responses={
        400: {"description": "Invalid operations."},
        403: {"description": "Missing the Tenant Admin role."},
        404: {"description": "Unknown entity, view, or patch."},
    },
)
async def update_view_patch(
    entity: str, view: str, body: ViewPatchUpdate, ctx: CurrentContext, tx: TransactionContext
) -> ViewPatchResponse:
    """Dry-run the new ops against the layout without the old patch, then replace it."""
    await _require_admin(entity, ctx, tx)
    view_key = _view_key(entity, view)
    rows = await tx.connection.fetch(
        "select id, payload, is_orphaned from meta.customization"
        " where tenant_id = $3::uuid and target = $1 and kind = $2 order by created_at, id",
        view_key,
        _VIEW_PATCH_KIND,
        ctx.tenant_id,
    )
    if not rows:
        raise errors.NotFound(f"No patch for view {view_key!r} on {entity!r}")
    stored = _view_patch_payload(
        body.operations, source=f"view patch for {view_key!r} on {entity!r}"
    )
    base = await _document_without(entity, ctx, tx, skip_ids=[str(row["id"]) for row in rows])
    if all(item.key != view_key for item in base.views.values()):
        raise _field_error("view", f"unknown view {view_key!r} for {entity!r}")
    _dry_run_view_patch(base, view_key, stored["operations"], source=f"view patch for {view_key!r}")
    await delete_where(tx.connection, CUSTOMIZATION, {"target": view_key, "kind": _VIEW_PATCH_KIND})
    created = await insert(
        tx.connection,
        CUSTOMIZATION,
        {
            "target": view_key,
            "kind": _VIEW_PATCH_KIND,
            "payload": json.dumps(stored),
            "created_by": _created_by(ctx),
        },
    )
    invalidate_cached_entity(tenant_id=ctx.tenant_id, entity_key=entity)
    return _view_patch_to_response(created["id"], view_key, stored, entity=entity, orphaned=False)


@router.delete(
    "/{entity}/view-patches/{view}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Reset a view to default (delete the tenant's patches for it)",
    responses={
        403: {"description": "Missing the Tenant Admin role."},
        404: {"description": "Unknown entity, view, or patch."},
    },
)
async def delete_view_patch(
    entity: str, view: str, ctx: CurrentContext, tx: TransactionContext
) -> None:
    """Remove every patch row for the view; the compiled layout falls back to default."""
    await _require_admin(entity, ctx, tx)
    view_key = _view_key(entity, view)
    await _compiled_for_customization(entity, ctx, tx)
    deleted = await delete_where(
        tx.connection, CUSTOMIZATION, {"target": view_key, "kind": _VIEW_PATCH_KIND}
    )
    if not deleted:
        raise errors.NotFound(f"No patch for view {view_key!r} on {entity!r}")
    invalidate_cached_entity(tenant_id=ctx.tenant_id, entity_key=entity)


@router.post(
    "/{entity}/property-overrides",
    response_model=PropertyOverrideResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Override one property of a module-defined field",
    responses={
        400: {"description": "Invalid field, property, value, or a loosening change."},
        403: {"description": "Missing the Tenant Admin role."},
        404: {"description": "Unknown entity or field."},
    },
)
async def create_property_override(
    entity: str,
    body: PropertyOverrideCreate,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> PropertyOverrideResponse:
    """Tighten-only: validated against the registry and the module's base value."""
    await _require_admin(entity, ctx, tx)
    _refuse_made_entity(entity)
    document = await _compiled_for_customization(entity, ctx, tx)
    field = _compiled_field(document, body.field, source=f"override on {entity!r}")
    prop = _check_overridable(body.property)
    source = f"property override {body.field!r}.{prop} on {entity!r}"
    from erp_core.metadata.customizations import validate_customization_payload

    stored = validate_customization_payload(
        _PROPERTY_OVERRIDE_KIND,
        {"field": body.field, "property": prop, "value": body.value},
        source=source,
    )
    assert isinstance(stored, dict)
    _check_override(prop, _override_base_value(prop, field), body.value, source=source)
    if prop == "default":
        engine = EngineHandle.for_request(ctx, tx, registries)
        await _check_default(engine, document, field, body.value)
    existing = await tx.connection.fetchval(
        "select id from meta.customization where tenant_id = $5::uuid and target = $1"
        " and kind = $2 and payload->>'field' = $3 and payload->>'property' = $4",
        entity,
        _PROPERTY_OVERRIDE_KIND,
        body.field,
        prop,
        ctx.tenant_id,
    )
    if existing is not None:
        raise errors.ValidationError(
            f"Field {body.field!r} already overrides {prop!r}: update it instead",
            field_errors=[{"field": "property", "message": "an override already exists"}],
        )
    row = await insert(
        tx.connection,
        CUSTOMIZATION,
        {
            "target": entity,
            "kind": _PROPERTY_OVERRIDE_KIND,
            "payload": json.dumps(stored),
            "created_by": _created_by(ctx),
        },
    )
    invalidate_cached_entity(tenant_id=ctx.tenant_id, entity_key=entity)
    return _override_to_response(row["id"], stored, orphaned=False)


@router.patch(
    "/{entity}/property-overrides/{field}/{prop}",
    response_model=PropertyOverrideResponse,
    summary="Change an existing property override",
    responses={
        400: {"description": "Invalid value or a loosening change."},
        403: {"description": "Missing the Tenant Admin role."},
        404: {"description": "Unknown entity, field, or override."},
    },
)
async def update_property_override(
    entity: str,
    field: str,
    prop: str,
    body: PropertyOverrideUpdate,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> PropertyOverrideResponse:
    """Re-check the new value against the module base (without the old row)."""
    await _require_admin(entity, ctx, tx)
    prop = _check_overridable(prop)
    row = await tx.connection.fetchrow(
        "select id, payload, is_orphaned from meta.customization"
        " where tenant_id = $5::uuid and target = $1 and kind = $2"
        " and payload->>'field' = $3 and payload->>'property' = $4",
        entity,
        _PROPERTY_OVERRIDE_KIND,
        field,
        prop,
        ctx.tenant_id,
    )
    if row is None:
        raise errors.NotFound(f"No override for {field!r}.{prop} on {entity!r}")
    source = f"property override {field!r}.{prop} on {entity!r}"
    from erp_core.metadata.customizations import validate_customization_payload

    stored = validate_customization_payload(
        _PROPERTY_OVERRIDE_KIND,
        {"field": field, "property": prop, "value": body.value},
        source=source,
    )
    assert isinstance(stored, dict)
    base = await _document_without(entity, ctx, tx, skip_ids=[str(row["id"])])
    base_field = _compiled_field(base, field, source=source)
    _check_override(prop, _override_base_value(prop, base_field), body.value, source=source)
    if prop == "default" and body.value != (_coerce_payload(row["payload"]) or {}).get("value"):
        engine = EngineHandle.for_request(ctx, tx, registries)
        await _check_default(engine, base, base_field, body.value)
    await update(
        tx.connection,
        CUSTOMIZATION,
        row["id"],
        {"payload": json.dumps(stored), "updated_at": NOW},
    )
    invalidate_cached_entity(tenant_id=ctx.tenant_id, entity_key=entity)
    return _override_to_response(row["id"], stored, orphaned=bool(row["is_orphaned"]))


@router.delete(
    "/{entity}/property-overrides/{field}/{prop}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Remove a property override (the module default applies again)",
    responses={
        403: {"description": "Missing the Tenant Admin role."},
        404: {"description": "Unknown entity, field, or override."},
    },
)
async def delete_property_override(
    entity: str, field: str, prop: str, ctx: CurrentContext, tx: TransactionContext
) -> None:
    """Delete the override row; the compiled field falls back to the module value."""
    await _require_admin(entity, ctx, tx)
    await _compiled_for_customization(entity, ctx, tx)
    # The JSON payload predicate is a read; the rows it finds are deleted by id.
    matched = await tx.connection.fetch(
        "select id from meta.customization where tenant_id = $5::uuid and target = $1"
        " and kind = $2 and payload->>'field' = $3 and payload->>'property' = $4",
        entity,
        _PROPERTY_OVERRIDE_KIND,
        field,
        prop,
        ctx.tenant_id,
    )
    if not matched:
        raise errors.NotFound(f"No override for {field!r}.{prop} on {entity!r}")
    await delete_where(tx.connection, CUSTOMIZATION, {"id": In([item["id"] for item in matched])})
    invalidate_cached_entity(tenant_id=ctx.tenant_id, entity_key=entity)


@router.post(
    "/{entity}/customizations/preview",
    summary="Preview a view patch or property override without saving it",
    responses={
        400: {"description": "Invalid patch or override."},
        403: {"description": "Missing the Tenant Admin role."},
        404: {"description": "Unknown entity, view, or field."},
    },
)
async def preview_customization(
    entity: str, body: CustomizationPreviewRequest, ctx: CurrentContext, tx: TransactionContext
) -> dict[str, Any]:
    """Dry-run the change against the compiled metadata; nothing is persisted."""
    await _require_admin(entity, ctx, tx)
    _refuse_made_entity(entity)
    if body.kind == _VIEW_PATCH_KIND:
        if body.view is None or body.operations is None:
            raise _field_error("kind", "view_patch preview needs 'view' and 'operations'")
        view_key = _view_key(entity, body.view)
        rows = await tx.connection.fetch(
            "select id from meta.customization"
            " where tenant_id = $3::uuid and target = $1 and kind = $2",
            view_key,
            _VIEW_PATCH_KIND,
            ctx.tenant_id,
        )
        base = await _document_without(entity, ctx, tx, skip_ids=[str(row["id"]) for row in rows])
        if all(item.key != view_key for item in base.views.values()):
            raise _field_error("view", f"unknown view {view_key!r} for {entity!r}")
        stored = _view_patch_payload(body.operations, source=f"view patch preview for {view_key!r}")
        layout = _dry_run_view_patch(
            base, view_key, stored["operations"], source="view patch preview"
        )
        short = _short_view(entity, view_key)
        view = next(item for item in base.views.values() if item.key == view_key)
        return {
            "kind": _VIEW_PATCH_KIND,
            "view": short,
            "target": view_key,
            "view_type": view.view_type,
            "layout": layout,
        }
    if body.kind == _PROPERTY_OVERRIDE_KIND:
        if body.field is None or body.property is None:
            raise _field_error(
                "kind", "property_override preview needs 'field', 'property' and 'value'"
            )
        prop = _check_overridable(body.property)
        source = f"property override preview {body.field!r}.{prop} on {entity!r}"
        from erp_core.metadata.customizations import validate_customization_payload

        validate_customization_payload(
            _PROPERTY_OVERRIDE_KIND,
            {"field": body.field, "property": prop, "value": body.value},
            source=source,
        )
        document = await _compiled_for_customization(entity, ctx, tx)
        field = _compiled_field(document, body.field, source=source)
        _check_override(prop, _override_base_value(prop, field), body.value, source=source)
        previewed = field.model_dump()
        previewed[prop] = body.value
        return {
            "kind": _PROPERTY_OVERRIDE_KIND,
            "field": body.field,
            "property": prop,
            "value": body.value,
            "compiled_field": previewed,
        }
    if body.kind == _WORKFLOW_KIND:
        if body.workflow is None:
            raise _field_error("kind", "workflow preview needs 'workflow'")
        preview_document = await _compiled_for_customization(entity, ctx, tx)
        module_base = await _fetch_module_workflow(entity, tx)
        candidate = {**dict(body.workflow), "entity": entity}
        normalized = _check_workflow_candidate(
            candidate,
            entity=entity,
            document=preview_document,
            base=module_base,
            source=f"workflow preview on {entity!r}",
        )
        return {
            "kind": _WORKFLOW_KIND,
            "workflow": normalized,
            "base": module_base,
            "ceiling": "ok",
        }
    raise _field_error(
        "kind", f"unknown preview kind {body.kind!r} (view_patch, property_override, workflow)"
    )


@router.get(
    "/{entity}/orphans",
    response_model=list[CustomizationItem],
    summary="Report orphaned customizations (targets a module upgrade removed)",
    responses={
        403: {"description": "Missing the entity read grant."},
        404: {"description": "Unknown entity."},
    },
)
async def list_orphans(
    entity: str, ctx: CurrentContext, tx: TransactionContext, language: CallerLanguage
) -> list[CustomizationItem]:
    """Return rows that no longer apply so an admin can fix, discard or re-point them.

    The upgrade hook flags them. An invalid workflow is listed whatever its
    flag says: it blocks its documents from the moment the compiler finds it.
    """
    document = await _compiled_for_customization(entity, ctx, tx)
    await _require_read(entity, ctx, tx)
    rows = await tx.connection.fetch(
        "select id, kind, target, payload, is_orphaned, orphan_reason"
        " from meta.customization where tenant_id = $2::uuid"
        " and (target = $1 or target like $1 || '.%')"
        " and (is_orphaned or kind = 'workflow') order by created_at, id",
        entity,
        ctx.tenant_id,
    )
    items: list[CustomizationItem] = []
    for row in rows:
        state = _orphan_state(row, document, language)
        if not state["orphaned"]:
            continue
        payload = _coerce_payload(row["payload"])
        items.append(
            CustomizationItem(
                id=str(row["id"]),
                kind=str(row["kind"]),
                target=str(row["target"]),
                payload=payload if payload is not None else {},
                **state,
            )
        )
    return items


@router.delete(
    "/{entity}/customizations/{customization_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Discard one customization (orphaned or live)",
    responses={
        403: {"description": "Missing the Tenant Admin role."},
        404: {"description": "Unknown entity or customization."},
    },
)
async def discard_customization(
    entity: str, customization_id: str, ctx: CurrentContext, tx: TransactionContext
) -> None:
    """Delete the row by id after checking it sits in this entity's scope."""
    await _require_admin(entity, ctx, tx)
    await _compiled_for_customization(entity, ctx, tx)
    try:
        row_id = UUID(customization_id)
    except ValueError:
        raise errors.NotFound(f"Unknown customization {customization_id!r} on {entity!r}") from None
    # The entity-scope check is a read; the row it finds is deleted by id.
    in_scope = await tx.connection.fetchrow(
        "select id, target, kind, payload from meta.customization"
        " where tenant_id = $3::uuid and id = $1"
        " and (target = $2 or target like $2 || '.%') for update",
        row_id,
        entity,
        ctx.tenant_id,
    )
    if in_scope is None:
        raise errors.NotFound(f"Unknown customization {customization_id!r} on {entity!r}")
    await delete(tx.connection, CUSTOMIZATION, in_scope["id"])
    if in_scope["kind"] == _CUSTOMIZATION_KIND:
        await field_deleted(
            tx.connection,
            tenant_id=UUID(ctx.tenant_id),
            entity_key=str(in_scope["target"]),
            field=_coerce_payload(in_scope["payload"]) or {},
            actor=_created_by(ctx),
        )
    invalidate_cached_entity(tenant_id=ctx.tenant_id, entity_key=entity)


class StringOverrideCreate(BaseModel):
    """One per-language label/string override (issue #254 §4)."""

    model_config = ConfigDict(extra="forbid")

    #: Metadata label path (``crm.Customer.fields.name.label``) or catalog
    #: key (``shell.nav.home``).
    target: str
    language: str
    value: str


class StringOverrideResponse(BaseModel):
    """A stored per-language label/string override."""

    model_config = ConfigDict(extra="forbid")

    id: UUID
    target: str
    language: str
    value: str


def _string_override_to_response(row: Any) -> StringOverrideResponse:
    payload = _coerce_payload(row["payload"]) or {}
    return StringOverrideResponse(
        id=row["id"],
        target=str(row["target"]),
        language=str(payload.get("language", "")),
        value=str(payload.get("value", "")),
    )


async def _require_tenant_admin(ctx: CurrentContext) -> None:
    # String overrides are tenant chrome, not entity data: the Tenant
    # Admin role gates them without an entity module check.
    if _ADMIN_ROLE not in ctx.roles:
        raise forbidden("core.tenant", "write")


@router.get(
    "/string-overrides",
    response_model=list[StringOverrideResponse],
    summary="List the tenant's per-language string overrides",
    responses={403: {"description": "Missing the Tenant Admin role."}},
)
async def list_string_overrides(
    ctx: CurrentContext, tx: TransactionContext
) -> list[StringOverrideResponse]:
    """Return this tenant's ``string_override`` rows for admin management."""
    await _require_tenant_admin(ctx)
    rows = await tx.connection.fetch(
        "select id, target, payload from meta.customization"
        " where tenant_id = $1::uuid and kind = 'string_override' order by created_at, id",
        ctx.tenant_id,
    )
    return [_string_override_to_response(row) for row in rows]


@router.post(
    "/string-overrides",
    response_model=StringOverrideResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Override one string for this tenant in one language",
    responses={
        400: {"description": "Invalid target, language or value."},
        403: {"description": "Missing the Tenant Admin role."},
    },
)
async def create_string_override(
    body: StringOverrideCreate, ctx: CurrentContext, tx: TransactionContext
) -> StringOverrideResponse:
    """Store a per-language label/string override (tenant admin only)."""
    await _require_tenant_admin(ctx)
    if not body.target or len(body.target) > 500:
        raise errors.ValidationError(
            "string_override needs a non-empty target (max 500 chars)",
            field_errors=[{"field": "target", "code": "invalid", "message": "invalid target"}],
            code="invalid",
        )
    from erp_core.metadata.customizations import validate_customization_payload

    stored = validate_customization_payload(
        "string_override",
        {"language": body.language, "value": body.value},
        source=f"string override {body.target!r}",
    )
    assert isinstance(stored, dict)
    row = await insert(
        tx.connection,
        CUSTOMIZATION,
        {
            "target": body.target,
            "kind": "string_override",
            "payload": json.dumps(stored),
            "created_by": _created_by(ctx),
        },
    )
    return _string_override_to_response(row)


@router.delete(
    "/string-overrides/{override_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Discard one per-language string override",
    responses={
        403: {"description": "Missing the Tenant Admin role."},
        404: {"description": "Unknown string override."},
    },
)
async def delete_string_override(
    override_id: str, ctx: CurrentContext, tx: TransactionContext
) -> None:
    """Delete a ``string_override`` row by id."""
    await _require_tenant_admin(ctx)
    try:
        row_id = UUID(override_id)
    except ValueError:
        raise errors.NotFound(f"Unknown string override {override_id!r}") from None
    deleted = await delete(tx.connection, CUSTOMIZATION, row_id, where={"kind": "string_override"})
    if deleted is None:
        raise errors.NotFound(f"Unknown string override {override_id!r}")


@router.post(
    "/{entity}/customizations/{customization_id}/repoint",
    response_model=CustomizationItem,
    summary="Re-point an orphaned customization at a live target",
    responses={
        400: {"description": "Invalid target, or the change would not apply."},
        403: {"description": "Missing the Tenant Admin role."},
        404: {"description": "Unknown entity or customization."},
    },
)
async def repoint_customization(
    entity: str,
    customization_id: str,
    body: RepointRequest,
    ctx: CurrentContext,
    tx: TransactionContext,
) -> CustomizationItem:
    """Move a view patch to a live view (or an override to a live field).

    The new target is validated with the same dry run as a fresh write;
    the orphan flag clears only because the target is live again.
    """
    await _require_admin(entity, ctx, tx)
    await _compiled_for_customization(entity, ctx, tx)
    try:
        row_id = UUID(customization_id)
    except ValueError:
        raise errors.NotFound(f"Unknown customization {customization_id!r} on {entity!r}") from None
    row = await tx.connection.fetchrow(
        "select id, kind, target, payload, is_orphaned, orphan_reason from meta.customization"
        " where tenant_id = $3::uuid and id = $1 and (target = $2 or target like $2 || '.%')",
        row_id,
        entity,
        ctx.tenant_id,
    )
    if row is None:
        raise errors.NotFound(f"Unknown customization {customization_id!r} on {entity!r}")
    kind = str(row["kind"])
    payload = _coerce_payload(row["payload"]) or {}
    if kind == _VIEW_PATCH_KIND:
        if body.target is None:
            raise _field_error("target", "re-pointing a view patch needs 'target'")
        new_key = _view_key(entity, body.target)
        operations = payload.get("operations")
        if not isinstance(operations, list) or not operations:
            raise _field_error("target", "stored patch has no operations to re-point")
        document = await _compiled_for_customization(entity, ctx, tx)
        if all(item.key != new_key for item in document.views.values()):
            raise _field_error("target", f"unknown view {new_key!r} for {entity!r}")
        _dry_run_view_patch(
            document,
            new_key,
            [dict(op) for op in operations if isinstance(op, dict)],
            source=f"re-pointed view patch to {new_key!r}",
        )
        stored = dict(payload)
        if isinstance(stored.get("target"), str):
            stored["target"] = new_key
        await update(
            tx.connection,
            CUSTOMIZATION,
            row["id"],
            {"target": new_key, "payload": json.dumps(stored), **_LIVE_AGAIN, "updated_at": NOW},
        )
    elif kind == _PROPERTY_OVERRIDE_KIND:
        if body.field is None:
            raise _field_error("field", "re-pointing an override needs 'field'")
        prop = str(payload.get("property"))
        _check_overridable(prop)
        document = await _compiled_for_customization(entity, ctx, tx)
        base_field = _compiled_field(
            document, body.field, source=f"re-pointed override on {entity!r}"
        )
        _check_override(
            prop,
            _override_base_value(prop, base_field),
            payload.get("value"),
            source=f"re-pointed override {body.field!r}.{prop} on {entity!r}",
        )
        stored = {**payload, "field": body.field}
        await update(
            tx.connection,
            CUSTOMIZATION,
            row["id"],
            {"payload": json.dumps(stored), **_LIVE_AGAIN, "updated_at": NOW},
        )
    else:
        raise _field_error("kind", f"customizations of kind {kind!r} cannot be re-pointed here")
    invalidate_cached_entity(tenant_id=ctx.tenant_id, entity_key=entity)
    refreshed = await tx.connection.fetchrow(
        "select kind, target, payload from meta.customization"
        " where id = $1 and tenant_id = $2::uuid",
        row["id"],
        ctx.tenant_id,
    )
    assert refreshed is not None
    live_payload = _coerce_payload(refreshed["payload"]) or {}
    return CustomizationItem(
        id=str(row["id"]),
        kind=str(refreshed["kind"]),
        target=str(refreshed["target"]),
        payload=live_payload,
        orphaned=False,
        orphan_reason=None,
    )


# ---------------------------------------------------------------------------
# Tenant workflows (issue #44, ARCHITECTURE.md §16).
#
# One ``workflow`` customization row per entity replaces the module's
# workflow outright (validated with the same schema and semantic rules,
# plus the permission ceiling: roles may narrow but never widen,
# conditions may be added or AND-tightened but never replaced, new paths
# between module states are rejected and added states must be side states
# of exactly one module state). Preview dry-runs the ceiling
# against the live module workflow before anything is persisted.
# ---------------------------------------------------------------------------


def _workflow_module_base(
    module_row: Any,
) -> dict[str, Any] | None:
    """Parse a ``meta.workflow`` row into a normalized base (or None)."""
    if module_row is None:
        return None
    import json as _json

    raw = module_row["definition"]
    definition = _json.loads(raw) if isinstance(raw, str) else raw
    if not isinstance(definition, dict) or not definition:
        return None
    return dict(definition)


async def _fetch_module_workflow(entity: str, tx: TransactionContext) -> dict[str, Any] | None:
    """Return the module's normalized workflow for one entity (or None)."""
    row = await tx.connection.fetchrow(
        "select entity_key, module, name, definition from meta.workflow"
        " where entity_key = $1 and is_active",
        entity,
    )
    base = _workflow_module_base(row)
    if base is None:
        return None
    if "entity" not in base:
        base["entity"] = entity
    return base


def _check_workflow_candidate(
    candidate: dict[str, Any],
    *,
    entity: str,
    document: CompiledEntity,
    base: dict[str, Any] | None,
    source: str,
) -> dict[str, Any]:
    """Validate a tenant workflow payload (shape, ceiling, field refs)."""
    from erp_core.metadata.workflows import check_tenant_workflow

    try:
        return check_tenant_workflow(
            candidate,
            entity_key=entity,
            base=base,
            field_names={item.name for item in document.fields},
            submittable=document.is_submittable,
            source=source,
        )
    except errors.ValidationError as exc:
        raise _field_error("workflow", str(exc)) from exc


async def _workflow_response(
    entity: str, ctx: CurrentContext, tx: TransactionContext, language: str
) -> WorkflowResponse:
    """Build the effective-workflow response (base plus tenant override)."""
    document = await _compiled_for_customization(entity, ctx, tx)
    base = await _fetch_module_workflow(entity, tx)
    customized = await tx.connection.fetchval(
        "select exists (select 1 from meta.customization"
        " where tenant_id = $3::uuid and target = $1 and kind = $2)",
        entity,
        _WORKFLOW_KIND,
        ctx.tenant_id,
    )
    effective = document.workflow if isinstance(document.workflow, dict) else None
    problem = document.workflow_problem
    return WorkflowResponse(
        entity=entity,
        workflow=dict(effective) if effective else None,
        base=base,
        customized=customized,
        orphaned=problem is not None,
        orphan_reason=problem.text(language) if problem is not None else None,
    )


@router.get(
    "/{entity}/workflow",
    response_model=WorkflowResponse,
    summary="Read the effective workflow for one entity",
    responses={
        403: {"description": "Missing the entity read grant."},
        404: {"description": "Unknown entity."},
    },
)
async def get_workflow(
    entity: str, ctx: CurrentContext, tx: TransactionContext, language: CallerLanguage
) -> WorkflowResponse:
    """Return the module workflow plus the tenant's override (if any)."""
    await _compiled_for_customization(entity, ctx, tx)
    await _require_read(entity, ctx, tx)
    return await _workflow_response(entity, ctx, tx, language)


@router.put(
    "/{entity}/workflow",
    response_model=WorkflowResponse,
    summary="Replace the tenant's workflow for one entity",
    responses={
        400: {"description": "Invalid workflow or a ceiling violation."},
        403: {"description": "Missing the Tenant Admin role."},
        404: {"description": "Unknown entity."},
    },
)
async def put_workflow(
    entity: str,
    body: WorkflowPutRequest,
    ctx: CurrentContext,
    tx: TransactionContext,
    language: CallerLanguage,
) -> WorkflowResponse:
    """Validate (shape, ceiling, preview) then upsert the single workflow row."""
    await _require_admin(entity, ctx, tx)
    _refuse_made_entity(entity)
    document = await _compiled_for_customization(entity, ctx, tx)
    base = await _fetch_module_workflow(entity, tx)
    candidate: dict[str, Any] = {
        "workflow": body.workflow or f"{entity} tenant workflow",
        "entity": entity,
        "states": [dict(state) for state in body.states],
        "transitions": [dict(transition) for transition in body.transitions],
    }
    _check_workflow_candidate(
        candidate,
        entity=entity,
        document=document,
        base=base,
        source=f"tenant workflow on {entity!r}",
    )
    from erp_core.metadata.customizations import validate_customization_payload

    stored = validate_customization_payload(
        _WORKFLOW_KIND, candidate, source=f"tenant workflow on {entity!r}"
    )
    assert isinstance(stored, dict)
    existing = await tx.connection.fetchrow(
        "select id from meta.customization where tenant_id = $3::uuid and target = $1"
        " and kind = $2 order by created_at desc limit 1",
        entity,
        _WORKFLOW_KIND,
        ctx.tenant_id,
    )
    if existing is None:
        await insert(
            tx.connection,
            CUSTOMIZATION,
            {
                "target": entity,
                "kind": _WORKFLOW_KIND,
                "payload": json.dumps(stored),
                "created_by": _created_by(ctx),
            },
        )
    else:
        await update(
            tx.connection,
            CUSTOMIZATION,
            existing["id"],
            {"payload": json.dumps(stored), "updated_at": NOW, **_LIVE_AGAIN},
        )
    invalidate_cached_entity(tenant_id=ctx.tenant_id, entity_key=entity)
    return await _workflow_response(entity, ctx, tx, language)


@router.delete(
    "/{entity}/workflow",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Reset the workflow to the module default",
    responses={
        403: {"description": "Missing the Tenant Admin role."},
        404: {"description": "Unknown entity or workflow."},
    },
)
async def delete_workflow(entity: str, ctx: CurrentContext, tx: TransactionContext) -> None:
    """Delete the tenant's workflow row; the module workflow applies again."""
    await _require_admin(entity, ctx, tx)
    await _compiled_for_customization(entity, ctx, tx)
    deleted = await delete_where(
        tx.connection, CUSTOMIZATION, {"target": entity, "kind": _WORKFLOW_KIND}
    )
    if not deleted:
        raise errors.NotFound(f"No tenant workflow on {entity!r}")
    invalidate_cached_entity(tenant_id=ctx.tenant_id, entity_key=entity)
