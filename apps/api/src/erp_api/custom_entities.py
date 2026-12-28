"""Entities made in the app: drafts, the check, applying, and who may do it (ADR 0016).

Everything is under ``/api/v1/entity-definitions`` and belongs to the caller's
company. The entities themselves work through the generic routes
(``/api/v1/resource/custom.Vehicle``) from the moment they are applied.

Reading needs the right ``read`` on ``custom.entities``, everything else
``write``. Administrators have both and give them to others here; a service
account gets them as a scope.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime
from typing import Annotated, Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.custom_entities import drafts
from erp_core.custom_entities.names import BUILDER
from erp_core.data import In, delete_where, insert_many
from erp_core.definitions.entity import EntityDefinition
from erp_core.definitions.model import Problem
from erp_core.deps import CurrentContext, TransactionContext, allow_service_accounts
from erp_core.permissions import (
    ADMIN_ROLES,
    RIGHTS,
    PermissionStore,
    can,
    forbidden,
)
from erp_core.tables import CUSTOMIZATION
from fastapi import Depends, Path, Query, status
from fastapi.routing import APIRouter
from pydantic import BaseModel, ConfigDict, Field

from erp_api.companies import created_by, require_admin
from erp_api.ratelimit import require_rate_limit

router = APIRouter(
    prefix="/api/v1/entity-definitions",
    tags=["entity definitions"],
    dependencies=[Depends(require_rate_limit)],
)


# ---------------------------------------------------------------------------
# Bodies
# ---------------------------------------------------------------------------
type _Definition = Annotated[
    dict[str, Any],
    Field(
        description="The entity in the form of `/api/v1/entity-definitions/schema`, without"
        " `module` and `table`. A draft may be unfinished: only `entity`, its name, is needed."
    ),
]
type _Permissions = Annotated[
    list[dict[str, Any]],
    Field(
        max_length=500,
        description="What roles may do: `role`, `rights`, and if needed `permlevel` and"
        " `if_owner`. Administrators can do everything without being named.",
    ),
]


class EntityDefinitionCreate(BaseModel):
    """A new entity."""

    model_config = ConfigDict(extra="forbid")

    definition: _Definition
    permissions: _Permissions = Field(default_factory=list)


class EntityDefinitionSave(EntityDefinitionCreate):
    """The whole draft, replacing the one at `version`."""

    version: int
    permissions: _Permissions


class DraftVersion(BaseModel):
    """The draft that the caller saw."""

    model_config = ConfigDict(extra="forbid")

    version: int


class DraftRestore(DraftVersion):
    """Which version that was in use becomes the draft."""

    applied_version: int


class EntityDefinitionOut(BaseModel):
    """An entity as administrators work on it."""

    key: str
    version: int = Field(description="What the next save or apply has to name.")
    is_draft: bool = Field(description="Whether there are changes that are not applied.")
    applied_version: int | None = Field(description="The version in use, if there is one.")
    definition: dict[str, Any]
    permissions: list[Any]
    modified_at: datetime
    modified_by: UUID | None


class EntityDefinitionSummaryOut(BaseModel):
    """An entity in the list; its definition is read on its own."""

    key: str
    label: str
    is_child: bool = Field(description="Whether it has rows of documents.")
    version: int = Field(description="What the next save or apply has to name.")
    is_draft: bool = Field(description="Whether there are changes that are not applied.")
    applied_version: int | None = Field(description="The version in use, if there is one.")
    modified_at: datetime
    modified_by: UUID | None


class EntityDefinitionListOut(BaseModel):
    """Every entity the company made."""

    items: list[EntityDefinitionSummaryOut]


class ProblemOut(BaseModel):
    """What is wrong, or worth knowing, and where."""

    path: list[str | int] = Field(
        description="Where in the body: `definition`, `fields`, 3, `label`, for example."
    )
    message: str


class ChangeOut(BaseModel):
    """One thing that applying does."""

    kind: str = Field(
        description="`entity_added`, `entity_changed`, `field_added`, `field_changed`,"
        " `field_removed` or `permissions_changed`."
    )
    field: str | None
    options: list[str] = Field(description="Which options are different.")


class CheckOut(BaseModel):
    """What applying the draft would do, or what is in its way."""

    can_apply: bool
    problems: list[ProblemOut]
    remarks: list[ProblemOut]
    changes: list[ChangeOut]
    records: int = Field(description="How many records the entity has, trash included.")


class AppliedOut(EntityDefinitionOut):
    """The entity after its draft was applied."""

    changes: list[ChangeOut]
    remarks: list[ProblemOut]


class AppliedVersionOut(BaseModel):
    """A version that was in use, or is."""

    version: int
    applied_at: datetime
    applied_by: UUID | None


class AppliedVersionContentsOut(AppliedVersionOut):
    """A version with what it says."""

    definition: dict[str, Any]
    permissions: list[Any]


class AppliedVersionsOut(BaseModel):
    """The history of an entity's definition, the newest first."""

    items: list[AppliedVersionOut]


