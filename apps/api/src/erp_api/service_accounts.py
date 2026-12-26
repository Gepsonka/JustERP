"""Service accounts for administrators (ADR 0014): ``/api/v1/access/service-accounts``.

An account signs a program in with a secret and does what its scopes allow. The
rules of giving rights and of secrets are in
:mod:`erp_core.kernel.account_admin`; this module checks who asks, that the
record types and records exist, and shows the result. A secret is in the answer
of the request that issues it and nowhere else.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Annotated, Any
from uuid import UUID, uuid4

from erp_core import errors
from erp_core.deps import CurrentContext, TransactionContext
from erp_core.engine import EngineHandle
from erp_core.kernel import KERNEL_NAME, account_admin
from erp_core.metadata.compiler import get_compiled_entity
from erp_core.permissions import PermissionStore, granted_permlevels
from erp_core.registries import EngineRegistries, get_engine_registries
from erp_core.service_accounts import (
    MAX_LIMIT_VALUES,
    SCOPE_ACTIONS,
    AccountAccess,
    RecordLimit,
    Scope,
    load_guarantor,
    parse_limits,
    parse_scopes,
    stored_json,
)
from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field

from erp_api.auth_admin import get_admin_client
from erp_api.i18n import caller_language
from erp_api.navigation import _nav_label
from erp_api.ratelimit import require_rate_limit
from erp_api.resource.read import list_documents
from erp_api.tenant_scope import enabled_modules

router = APIRouter(
    prefix="/api/v1/access/service-accounts",
    tags=["service accounts"],
    dependencies=[Depends(require_rate_limit)],
)

type Registries = Annotated[EngineRegistries, Depends(get_engine_registries)]

#: Actions that only a document with a submitted state knows.
_LIFECYCLE_ACTIONS = frozenset({"submit", "cancel", "amend"})


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------
class ScopeModel(BaseModel):
    """What the account may do with one record type."""

    model_config = ConfigDict(extra="forbid")

    entity: str = Field(description="Record type, such as `sales.SalesOrder`.")
    actions: list[str] = Field(
        description=f"Any of {', '.join(SCOPE_ACTIONS)}. `read` is always included."
    )
    field_levels: list[int] = Field(
        default=[], description="Field levels above 0 the account may use as well."
    )


class LimitModel(BaseModel):
    """The only records of one type the account works with, such as one company."""

    model_config = ConfigDict(extra="forbid")

    entity: str
    values: list[UUID] = Field(min_length=1, max_length=MAX_LIMIT_VALUES)


class ServiceAccountCreate(BaseModel):
    """A new account. Without scopes it can sign in and do nothing."""

    model_config = ConfigDict(extra="forbid")

    name: str
    description: str | None = None
    scopes: list[ScopeModel] = []
    limits: list[LimitModel] = []


class ServiceAccountPatch(BaseModel):
    """What is left out stays. `version` is the one you read."""

    model_config = ConfigDict(extra="forbid")

    version: int
    name: str | None = None
    description: str | None = None
    enabled: bool | None = None
    scopes: list[ScopeModel] | None = None
    limits: list[LimitModel] | None = None


class SecretIssue(BaseModel):
    """How a new secret takes over from the one before."""

    model_config = ConfigDict(extra="forbid")

    overlap_hours: int = Field(
        default=24,
        ge=0,
        le=int(account_admin.MAX_OVERLAP.total_seconds()) // 3600,
        description="How long the secret before this one still works. 0 ends it at once.",
    )
    expires_in_days: int | None = Field(
        default=None, ge=1, le=3650, description="When the new secret ends. Never by default."
    )


class SecretOut(BaseModel):
    """A secret that works now. Only its last characters are known."""

    id: UUID
    hint: str
    created_at: datetime
    created_by: UUID | None
    created_by_name: str | None
    expires_at: datetime | None
    last_used_at: datetime | None


class IssuedSecretOut(BaseModel):
    """The one answer that holds the secret."""

    id: UUID
    client_id: UUID
    client_secret: str
    expires_at: datetime | None


class ServiceAccountOut(BaseModel):
    """An account as administrators see it."""

    id: UUID = Field(description="Also the `client_id` to sign in with.")
    user_id: UUID = Field(description="Who the history names for the account's changes.")
    name: str
    description: str | None
    enabled: bool
    scopes: list[ScopeModel]
    limits: list[LimitModel]
    granted_by: UUID | None
    granted_by_name: str | None
    not_in_effect: dict[str, list[str]] = Field(
        description=(
            "Per record type, what the scopes name but the account can't do now, because"
            " somebody who answers for it may not do it (any more)."
        )
    )
    secrets: list[SecretOut]
    created_at: datetime
    version: int


class ServiceAccountListOut(BaseModel):
    """Every account of the tenant."""

    items: list[ServiceAccountOut]


class RecordTypeOut(BaseModel):
    """A record type and what the caller may give an account on it."""

    entity: str
    module: str
    label: str
    actions: list[str]
    field_levels: list[int]


class ScopeOptionsOut(BaseModel):
    """What the caller may put into scopes."""

    items: list[RecordTypeOut]


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------
def _administer(ctx: CurrentContext) -> tuple[UUID, UUID]:
    """The tenant and the person, for administrators only."""
    from erp_api.access import ADMIN_ROLES

    if not set(ctx.roles) & ADMIN_ROLES:
        raise errors.PermissionDenied("service accounts", "administer")
    return UUID(ctx.tenant_id), UUID(ctx.user_id)


async def _present(tx: TransactionContext, tenant_id: UUID, rows: Sequence[Any]) -> list[Any]:
    """Accounts with their live secrets and the names of the people involved."""
    secrets = await tx.connection.fetch(
        "SELECT id, account_id, hint, created_at, created_by, expires_at, last_used_at"
        " FROM core.service_account_secret WHERE tenant_id = $1 AND account_id = ANY($2::uuid[])"
        " AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at > now())"
        " ORDER BY created_at DESC, id",
        tenant_id,
        [row["id"] for row in rows],
    )
    people = {row["granted_by"] for row in rows} | {secret["created_by"] for secret in secrets}
    names = {
        person["id"]: person["display_name"]
        for person in await tx.connection.fetch(
            'SELECT u.id, u.display_name FROM core."user" u WHERE u.id = ANY($1::uuid[])'
            " AND EXISTS (SELECT 1 FROM core.tenant_member m"
            " WHERE m.tenant_id = $2 AND m.user_id = u.id)",
            [person for person in people if person is not None],
            tenant_id,
        )
    }
    accounts = []
    for row in rows:
        own = [secret for secret in secrets if secret["account_id"] == row["id"]]
        accounts.append(
            ServiceAccountOut(
                id=row["id"],
                user_id=row["auth_user_id"],
                name=row["name"],
                description=row["description"],
                enabled=row["enabled"],
                scopes=stored_json(row["scopes"]),
                limits=stored_json(row["limits"]),
                granted_by=row["granted_by"],
                granted_by_name=names.get(row["granted_by"]),
                not_in_effect=await _not_in_effect(tx, tenant_id, row, own),
                secrets=[
                    SecretOut(**dict(secret), created_by_name=names.get(secret["created_by"]))
                    for secret in own
                ],
                created_at=row["created_at"],
                version=row["version"],
            )
        )
    return accounts


async def _not_in_effect(
    tx: TransactionContext, tenant_id: UUID, row: Any, secrets: Sequence[Any]
) -> dict[str, list[str]]:
    """What the account lacks with at least one of its secrets."""
    missing: dict[str, set[str]] = {}
    issuers = {secret["created_by"] for secret in secrets} or {row["granted_by"]}
    for issuer in issuers:
        people = {row["granted_by"], issuer}
        guarantors = (
            []
            if None in people
            else [
                await load_guarantor(tx.connection, tenant_id=tenant_id, user_id=person)
                for person in people
            ]
        )
        access = account_admin.guaranteed_access(row, guarantors=guarantors)
        gaps = await account_admin.unheld_actions(tx.connection, tenant_id, access)
        for entity, actions in gaps.items():
            missing.setdefault(entity, set()).update(actions)
    order = {action: place for place, action in enumerate(SCOPE_ACTIONS)}
    return {
        entity: sorted(actions, key=lambda action: (order.get(action, len(order)), action))
        for entity, actions in sorted(missing.items())
    }


async def _open_entities(tx: TransactionContext, tenant_id: UUID) -> dict[str, Any]:
    """The record types a scope can name: installed, enabled here and open to accounts."""
    rows = await tx.connection.fetch(
        "SELECT key, module, label, is_submittable FROM meta.entity"
        " WHERE is_active AND NOT is_child AND NOT is_singleton"
        " AND NOT coalesce((definition ->> 'people_only')::boolean, false) ORDER BY key"
    )
    modules = await enabled_modules(tx, tenant_id) | {KERNEL_NAME}
    return {row["key"]: row for row in rows if row["module"] in modules}


async def _field_levels(tx: TransactionContext, tenant_id: UUID, entity: str) -> frozenset[int]:
    """The field levels above 0 in use on a record type, the tenant's own changes included."""
    compiled, _ = await get_compiled_entity(tx, tenant_id=tenant_id, entity_key=entity)
    return frozenset(item.permlevel for item in compiled.fields) - {0}


