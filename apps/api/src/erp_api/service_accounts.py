"""Service accounts for administrators (ADR 0014): ``/api/v1/access/service-accounts``.

An account signs a program in with a secret and does what its scopes allow. The
rules of giving rights and of secrets are in
:mod:`erp_core.kernel.account_admin`; this module checks who asks and that the
records of a limit exist, and shows the result. A secret is in the answer
of the request that issues it and nowhere else.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Annotated, Any
from uuid import UUID, uuid4

from erp_core import errors
from erp_core.custom_entities.names import BUILDER, NAMESPACE
from erp_core.deps import CurrentContext, TransactionContext
from erp_core.engine import EngineHandle
from erp_core.i18n.catalog import kernel_translate
from erp_core.identity import get_identity_directory
from erp_core.kernel import account_admin
from erp_core.metadata.compiler import get_compiled_entities
from erp_core.permissions import (
    ADMIN_ROLES,
    PermissionBundle,
    PermissionStore,
    granted_permlevels,
)
from erp_core.registries import EngineRegistries, get_engine_registries
from erp_core.service_accounts import (
    LIVE_SECRET_SQL,
    MAX_LIMIT_VALUES,
    SCOPE_ACTIONS,
    AccountAccess,
    RecordLimit,
    Scope,
    load_guarantor,
    parse_limits,
    stored_json,
)
from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field

from erp_api.auth_admin import get_admin_client
from erp_api.i18n import caller_language
from erp_api.navigation import _nav_label, module_label
from erp_api.ratelimit import require_rate_limit
from erp_api.resource.read import list_documents

router = APIRouter(
    prefix="/api/v1/access/service-accounts",
    tags=["service accounts"],
    dependencies=[Depends(require_rate_limit)],
)

type Registries = Annotated[EngineRegistries, Depends(get_engine_registries)]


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
    """The only records of one type the account works with, such as one customer.

    It narrows this type and the types with a link to it (`links` in the list of
    record types). Every other type in the scopes stays open.
    """

    model_config = ConfigDict(extra="forbid")

    entity: str
    values: list[UUID] = Field(min_length=1, max_length=MAX_LIMIT_VALUES)


class ServiceAccountCreate(BaseModel):
    """A new account. Without scopes it can sign in and do nothing."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(max_length=account_admin.MAX_NAME_LENGTH)
    description: str | None = Field(default=None, max_length=account_admin.MAX_DESCRIPTION_LENGTH)
    scopes: list[ScopeModel] = []
    limits: list[LimitModel] = []


