"""Permission inspector API (issue #92, slice 1).

``GET /api/v1/permissions/inspect`` answers "can user X do action Y on
document Z, and why": it returns the verdict plus one entry per
enforcement layer (module profile, role rights, if-owner, permlevel,
record rules, user permissions, shares) naming which layer allowed or
denied the action. Tenant admins only; a tenant can never inspect
another tenant's users.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Annotated, Any
from uuid import UUID

from erp_core import errors
from erp_core.db import current_roles_for
from erp_core.deps import CurrentContext, TransactionContext
from erp_core.engine import EngineHandle
from erp_core.metadata.compiler import CompiledEntity, get_compiled_entity
from erp_core.permissions import (
    RIGHTS,
    DocumentShareRow,
    PermissionBundle,
    granted_permlevels,
    record_filter,
    share_grants,
)
from erp_core.registries import EngineRegistries, get_engine_registries
from fastapi import Depends, Query
from fastapi.responses import JSONResponse
from fastapi.routing import APIRouter
from pydantic import BaseModel

from erp_api.ratelimit import require_rate_limit
from erp_api.resource.common import _check_entity_key
from erp_api.resource.compiled import (
    CompiledRequest,
    _bundle_for,
    _compile_rule_node,
    _qualified,
    _read_spec,
    _user_permission_clause,
    action_allowed,
    document_matches,
    level0_field_names,
)
from erp_api.resource.row_access import rows_reachable

router = APIRouter(
    prefix="/api/v1/permissions",
    tags=["permissions"],
    dependencies=[Depends(require_rate_limit)],
)

RegistriesContext = Annotated[EngineRegistries, Depends(get_engine_registries)]

# Roles allowed to inspect other users. "Tenant Admin" is the legacy seed
# name still created by ``erp modules install``; "Administrator" and
# "System Manager" are the #92 standard roles.
_INSPECTOR_ROLES = frozenset({"Tenant Admin", "Administrator", "System Manager"})


class InspectorLayer(BaseModel):
    """One enforcement layer's contribution to the verdict."""

    layer: str
    effect: str  # "allow" | "deny" | "neutral"
    detail: dict[str, Any]


class InspectorResult(BaseModel):
    """Verdict plus the per-layer reasoning behind it."""

    user_id: str
    entity_key: str
    right: str
    document_id: str | None
    allowed: bool
    layers: list[InspectorLayer]


def _link_targets(compiled: CompiledEntity) -> list[dict[str, Any]]:
    return [
        {
            "field": item.name,
            "target": item.target,
            "ignore_user_permissions": item.ignore_user_permissions,
        }
        for item in compiled.fields
        if item.type == "link" and item.target
    ]