@router.get("", response_model=ServiceAccountListOut, summary="List the service accounts")
async def list_service_accounts(
    ctx: CurrentContext, tx: TransactionContext
) -> ServiceAccountListOut:
    """Every account that is not deleted, by name. Secrets are never shown again."""
    tenant_id, _ = _administer(ctx)
    rows = await tx.connection.fetch(
        "SELECT * FROM core.service_account WHERE tenant_id = $1 AND deleted_at IS NULL"
        " ORDER BY lower(name), id",
        tenant_id,
    )
    return ServiceAccountListOut(items=await _present(tx, tenant_id, rows))


@router.get(
    "/record-types", response_model=ScopeOptionsOut, summary="List what you can give an account"
)
async def list_record_types(
    ctx: CurrentContext,
    tx: TransactionContext,
    language: Annotated[str, Depends(caller_language)],
) -> ScopeOptionsOut:
    """The record types a scope can name, each with the actions you hold yourself."""
    tenant_id, person = _administer(ctx)
    entities = await _open_entities(tx, tenant_id)
    levels = {key: await _field_levels(tx, tenant_id, key) for key in entities}
    everything = AccountAccess(
        account_id=person,
        user_id=uuid4(),
        name="",
        scopes=tuple(Scope(key, frozenset(SCOPE_ACTIONS), levels[key]) for key in entities),
        guarantors=(await load_guarantor(tx.connection, tenant_id=tenant_id, user_id=person),),
    )
    store = PermissionStore(account=everything)
    items = []
    for key, row in entities.items():
        bundle = await store.for_entity(tx.connection, tenant_id=tenant_id, entity_key=key)
        held = {
            right for grant in bundle.permissions if not grant.permlevel for right in grant.rights
        }
        actions = [
            action
            for action in SCOPE_ACTIONS
            if action in held and (row["is_submittable"] or action not in _LIFECYCLE_ACTIONS)
        ]
        if "read" not in actions:
            continue
        readable = granted_permlevels(bundle, roles=(), entity_key=key, right="read")
        items.append(
            RecordTypeOut(
                entity=key,
                module=row["module"],
                label=_nav_label(language, row["module"], row["label"], entity_key=key),
                actions=actions,
                field_levels=sorted(set(readable) - {0}),
            )
        )
    return ScopeOptionsOut(items=items)