class BuilderRoles(BaseModel):
    """The roles that may make entities, besides administrators."""

    model_config = ConfigDict(extra="forbid")

    roles: list[str] = Field(max_length=200)


# ---------------------------------------------------------------------------
# Who may
# ---------------------------------------------------------------------------
async def _require(ctx: CurrentContext, tx: TransactionContext, right: str) -> tuple[UUID, bool]:
    """The company, and whether the caller is a person who administers it; 403 without ``right``."""
    tenant_id = UUID(ctx.tenant_id)
    store = PermissionStore.for_context(ctx)
    bundle = await store.for_entity(tx.connection, tenant_id=tenant_id, entity_key=BUILDER)
    if not can(bundle, roles=ctx.roles, user_id=ctx.user_id, entity_key=BUILDER, right=right):
        raise forbidden(BUILDER, right)
    return tenant_id, ctx.principal_type == "user" and bool(set(ctx.roles) & ADMIN_ROLES)


_NEEDS: Final[dict[int | str, dict[str, Any]]] = {
    403: {"description": "The caller may not make entities."}
}
_ONE: Final[dict[int | str, dict[str, Any]]] = {
    **_NEEDS,
    404: {"description": "The company has no such entity."},
}
_WRITES: Final[dict[int | str, dict[str, Any]]] = {
    **_ONE,
    400: {"description": "Something in the body cannot be used."},
    409: {"description": "Somebody else changed the draft, or the name is taken."},
}
type _Key = Annotated[str, Path(description="`custom.` and the name.", max_length=80)]


@router.get("/access", response_model=BuilderRoles, responses=_NEEDS)
async def read_builder_roles(ctx: CurrentContext, tx: TransactionContext) -> BuilderRoles:
    """Which roles may make entities, besides administrators."""
    require_admin(ctx, action="rights to make entities")
    rows = await _builder_rules(tx, UUID(ctx.tenant_id))
    return BuilderRoles(roles=sorted(row["role"] for row in rows))


@router.put("/access", response_model=BuilderRoles, responses=_NEEDS)
async def save_builder_roles(
    body: BuilderRoles, ctx: CurrentContext, tx: TransactionContext
) -> BuilderRoles:
    """Say which roles may make entities, besides administrators.

    Whoever makes an entity decides which roles see it when it is applied for the
    first time. Changing that later needs an administrator.
    """
    require_admin(ctx, action="rights to make entities")
    tenant_id = UUID(ctx.tenant_id)
    wanted = sorted(set(body.roles) - ADMIN_ROLES)
    known = await tx.connection.fetch(
        "SELECT name FROM core.role WHERE tenant_id = $1 AND name = ANY($2::text[])",
        tenant_id,
        wanted,
    )
    if missing := sorted(set(wanted) - {row["name"] for row in known}):
        message = f"there is no role {missing[0]!r}"
        raise errors.ValidationError(message, field_errors=[{"field": "roles", "message": message}])
    before = await _builder_rules(tx, tenant_id)
    gone = [row["id"] for row in before if row["role"] not in wanted]
    if gone:
        await delete_where(tx.connection, CUSTOMIZATION, {"id": In(gone)})
    added = set(wanted) - {row["role"] for row in before}
    await insert_many(
        tx.connection,
        CUSTOMIZATION,
        [
            {
                "target": BUILDER,
                "kind": "permission_rule",
                "payload": json.dumps(_builder_rule(role)),
                "created_by": created_by(ctx),
            }
            for role in sorted(added)
        ],
    )
    return BuilderRoles(roles=wanted)