class ServiceAccountPatch(BaseModel):
    """What is left out stays. `version` is the one you read."""

    model_config = ConfigDict(extra="forbid")

    version: int
    name: str | None = Field(default=None, max_length=account_admin.MAX_NAME_LENGTH)
    description: str | None = Field(default=None, max_length=account_admin.MAX_DESCRIPTION_LENGTH)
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
    created_by_left: bool = Field(description="Whoever issued it is deactivated or deleted.")
    not_in_effect: dict[str, list[str]] = Field(
        description=(
            "Per record type, what the scopes name but a program with this secret can't do,"
            " because whoever issued it may not do it (any more). Another secret helps."
        )
    )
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
    granted_by_left: bool = Field(
        description="Whoever answers for the scopes is deactivated or deleted."
    )
    not_in_effect: dict[str, list[str]] = Field(
        description=(
            "Per record type, what the scopes name but the account can't do now, because"
            " whoever answers for them may not do it (any more). Saving `scopes` makes you"
            " the one who answers for them."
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
    module_label: str = Field(default="", description="The module's name in the caller's language.")
    label: str
    actions: list[str]
    field_levels: list[int]
    links: list[str] = Field(
        description="Record types it links to: a limit on one of them narrows this type too."
    )


class ScopeOptionsOut(BaseModel):
    """What the caller may put into scopes."""

    items: list[RecordTypeOut]


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------
def _administer(ctx: CurrentContext) -> tuple[UUID, UUID]:
    """The tenant and the person, for administrators only."""
    if not set(ctx.roles) & ADMIN_ROLES:
        raise errors.PermissionDenied("service accounts", "administer")
    return UUID(ctx.tenant_id), UUID(ctx.user_id)


async def _present(tx: TransactionContext, tenant_id: UUID, rows: Sequence[Any]) -> list[Any]:
    """Accounts with their live secrets and the people behind them.

    The number of queries depends on the people and record types involved, not
    on the number of accounts.
    """
    secrets = await tx.connection.fetch(
        "SELECT s.id, s.account_id, s.hint, s.created_at, s.created_by, s.expires_at,"  # noqa: S608 a constant condition
        " s.last_used_at FROM core.service_account_secret s"
        f" WHERE s.tenant_id = $1 AND s.account_id = ANY($2::uuid[]) AND {LIVE_SECRET_SQL}"
        " ORDER BY s.created_at DESC, s.id",
        tenant_id,
        [row["id"] for row in rows],
    )
    people = await _people(
        tx,
        tenant_id,
        {row["granted_by"] for row in rows} | {secret["created_by"] for secret in secrets},
    )
    rights = account_admin.HeldRights(tx.connection, tenant_id)
    accounts = []
    for row in rows:
        granted_by = people[row["granted_by"]]
        shown = []
        for secret in secrets:
            if secret["account_id"] != row["id"]:
                continue
            issued_by = people[secret["created_by"]]
            shown.append(
                SecretOut(
                    **dict(secret),
                    created_by_name=issued_by.name,
                    created_by_left=issued_by.left,
                    not_in_effect=await rights.missing(row, secret["created_by"]),
                )
            )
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
                granted_by_name=granted_by.name,
                granted_by_left=granted_by.left,
                not_in_effect=await rights.missing(row, row["granted_by"]),
                secrets=shown,
                created_at=row["created_at"],
                version=row["version"],
            )
        )
    return accounts


@dataclass(frozen=True, slots=True)
class _Person:
    """Somebody behind an account, as the page names them."""

    name: str | None
    left: bool


async def _people(
    tx: TransactionContext, tenant_id: UUID, wanted: set[UUID | None]
) -> dict[UUID | None, _Person]:
    """The people among ``wanted``: their name, or address without one, and whether they left."""
    rows = await tx.connection.fetch(
        "SELECT u.id, u.display_name, m.is_active"
        ' FROM core."user" u JOIN core.tenant_member m ON m.user_id = u.id AND m.tenant_id = $1'
        " WHERE u.id = ANY($2::uuid[])",
        tenant_id,
        [person for person in wanted if person is not None],
    )
    nameless = [row["id"] for row in rows if not row["display_name"]]
    known = await get_identity_directory().users(nameless) if nameless else {}
    # A deleted user leaves no id behind, and somebody without a membership row
    # counts as active, as in every other check.
    found: dict[UUID | None, _Person] = {
        person: _Person(name=None, left=person is None) for person in {None, *wanted}
    }
    return found | {
        row["id"]: _Person(
            name=row["display_name"] or (known[row["id"]].email if row["id"] in known else None),
            left=not row["is_active"],
        )
        for row in rows
    }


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
    entities = await account_admin.open_record_types(tx.connection, tenant_id)
    compiled = await get_compiled_entities(tx, tenant_id=tenant_id, entity_keys=entities)
    levels = {
        key: frozenset(item.permlevel for item in entity.fields) - {0}
        for key, entity in compiled.items()
    }
    everything = AccountAccess(
        account_id=person,
        user_id=uuid4(),
        name="",
        scopes=(
            *(Scope(key, frozenset(SCOPE_ACTIONS), levels[key]) for key in entities),
            Scope(BUILDER, frozenset(SCOPE_ACTIONS)),
        ),
        guarantors=(await load_guarantor(tx.connection, tenant_id=tenant_id, user_id=person),),
    )
    store = PermissionStore(account=everything)
    await store.read_ahead(tx.connection, tenant_id=tenant_id, entity_keys=[*entities, BUILDER])
    items = []
    for key, row in entities.items():
        bundle = await store.for_entity(tx.connection, tenant_id=tenant_id, entity_key=key)
        held = _rights_on_records(bundle)
        actions = [
            action
            for action in SCOPE_ACTIONS
            if action in held
            and (row["is_submittable"] or action not in account_admin.LIFECYCLE_ACTIONS)
        ]
        if "read" not in actions:
            continue
        readable = granted_permlevels(bundle, roles=(), entity_key=key, right="read")
        items.append(
            RecordTypeOut(
                entity=key,
                module=row["module"],
                module_label=module_label(language, row["module"]),
                label=_nav_label(language, row["module"], row["label"], entity_key=key),
                actions=actions,
                field_levels=sorted(set(readable) - {0}),
                links=sorted(
                    {
                        item.target
                        for item in compiled[key].fields
                        if item.type == "link" and item.target and not item.ignore_user_permissions
                    }
                ),
            )
        )
    builder = await store.for_entity(tx.connection, tenant_id=tenant_id, entity_key=BUILDER)
    if "read" in (held := _rights_on_records(builder)):
        items.append(_builder_option(language, held))
    return ScopeOptionsOut(items=items)