async def _inspect(
    engine: EngineHandle,
    *,
    target_user_id: UUID,
    target_roles: tuple[str, ...],
    entity_key: str,
    compiled: CompiledEntity,
    right: str,
    document_id: UUID | None,
) -> InspectorResult:
    store = engine.permissions
    layers: list[InspectorLayer] = []

    blocked = await store.for_blocked_modules(
        engine.tx.connection, tenant_id=engine.tenant_id, user_id=target_user_id
    )
    module_denied = compiled.module in blocked
    layers.append(
        InspectorLayer(
            layer="module_profile",
            effect="deny" if module_denied else "neutral",
            detail={
                "blocked_modules": sorted(blocked),
                "entity_module": compiled.module,
            },
        )
    )

    probe = EngineHandle(
        tx=engine.tx,
        registries=engine.registries,
        tenant_id=engine.tenant_id,
        user_id=target_user_id,
        roles=target_roles,
    )
    bundle = await _bundle_for(engine, entity_key)
    request, _ = await _read_spec(probe.tx, probe.tenant_id, entity_key)
    roles_rows = bundle.for_roles(target_roles)
    granting = sorted({row.role for row in roles_rows if right in row.rights})
    owner_only = sorted({row.role for row in roles_rows if right in row.rights and row.if_owner})
    layers.append(
        InspectorLayer(
            layer="role_rights",
            effect="allow" if granting else "deny",
            detail={"granting_roles": granting, "caller_roles": sorted(target_roles)},
        )
    )
    # An owner-only grant decides only where no role grants the right outright.
    outright = any(right in row.rights and not row.if_owner for row in roles_rows)
    is_owner: bool | None = None
    if document_id is not None and owner_only and not outright and not compiled.is_child:
        owner_row = await engine.tx.connection.fetchval(
            'SELECT owner_id FROM "{}"."{}" WHERE id = $1 AND tenant_id = $2'.format(
                compiled.table.split(".", 1)[0], compiled.table.split(".", 1)[1]
            ),
            document_id,
            engine.tenant_id,
        )
        is_owner = owner_row is not None and str(owner_row) == str(target_user_id)
    layers.append(
        InspectorLayer(
            layer="if_owner",
            effect=("allow" if is_owner else "neutral" if is_owner is None else "deny"),
            detail={"owner_only_roles": owner_only, "is_owner": is_owner},
        )
    )
    shared_id, share_rows = await _shares(probe, bundle, request, document_id)
    share_grant = any(
        share_grants(row, right) and (document_id is None or UUID(row.document_id) == shared_id)
        for row in share_rows
    )
    levels = granted_permlevels(bundle, roles=target_roles, entity_key=entity_key, right=right)
    if share_grant:
        levels.add(0)  # A share shows the base fields.
    layers.append(
        InspectorLayer(
            layer="permlevel",
            effect="allow" if levels else "deny",
            detail={
                "granted_permlevels": sorted(levels),
                "base_fields": sorted(level0_field_names(compiled)),
            },
        )
    )
    # Rules without roles apply to everybody; reading comes before every right.
    applicable_rules = [
        {"roles": sorted(rule.roles), "filter": dict(rule.filter)}
        for rule in bundle.record_rules
        if {"read", right} & rule.apply_to
        and (not rule.roles or set(rule.roles) & set(target_roles))
    ]
    rules_hide = document_id is not None and await _narrowed_away(
        probe, replace(bundle, permissions=()), request, document_id, right, user_permissions=False
    )
    layers.append(
        InspectorLayer(
            layer="record_rules",
            effect="deny" if rules_hide else "neutral",
            detail={"applicable_rules": applicable_rules},
        )
    )

    user_rows = await store.for_user_permissions(
        engine.tx.connection, tenant_id=engine.tenant_id, user_id=target_user_id
    )
    link_fields = _link_targets(compiled)
    applicable_rows = [row for row in user_rows if row.apply_to_all or entity_key in row.entities]
    matched = [
        {
            "entity_key": row.entity_key,
            "value": row.value,
            "apply_to_all": row.apply_to_all,
            "entities": sorted(row.entities),
        }
        for row in applicable_rows
    ]
    restricted_targets = {row.entity_key for row in applicable_rows}
    affected = sorted(
        {field["field"] for field in link_fields if field["target"] in restricted_targets}
    )
    if document_id is None:
        restricted = bool(affected) and bool(granting)
    else:
        restricted = await _narrowed_away(
            probe, bundle, request, document_id, right, user_permissions=True
        )
    layers.append(
        InspectorLayer(
            layer="user_permissions",
            effect="deny" if restricted else "neutral",
            detail={"restrictions": matched, "affected_link_fields": affected},
        )
    )
    layers.append(
        InspectorLayer(
            layer="shares",
            effect="allow" if share_grant else "neutral",
            detail={
                "shares": [
                    {
                        "document_id": row.document_id,
                        "can_write": row.can_write,
                        "can_submit": row.can_submit,
                        "can_share": row.can_share,
                    }
                    for row in share_rows
                ],
                "applies_to_document": share_grant,
            },
        )
    )

    if compiled.is_child:
        # Rows follow their parent document: a row's owner and shares decide nothing.
        allowed = not module_denied and await rows_reachable(probe, bundle, right)
    else:
        allowed = not module_denied and (bool(granting) or share_grant)
    if document_id is not None:
        visible = not module_denied and await document_matches(
            probe, bundle, request, document_id, "read"
        )
        layers.append(
            InspectorLayer(
                layer="document_visibility",
                effect="allow" if visible else "deny",
                detail={"visible": visible},
            )
        )
        by_role = is_owner is not False and await _reaches(
            probe, bundle, request, document_id, right
        )
        allowed = allowed and visible and (by_role or (share_grant and not compiled.is_child))
    return InspectorResult(
        user_id=str(target_user_id),
        entity_key=entity_key,
        right=right,
        document_id=str(document_id) if document_id is not None else None,
        allowed=allowed,
        layers=layers,
    )


async def _reaches(
    probe: EngineHandle,
    bundle: PermissionBundle,
    request: CompiledRequest,
    document_id: UUID,
    right: str,
) -> bool:
    """Whether ``right`` extends to a document the user can read."""
    if bundle.is_child and not await document_matches(probe, bundle, request, document_id, right):
        return False
    return await action_allowed(probe, bundle, request, document_id, right)