@router.get("/{account_id}", response_model=ServiceAccountOut, summary="Read a service account")
async def read_service_account(
    account_id: UUID, ctx: CurrentContext, tx: TransactionContext
) -> ServiceAccountOut:
    """One account with its scopes, limits and live secrets."""
    tenant_id, _ = _administer(ctx)
    return await _read(tx, tenant_id, account_id)


async def _read(tx: TransactionContext, tenant_id: UUID, account_id: UUID) -> ServiceAccountOut:
    row = await account_admin.read_account(tx.connection, tenant_id, account_id)
    account: ServiceAccountOut = (await _present(tx, tenant_id, [row]))[0]
    return account


# ---------------------------------------------------------------------------
# Changing
# ---------------------------------------------------------------------------
async def _checked_scopes(
    tx: TransactionContext, tenant_id: UUID, wanted: Sequence[ScopeModel]
) -> tuple[Scope, ...]:
    """Scopes on record types that exist here and are open to accounts."""
    scopes = parse_scopes([scope.model_dump() for scope in wanted])
    entities = await _open_entities(tx, tenant_id)
    for scope in scopes:
        entity = entities.get(scope.entity)
        if entity is None:
            message = f"{scope.entity} is not a record type an account can use"
        elif scope.actions & _LIFECYCLE_ACTIONS and not entity["is_submittable"]:
            message = f"{scope.entity} can't be submitted, cancelled or amended"
        else:
            continue
        raise errors.ValidationError(
            f"Invalid scopes: {message}", field_errors=[{"field": "scopes", "message": message}]
        )
    return scopes