def _rights_on_records(bundle: PermissionBundle) -> set[str]:
    return {right for grant in bundle.permissions if not grant.permlevel for right in grant.rights}


def _builder_option(language: str, held: Collection[str]) -> RecordTypeOut:
    """The right to make entities (ADR 0016): given like a record type, without records."""
    return RecordTypeOut(
        entity=BUILDER,
        module=NAMESPACE,
        module_label=module_label(language, NAMESPACE),
        label=kernel_translate(
            "service_accounts.make_entities", language=language, default="Making entities"
        ),
        actions=[action for action in SCOPE_ACTIONS if action in held],
        field_levels=[],
        links=[],
    )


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
    raw = [scope.model_dump() for scope in wanted]
    return await account_admin.checked_scopes(tx.connection, tenant_id, raw)


async def _checked_limits(
    engine: EngineHandle, wanted: Sequence[LimitModel], *, stored: Sequence[RecordLimit] = ()
) -> tuple[RecordLimit, ...]:
    """Limits on records that the caller can see, or that are ``stored`` already.

    An administrator can so keep or remove a record they can't see. They can't
    use it to widen the account: it does no more than they may do.
    """
    limits = parse_limits([limit.model_dump(mode="json") for limit in wanted])
    kept = {limit.entity: set(limit.values) for limit in stored}
    known = await account_admin.open_record_types(engine.tx.connection, engine.tenant_id)
    for limit in limits:
        added = [value for value in limit.values if value not in kept.get(limit.entity, ())]
        found: set[str] = set()
        if added and limit.entity in known:
            page = await list_documents(
                engine,
                limit.entity,
                filters=json.dumps({"field": "id", "op": "in", "value": added}),
                fields="id",
                order_by=None,
                limit=MAX_LIMIT_VALUES,
                cursor=None,
            )
            found = {str(item["id"]) for item in page["items"]}
        if set(added) - found:
            message = f"a record of {limit.entity} does not exist, or you can't see it"
            code = "service_account_limit_unknown"
            raise errors.ValidationError(
                f"Invalid limits: {message}",
                field_errors=[{"field": "limits", "message": message, "code": code}],
                code=code,
                params={"entity": limit.entity},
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
    limits = None
    if body.limits is not None:
        account = await account_admin.read_account(tx.connection, tenant_id, account_id)
        stored = parse_limits(stored_json(account["limits"]))
        limits = await _checked_limits(engine, body.limits, stored=stored)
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
        limits=limits,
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