async def _shares(
    probe: EngineHandle,
    bundle: PermissionBundle,
    request: CompiledRequest,
    document_id: UUID | None,
) -> tuple[UUID | None, list[DocumentShareRow]]:
    """The user's shares that matter, and the document they must name.

    A row comes with its document, so for a child type both are the parent's.
    """
    connection = probe.tx.connection
    entity_keys: tuple[str, ...] = (bundle.entity_key,)
    shared_id = document_id
    if bundle.is_child:
        entity_keys = bundle.parents
        shared_id = await connection.fetchval(
            f"SELECT parent_id FROM {_qualified(request)} WHERE id = $1 AND tenant_id = $2",
            document_id,
            probe.tenant_id,
        )
    shares: list[DocumentShareRow] = []
    for entity_key in entity_keys:
        shares += await probe.permissions.for_document_shares(
            connection, tenant_id=probe.tenant_id, user_id=probe.user_id, entity_key=entity_key
        )
    return shared_id, shares


async def _narrowed_away(
    probe: EngineHandle,
    bundle: PermissionBundle,
    request: CompiledRequest,
    document_id: UUID,
    right: str,
    *,
    user_permissions: bool,
) -> bool:
    """Whether User Permissions, or else record rules, exclude the document."""
    for judged in dict.fromkeys(("read", right)):
        if user_permissions:
            node = await _user_permission_clause(probe, entity_key=bundle.entity_key, right=judged)
        else:
            node = record_filter(
                bundle,
                roles=probe.roles,
                user_id=str(probe.user_id),
                tenant_id=str(probe.tenant_id),
                entity_key=bundle.entity_key,
                right=judged,
            )
        if node is None:
            continue
        clause, values = _compile_rule_node(
            node, request.spec, tenant_id=probe.tenant_id, offset=2, table_alias=None
        )
        if not await _matches(probe, request, document_id, clause, values):
            return True
    return False


async def _matches(
    probe: EngineHandle,
    request: CompiledRequest,
    document_id: UUID,
    clause: str | None,
    values: list[Any],
) -> bool:
    found = await probe.tx.connection.fetchval(
        f"SELECT 1 FROM {_qualified(request)}"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL"
        + (f" AND {clause}" if clause is not None else ""),
        document_id,
        probe.tenant_id,
        *values,
    )
    return found is not None


@router.get(
    "/inspect",
    response_model=InspectorResult,
    responses={
        400: {"description": "Bad entity key or right."},
        403: {"description": "Caller is not a tenant admin."},
        404: {"description": "Unknown entity or foreign user."},
    },
)
async def inspect_permission(
    user_id: Annotated[UUID, Query()],
    entity_key: Annotated[str, Query()],
    right: Annotated[str, Query()],
    document_id: Annotated[UUID | None, Query()] = None,
    *,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: RegistriesContext,
) -> JSONResponse:
    """Explain whether a tenant member may perform an action, and why."""
    if not set(ctx.roles) & _INSPECTOR_ROLES:
        raise errors.PermissionDenied(entity_key, right)
    _check_entity_key(entity_key)
    if right not in RIGHTS:
        raise errors.ValidationError(
            f"Unknown right {right!r}",
            field_errors=[{"field": "right", "message": "not a permission right"}],
        )
    tenant_id = UUID(ctx.tenant_id)
    engine = EngineHandle(
        tx=tx,
        registries=registries,
        tenant_id=tenant_id,
        user_id=UUID(ctx.user_id),
        roles=tuple(ctx.roles),
    )
    member = await tx.connection.fetchval(
        'SELECT id FROM core."user" WHERE id = $1 AND active_tenant_id = $2',
        user_id,
        tenant_id,
    )
    if member is None:
        raise errors.NotFound(f"Unknown user {user_id} in this tenant")
    try:
        compiled, _ = await get_compiled_entity(tx, tenant_id=tenant_id, entity_key=entity_key)
    except errors.NotFound as exc:
        raise errors.NotFound(f"Unknown entity {entity_key!r}") from exc
    target_roles = await current_roles_for(tx.connection, tenant_id=tenant_id, user_id=user_id)
    result = await _inspect(
        engine,
        target_user_id=user_id,
        target_roles=tuple(target_roles),
        entity_key=entity_key,
        compiled=compiled,
        right=right,
        document_id=document_id,
    )
    return JSONResponse(content=result.model_dump())