async def _checked_limits(
    engine: EngineHandle, wanted: Sequence[LimitModel]
) -> tuple[RecordLimit, ...]:
    """Limits on records that the caller can see."""
    limits = parse_limits([limit.model_dump(mode="json") for limit in wanted])
    entities = await _open_entities(engine.tx, engine.tenant_id)
    for limit in limits:
        found: set[str] = set()
        if limit.entity in entities:
            page = await list_documents(
                engine,
                limit.entity,
                filters=json.dumps({"field": "id", "op": "in", "value": list(limit.values)}),
                fields="id",
                order_by=None,
                limit=MAX_LIMIT_VALUES,
                cursor=None,
            )
            found = {str(item["id"]) for item in page["items"]}
        missing = [value for value in limit.values if value not in found]
        if missing:
            message = f"unknown {limit.entity} {missing[0]}"
            raise errors.ValidationError(
                f"Invalid limits: {message}", field_errors=[{"field": "limits", "message": message}]
            )
    return limits


@router.post(
    "", response_model=ServiceAccountOut, status_code=201, summary="Create a service account"
)
async def create_service_account(
    body: ServiceAccountCreate, ctx: CurrentContext, tx: TransactionContext, registries: Registries
) -> ServiceAccountOut:
    """Create an account. It can't sign in until you issue a secret for it."""
    tenant_id, person = _administer(ctx)
    engine = EngineHandle.for_request(ctx, tx, registries)
    scopes = await _checked_scopes(tx, tenant_id, body.scopes)
    limits = await _checked_limits(engine, body.limits)
    client = get_admin_client()
    # An identity without a password and with an address that receives no mail:
    # nobody can sign in to the web app with it.
    identity = await client.create_user(f"service-account-{uuid4()}@service-accounts.invalid")
    try:
        row = await account_admin.create_account(
            tx.connection,
            tenant_id,
            auth_user_id=UUID(identity),
            name=body.name,
            description=body.description,
            scopes=scopes,
            limits=limits,
            person=person,
        )
    except BaseException:
        await client.delete_user(identity)
        raise
    return await _read(tx, tenant_id, row["id"])


@router.patch("/{account_id}", response_model=ServiceAccountOut, summary="Change a service account")
async def change_service_account(
    account_id: UUID,
    body: ServiceAccountPatch,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: Registries,
) -> ServiceAccountOut:
    """Change an account; it holds from the account's next request.

    Saving scopes or limits, or enabling the account, needs every right its
    scopes give, not only the new ones.
    """
    tenant_id, person = _administer(ctx)
    engine = EngineHandle.for_request(ctx, tx, registries)
    await account_admin.change_account(
        tx.connection,
        tenant_id,
        account_id,
        version=body.version,
        person=person,
        name=body.name,
        description=body.description,
        enabled=body.enabled,
        scopes=None if body.scopes is None else await _checked_scopes(tx, tenant_id, body.scopes),
        limits=None if body.limits is None else await _checked_limits(engine, body.limits),
    )
    return await _read(tx, tenant_id, account_id)


@router.delete("/{account_id}", status_code=204, summary="Delete a service account")
async def delete_service_account(
    account_id: UUID, ctx: CurrentContext, tx: TransactionContext
) -> Response:
    """Delete an account and its secrets for good. The history keeps its name."""
    tenant_id, _ = _administer(ctx)
    row = await account_admin.delete_account(tx.connection, tenant_id, account_id)
    # Nothing signs in with the identity any more; if this fails it only lies around.
    await get_admin_client().delete_user(str(row["auth_user_id"]))
    return Response(status_code=204)


@router.post(
    "/{account_id}/secrets",
    response_model=IssuedSecretOut,
    status_code=201,
    summary="Issue a secret",
)
async def issue_service_account_secret(
    account_id: UUID,
    body: SecretIssue,
    ctx: CurrentContext,
    tx: TransactionContext,
    response: Response,
) -> IssuedSecretOut:
    """Issue a secret; it is shown only in this answer.

    The secret before it works for `overlap_hours` more, so that you can change
    the program over. An account has at most two at a time.
    """
    tenant_id, person = _administer(ctx)
    issued = await account_admin.issue_secret(
        tx.connection,
        tenant_id,
        account_id,
        person=person,
        overlap=timedelta(hours=body.overlap_hours),
        lifetime=None if body.expires_in_days is None else timedelta(days=body.expires_in_days),
    )
    response.headers["Cache-Control"] = "no-store"
    return IssuedSecretOut(
        id=issued.id,
        client_id=account_id,
        client_secret=issued.secret,
        expires_at=issued.expires_at,
    )


@router.delete("/{account_id}/secrets/{secret_id}", status_code=204, summary="Revoke a secret")
async def revoke_service_account_secret(
    account_id: UUID, secret_id: UUID, ctx: CurrentContext, tx: TransactionContext
) -> Response:
    """End a secret and every token made with it, at once."""
    tenant_id, _ = _administer(ctx)
    await account_admin.revoke_secret(tx.connection, tenant_id, account_id, secret_id)
    return Response(status_code=204)