async def _builder_rules(tx: TransactionContext, tenant_id: UUID) -> list[Any]:
    rows: list[Any] = await tx.connection.fetch(
        "SELECT id, payload ->> 'role' AS role FROM meta.customization"
        " WHERE tenant_id = $1 AND target = $2 AND kind = 'permission_rule'",
        tenant_id,
        BUILDER,
    )
    return rows


def _builder_rule(role: str) -> dict[str, Any]:
    given = {right: right in ("read", "write") for right in RIGHTS}
    return {"entity": BUILDER, "role": role, "permlevel": 0, "if_owner": False, **given}


# ---------------------------------------------------------------------------
# Drafts
# ---------------------------------------------------------------------------
@router.get("/schema", summary="The rules of a definition as JSON Schema", responses=_NEEDS)
@allow_service_accounts
async def read_definition_schema(ctx: CurrentContext, tx: TransactionContext) -> dict[str, Any]:
    """The form that shipped entities have too. The check also says what needs a module."""
    await _require(ctx, tx, "read")
    return EntityDefinition.json_schema()


@router.get("", response_model=EntityDefinitionListOut, responses=_NEEDS)
@allow_service_accounts
async def list_entity_definitions(
    ctx: CurrentContext, tx: TransactionContext
) -> EntityDefinitionListOut:
    """List the entities made in the app, without their contents."""
    tenant_id, _ = await _require(ctx, tx, "read")
    found = await drafts.list_drafts(tx.connection, tenant_id=tenant_id)
    return EntityDefinitionListOut(items=[_summary(draft) for draft in found])


@router.post(
    "",
    response_model=EntityDefinitionOut,
    status_code=status.HTTP_201_CREATED,
    responses=_WRITES,
)
@allow_service_accounts
async def create_entity_definition(
    body: EntityDefinitionCreate, ctx: CurrentContext, tx: TransactionContext
) -> EntityDefinitionOut:
    """Start an entity as a draft. Nobody can use it before it is applied."""
    tenant_id, _ = await _require(ctx, tx, "write")
    draft = await drafts.create_draft(
        tx.connection,
        tenant_id=tenant_id,
        user_id=created_by(ctx),
        definition=body.definition,
        permissions=body.permissions,
    )
    return _out(draft)


@router.get("/{key}", response_model=EntityDefinitionOut, responses=_ONE)
@allow_service_accounts
async def read_entity_definition(
    key: _Key, ctx: CurrentContext, tx: TransactionContext
) -> EntityDefinitionOut:
    """Read one entity: its draft, or what is in use when there is none."""
    tenant_id, _ = await _require(ctx, tx, "read")
    return _out(await drafts.read_draft(tx.connection, tenant_id=tenant_id, key=key))


@router.put("/{key}", response_model=EntityDefinitionOut, responses=_WRITES)
@allow_service_accounts
async def save_entity_definition(
    key: _Key, body: EntityDefinitionSave, ctx: CurrentContext, tx: TransactionContext
) -> EntityDefinitionOut:
    """Save the whole draft. What is in use does not change.

    An entity that was never applied may get another name; its key changes with it.
    """
    tenant_id, _ = await _require(ctx, tx, "write")
    draft = await drafts.save_draft(
        tx.connection,
        tenant_id=tenant_id,
        user_id=created_by(ctx),
        key=key,
        version=body.version,
        definition=body.definition,
        permissions=body.permissions,
    )
    return _out(draft)


@router.delete("/{key}", status_code=status.HTTP_204_NO_CONTENT, responses=_WRITES)
@allow_service_accounts
async def discard_entity_draft(
    key: _Key,
    ctx: CurrentContext,
    tx: TransactionContext,
    version: Annotated[int, Query(description="The version of the draft that the caller saw.")],
) -> None:
    """Discard the draft. What is in use stays; an entity never applied is gone."""
    tenant_id, _ = await _require(ctx, tx, "write")
    await drafts.discard_draft(
        tx.connection, tenant_id=tenant_id, user_id=created_by(ctx), key=key, version=version
    )


@router.post("/{key}/check", response_model=CheckOut, responses=_ONE)
@allow_service_accounts
async def check_entity_definition(
    key: _Key, ctx: CurrentContext, tx: TransactionContext
) -> CheckOut:
    """Say every problem of the draft and what applying it would change. Changes nothing."""
    tenant_id, by_admin = await _require(ctx, tx, "read")
    checked = await drafts.check_draft(
        tx.connection, tenant_id=tenant_id, key=key, by_admin=by_admin
    )
    return CheckOut(
        can_apply=not checked.problems,
        problems=_problems(checked.problems),
        remarks=_problems(checked.remarks),
        changes=_changes(checked),
        records=checked.records,
    )


@router.post("/{key}/apply", response_model=AppliedOut, responses=_WRITES)
@allow_service_accounts
async def apply_entity_definition(
    key: _Key, body: DraftVersion, ctx: CurrentContext, tx: TransactionContext
) -> AppliedOut:
    """Put the draft into use, at once and for this company only.

    It is checked again. With any problem nothing happens, and the answer lists
    them (400).
    """
    tenant_id, by_admin = await _require(ctx, tx, "write")
    draft, checked = await drafts.apply_draft(
        tx.connection,
        tenant_id=tenant_id,
        user_id=created_by(ctx),
        key=key,
        version=body.version,
        by_admin=by_admin,
    )
    return AppliedOut(
        **_out(draft).model_dump(),
        changes=_changes(checked),
        remarks=_problems(checked.remarks),
    )


@router.get("/{key}/versions", response_model=AppliedVersionsOut, responses=_ONE)
@allow_service_accounts
async def list_applied_versions(
    key: _Key, ctx: CurrentContext, tx: TransactionContext
) -> AppliedVersionsOut:
    """List the versions of the definition that were in use, the newest first."""
    tenant_id, _ = await _require(ctx, tx, "read")
    found = await drafts.versions(tx.connection, tenant_id=tenant_id, key=key)
    return AppliedVersionsOut(
        items=[
            AppliedVersionOut(
                version=item.version, applied_at=item.applied_at, applied_by=item.applied_by
            )
            for item in found
        ]
    )


@router.get(
    "/{key}/versions/{applied_version}", response_model=AppliedVersionContentsOut, responses=_ONE
)
@allow_service_accounts
async def read_applied_version(
    key: _Key, applied_version: int, ctx: CurrentContext, tx: TransactionContext
) -> AppliedVersionContentsOut:
    """Read one definition of the entity that was in use."""
    tenant_id, _ = await _require(ctx, tx, "read")
    found = await drafts.read_version(
        tx.connection, tenant_id=tenant_id, key=key, version=applied_version
    )
    return AppliedVersionContentsOut(
        version=found.version.version,
        applied_at=found.version.applied_at,
        applied_by=found.version.applied_by,
        definition=dict(found.definition),
        permissions=list(found.permissions),
    )


@router.post("/{key}/restore", response_model=EntityDefinitionOut, responses=_WRITES)
@allow_service_accounts
async def restore_applied_version(
    key: _Key, body: DraftRestore, ctx: CurrentContext, tx: TransactionContext
) -> EntityDefinitionOut:
    """Make a version that was in use the draft. Check and apply it like any other."""
    tenant_id, _ = await _require(ctx, tx, "write")
    draft = await drafts.restore_version(
        tx.connection,
        tenant_id=tenant_id,
        user_id=created_by(ctx),
        key=key,
        version=body.version,
        applied_version=body.applied_version,
    )
    return _out(draft)


# ---------------------------------------------------------------------------
# Answers
# ---------------------------------------------------------------------------
def _out(draft: drafts.Draft) -> EntityDefinitionOut:
    return EntityDefinitionOut(
        key=draft.key,
        version=draft.version,
        is_draft=draft.is_open,
        applied_version=draft.applied_version,
        definition=dict(draft.definition),
        permissions=list(draft.permissions),
        modified_at=draft.modified_at,
        modified_by=draft.modified_by,
    )


def _summary(draft: drafts.DraftSummary) -> EntityDefinitionSummaryOut:
    return EntityDefinitionSummaryOut(
        key=draft.key,
        label=draft.label,
        is_child=draft.is_child,
        version=draft.version,
        is_draft=draft.is_open,
        applied_version=draft.applied_version,
        modified_at=draft.modified_at,
        modified_by=draft.modified_by,
    )


def _problems(problems: Sequence[Problem]) -> list[ProblemOut]:
    return [ProblemOut(path=list(item.path), message=item.message) for item in problems]


def _changes(checked: drafts.Checked) -> list[ChangeOut]:
    return [
        ChangeOut(kind=item.kind, field=item.field, options=list(item.options))
        for item in checked.changes
    ]
