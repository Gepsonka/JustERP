"""Making entities in the app: work on a draft, have it checked, apply it (ADR 0016).

A draft belongs to the company. It has a version like a record, so two people who
work on it cannot overwrite each other. Nobody uses an entity before a draft of it
is applied, and what is applied stays in ``meta.custom_entity_version``, so it can
become a draft again.

These functions do not ask who calls them; whoever offers them checks
:data:`~erp_core.custom_entities.names.BUILDER` first.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final
from uuid import UUID

import asyncpg

from erp_core import errors
from erp_core.custom_entities.applied import CustomEntity, applied_entities
from erp_core.custom_entities.copies import choose_copies, wanted_copies
from erp_core.custom_entities.limits import DefinitionLimits
from erp_core.custom_entities.names import ENTITY_NAME, key_of
from erp_core.custom_entities.rules import (
    Change,
    Surroundings,
    Target,
    changes,
    completed,
    find_problems,
    remarks,
)
from erp_core.custom_entities.upkeep import queue_fill
from erp_core.data import NOW, Increment, delete, insert, update
from erp_core.definitions.model import Problem
from erp_core.definitions.plain import implausible
from erp_core.kernel import KERNEL_NAME
from erp_core.kernel.meta_changed import publish_meta_changed
from erp_core.naming import is_fixed_series
from erp_core.tables import CUSTOM_ENTITY, CUSTOM_ENTITY_COPY, CUSTOM_ENTITY_VERSION

__all__ = [
    "AppliedVersion",
    "Checked",
    "Draft",
    "DraftSummary",
    "VersionContents",
    "apply_draft",
    "check_draft",
    "create_draft",
    "discard_draft",
    "list_drafts",
    "read_draft",
    "read_version",
    "restore_version",
    "save_draft",
    "versions",
]


@dataclass(frozen=True, slots=True)
class Draft:
    """An entity as administrators work on it."""

    id: UUID
    key: str
    #: What a save or an apply has to name, so that nobody overwrites another's work.
    version: int
    #: Whether it is different from what is in use.
    is_open: bool
    applied_version: int | None
    definition: Mapping[str, Any]
    permissions: Sequence[Mapping[str, Any]]
    modified_at: datetime
    modified_by: UUID | None


@dataclass(frozen=True, slots=True)
class DraftSummary:
    """An entity in the list of all: everything but its contents, which can be large."""

    key: str
    label: str
    is_child: bool
    version: int
    is_open: bool
    applied_version: int | None
    modified_at: datetime
    modified_by: UUID | None


@dataclass(frozen=True, slots=True)
class Checked:
    """What applying a draft would do, or what is in its way."""

    problems: list[Problem]
    remarks: list[Problem]
    changes: list[Change]
    #: How many records the entity has.
    records: int


@dataclass(frozen=True, slots=True)
class AppliedVersion:
    """A definition that was in use, or is; its contents are read on their own."""

    version: int
    applied_at: datetime
    applied_by: UUID | None


@dataclass(frozen=True, slots=True)
class VersionContents:
    """What a version says."""

    version: AppliedVersion
    definition: Mapping[str, Any]
    permissions: Sequence[Mapping[str, Any]]


# ---------------------------------------------------------------------------
# Drafts
# ---------------------------------------------------------------------------
_DRAFTS_SQL: Final = """
SELECT e.id, e.key, e.draft_version, e.draft IS NOT NULL AS is_open, e.applied_version,
       coalesce(e.draft, v.definition) AS definition,
       CASE WHEN e.draft IS NULL THEN v.permissions ELSE e.draft_permissions END AS permissions,
       e.draft_modified_at, e.draft_modified_by
  FROM meta.custom_entity e
  LEFT JOIN meta.custom_entity_version v
    ON v.tenant_id = e.tenant_id AND v.entity_id = e.id AND v.version = e.applied_version
 WHERE e.tenant_id = $1
"""


_LIST_SQL: Final = """
SELECT e.key, e.draft_version, e.draft IS NOT NULL AS is_open, e.applied_version,
       coalesce(e.draft, v.definition) -> 'label' AS label,
       coalesce(e.draft, v.definition) -> 'is_child' AS is_child,
       e.draft_modified_at, e.draft_modified_by
  FROM meta.custom_entity e
  LEFT JOIN meta.custom_entity_version v
    ON v.tenant_id = e.tenant_id AND v.entity_id = e.id AND v.version = e.applied_version
 WHERE e.tenant_id = $1
 ORDER BY e.key
"""


async def list_drafts(connection: Any, *, tenant_id: UUID) -> list[DraftSummary]:
    """Every entity of the company, whether it is in use or not."""
    return [
        DraftSummary(
            key=str(row["key"]),
            label=_label(_json(row["label"]), str(row["key"])),
            is_child=_json(row["is_child"]) is True,
            version=int(row["draft_version"]),
            is_open=bool(row["is_open"]),
            applied_version=row["applied_version"],
            modified_at=row["draft_modified_at"],
            modified_by=row["draft_modified_by"],
        )
        for row in await connection.fetch(_LIST_SQL, tenant_id)
    ]


def _label(given: Any, key: str) -> str:
    """The label of a draft, which may not have a usable one yet."""
    return given if isinstance(given, str) and given.strip() else key.partition(".")[2]


async def read_draft(connection: Any, *, tenant_id: UUID, key: str) -> Draft:
    """One entity: its open draft, or what is in use when there is none."""
    row = await connection.fetchrow(f"{_DRAFTS_SQL} AND e.key = $2", tenant_id, key)
    if row is None:
        raise _unknown(key)
    return _draft(row)


async def create_draft(
    connection: Any,
    *,
    tenant_id: UUID,
    user_id: UUID | None,
    definition: Mapping[str, Any],
    permissions: Sequence[Any] = (),
) -> Draft:
    """Start an entity. Only its name has to be right yet."""
    values = {
        "key": _key(definition),
        **_content(definition, permissions),
        "draft_modified_by": user_id,
        "created_by": user_id,
    }
    await _ensure_room(connection, tenant_id)
    with _free_key(values["key"]):
        await insert(connection, CUSTOM_ENTITY, values, tenant_id=tenant_id)
    return await read_draft(connection, tenant_id=tenant_id, key=values["key"])


async def _ensure_room(connection: Any, tenant_id: UUID) -> None:
    most = DefinitionLimits.from_env().entities
    # One at a time per company, or several would find the last place free.
    await connection.fetchval(
        "SELECT 1 FROM core.tenant WHERE id = $1 FOR NO KEY UPDATE", tenant_id
    )
    count = await connection.fetchval(
        "SELECT count(*) FROM meta.custom_entity WHERE tenant_id = $1", tenant_id
    )
    if count >= most:
        message = f"A company can make at most {most} entities"
        raise errors.ValidationError(
            message,
            field_errors=[{"field": "definition", "message": message}],
            code="custom_entity_too_many",
            params={"most": most},
        )


async def save_draft(
    connection: Any,
    *,
    tenant_id: UUID,
    user_id: UUID | None,
    key: str,
    version: int,
    definition: Mapping[str, Any],
    permissions: Sequence[Any],
) -> Draft:
    """Replace the draft that is at ``version``; an entity never applied may get another name."""
    row = await _locked(connection, tenant_id=tenant_id, key=key, version=version)
    new_key = _key(definition)
    if new_key != key and row["applied_version"] is not None:
        message = "cannot be changed: the entity is in use under this name"
        raise _invalid("definition.entity", message)
    with _free_key(new_key):
        await update(
            connection,
            CUSTOM_ENTITY,
            row["id"],
            {"key": new_key, **_content(definition, permissions), **_touched(user_id)},
            tenant_id=tenant_id,
        )
    return await read_draft(connection, tenant_id=tenant_id, key=new_key)


async def restore_version(
    connection: Any,
    *,
    tenant_id: UUID,
    user_id: UUID | None,
    key: str,
    version: int,
    applied_version: int,
) -> Draft:
    """Make a version that was in use the draft; applying it is a step of its own."""
    row = await _locked(connection, tenant_id=tenant_id, key=key, version=version)
    old = await connection.fetchrow(
        "SELECT definition, permissions FROM meta.custom_entity_version"
        " WHERE tenant_id = $1 AND entity_id = $2 AND version = $3",
        tenant_id,
        row["id"],
        applied_version,
    )
    if old is None:
        raise errors.NotFound(f"{key} has no version {applied_version}")
    content = {
        "draft": json.dumps(_shown(_json(old["definition"]))),
        "draft_permissions": json.dumps(_json(old["permissions"])),
    }
    await update(
        connection,
        CUSTOM_ENTITY,
        row["id"],
        {**content, **_touched(user_id)},
        tenant_id=tenant_id,
    )
    return await read_draft(connection, tenant_id=tenant_id, key=key)


async def discard_draft(
    connection: Any, *, tenant_id: UUID, user_id: UUID | None, key: str, version: int
) -> None:
    """Drop the draft: what is in use stays, and an entity never applied is gone."""
    row = await _locked(connection, tenant_id=tenant_id, key=key, version=version)
    if row["applied_version"] is None:
        await delete(connection, CUSTOM_ENTITY, row["id"], tenant_id=tenant_id)
        return
    await update(
        connection,
        CUSTOM_ENTITY,
        row["id"],
        {"draft": None, "draft_permissions": "[]", **_touched(user_id)},
        tenant_id=tenant_id,
    )


async def versions(connection: Any, *, tenant_id: UUID, key: str) -> list[AppliedVersion]:
    """Every definition that was applied, the newest first."""
    rows = await connection.fetch(
        "SELECT v.version, v.applied_at, v.applied_by FROM meta.custom_entity e"
        " LEFT JOIN meta.custom_entity_version v ON v.tenant_id = e.tenant_id"
        " AND v.entity_id = e.id WHERE e.tenant_id = $1 AND e.key = $2 ORDER BY v.version DESC",
        tenant_id,
        key,
    )
    if not rows:
        raise _unknown(key)
    return [_version(row) for row in rows if row["version"] is not None]


async def read_version(
    connection: Any, *, tenant_id: UUID, key: str, version: int
) -> VersionContents:
    """One definition that was applied."""
    row = await connection.fetchrow(
        "SELECT v.version, v.applied_at, v.applied_by, v.definition, v.permissions"
        " FROM meta.custom_entity e JOIN meta.custom_entity_version v"
        " ON v.tenant_id = e.tenant_id AND v.entity_id = e.id AND v.version = $3"
        " WHERE e.tenant_id = $1 AND e.key = $2",
        tenant_id,
        key,
        version,
    )
    if row is None:
        raise errors.NotFound(f"{key} has no version {version}")
    return VersionContents(
        _version(row), _shown(_json(row["definition"])), _json(row["permissions"])
    )


def _version(row: Any) -> AppliedVersion:
    return AppliedVersion(int(row["version"]), row["applied_at"], row["applied_by"])


# ---------------------------------------------------------------------------
# Check and apply
# ---------------------------------------------------------------------------
async def check_draft(connection: Any, *, tenant_id: UUID, key: str, by_admin: bool) -> Checked:
    """Every problem of a draft, and what applying it would change."""
    draft = await read_draft(connection, tenant_id=tenant_id, key=key)
    around = await _surroundings(connection, tenant_id, draft, by_admin=by_admin)
    return _check(draft, around)


def _check(draft: Draft, around: Surroundings) -> Checked:
    problems = find_problems(draft.definition, draft.permissions, around)
    if problems:
        return Checked(problems, [], [], around.records)
    data = completed(draft.definition)
    return Checked(
        [], remarks(data, around), changes(data, draft.permissions, around), around.records
    )


async def apply_draft(
    connection: Any,
    *,
    tenant_id: UUID,
    user_id: UUID | None,
    key: str,
    version: int,
    by_admin: bool,
) -> tuple[Draft, Checked]:
    """Put the draft at ``version`` into use, in the caller's transaction.

    Holding the entity's row keeps every write to its records out until the
    commit. One whose values were checked against the definition before finds
    another revision then, and is refused
    (:func:`~erp_core.custom_entities.copies.lock_layout`).
    """
    row = await _locked(connection, tenant_id=tenant_id, key=key, version=version)
    draft = await read_draft(connection, tenant_id=tenant_id, key=key)
    if not draft.is_open:
        raise errors.ConflictError(
            f"{key} has no draft to apply", code="custom_entity_no_draft", params={"entity": key}
        )
    around = await _surroundings(connection, tenant_id, draft, by_admin=by_admin)
    checked = _check(draft, around)
    if checked.problems:
        raise _problems_error(key, checked.problems)
    data = completed(draft.definition)
    number = (row["applied_version"] or 0) + 1
    await insert(
        connection,
        CUSTOM_ENTITY_VERSION,
        {
            "entity_id": draft.id,
            "version": number,
            "definition": json.dumps(data),
            "permissions": json.dumps(list(draft.permissions)),
            "applied_by": user_id,
        },
        tenant_id=tenant_id,
    )
    await _arrange_copies(connection, tenant_id, draft.id, data, around)
    await update(
        connection,
        CUSTOM_ENTITY,
        draft.id,
        {
            "applied_version": number,
            "draft": None,
            "draft_permissions": "[]",
            **_touched(user_id),
        },
        tenant_id=tenant_id,
    )
    await publish_meta_changed(connection, tenant_id=str(tenant_id), entity_key=key)
    return await read_draft(connection, tenant_id=tenant_id, key=key), checked


async def _arrange_copies(
    connection: Any, tenant_id: UUID, entity_id: UUID, data: Mapping[str, Any], around: Surroundings
) -> None:
    """Give fields their copies. Where records have values already, a job fills them."""
    copies = dict(around.copies)
    wanted = wanted_copies(data)
    if not around.records:  # nothing is stored, so every column can be given anew
        for column in copies:
            await delete(connection, CUSTOM_ENTITY_COPY, (entity_id, column), tenant_id=tenant_id)
        copies = {}
    old_fields = {item["name"] for item in (around.applied or {"fields": []})["fields"]}
    must_fill = False
    for column, wish in choose_copies(wanted, copies)[0].items():
        is_complete = not around.records or wish.field not in old_fields
        must_fill |= not is_complete
        await insert(
            connection,
            CUSTOM_ENTITY_COPY,
            {
                "entity_id": entity_id,
                "column_name": column,
                "fieldname": wish.field,
                "value_type": wish.value_type,
                "is_complete": is_complete,
            },
            tenant_id=tenant_id,
        )
    if must_fill:
        await queue_fill(connection, tenant_id=tenant_id, entity_id=entity_id)


async def _surroundings(
    connection: Any, tenant_id: UUID, draft: Draft, *, by_admin: bool
) -> Surroundings:
    key = draft.key
    made = await applied_entities(connection, tenant_id=tenant_id)
    shipped = await connection.fetch(
        "SELECT e.key, e.is_child,"
        " e.module = $2 OR EXISTS (SELECT 1 FROM meta.tenant_module t WHERE t.tenant_id = $1"
        " AND t.module = e.module AND t.state = 'enabled') AS is_enabled,"
        " coalesce((SELECT c.payload ->> 'series' FROM meta.customization c WHERE c.tenant_id = $1"
        " AND c.target = e.key AND c.kind = 'naming_override' ORDER BY c.created_at DESC LIMIT 1),"
        " e.naming_rule ->> 'series') AS series"
        " FROM meta.entity e WHERE e.is_active ORDER BY e.key",
        tenant_id,
        KERNEL_NAME,
    )
    roles = await connection.fetch("SELECT name FROM core.role WHERE tenant_id = $1", tenant_id)
    narrowed = await connection.fetch(
        "SELECT DISTINCT entity_key FROM core.user_permission"
        " WHERE tenant_id = $1 AND (apply_to_all OR $2 = ANY(entities))",
        tenant_id,
        key,
    )
    own = made.get(key)
    others = {name: entity for name, entity in made.items() if name != key}
    return Surroundings(
        targets={
            row["key"]: Target(
                bool(row["is_child"]), made_in_app=False, is_enabled=bool(row["is_enabled"])
            )
            for row in shipped
        }
        | {name: Target(entity.is_child, made_in_app=True) for name, entity in made.items()},
        roles=frozenset(str(row["name"]) for row in roles),
        applied=None if own is None else own.definition,
        applied_permissions=() if own is None else own.permissions,
        former={} if own is None else await _former_fields(connection, draft, own),
        narrowed=frozenset(str(row["entity_key"]) for row in narrowed),
        records=0 if own is None else await _count(connection, own),
        by_admin=by_admin,
        copies={copy.column: copy.field for copy in (() if own is None else own.copies)},
        made={name: entity.definition for name, entity in others.items()},
        series={row["key"]: row["series"] for row in shipped if _counts(row["series"])}
        | {name: entity.series for name, entity in others.items() if entity.series is not None},
        limits=DefinitionLimits.from_env(),
    )


async def _former_fields(
    connection: Any, draft: Draft, own: CustomEntity
) -> dict[str, dict[str, Any]]:
    """The draft's fields that are not in use but were, from the last version with each."""
    fields = draft.definition.get("fields")
    names = {item.get("name") for item in _dicts(fields)} - {
        item["name"] for item in own.definition["fields"]
    }
    rows = await connection.fetch(
        "SELECT DISTINCT ON (item ->> 'name') item FROM meta.custom_entity_version v"
        " CROSS JOIN LATERAL jsonb_array_elements(v.definition -> 'fields') AS item"
        " WHERE v.tenant_id = $1 AND v.entity_id = $2 AND item ->> 'name' = ANY($3::text[])"
        " ORDER BY item ->> 'name', v.version DESC",
        own.tenant_id,
        own.id,
        sorted(name for name in names if isinstance(name, str)),
    )
    return {item["name"]: item for item in (_json(row["item"]) for row in rows)}


def _dicts(values: Any) -> list[dict[str, Any]]:
    """What a draft, which may be unfinished, has in a list of objects."""
    return [item for item in values if isinstance(item, dict)] if isinstance(values, list) else []


def _counts(series: str | None) -> bool:
    """Whether a series has numbers; one of a settings record is only a name."""
    return series is not None and not is_fixed_series(series)


async def _count(connection: Any, entity: CustomEntity) -> int:
    statement = (
        "SELECT count(*) FROM core.record_row WHERE tenant_id = $1 AND entity_id = $2"
        if entity.is_child
        else "SELECT count(*) FROM core.record WHERE tenant_id = $1 AND entity_id = $2"
    )
    return int(await connection.fetchval(statement, entity.tenant_id, entity.id))


# ---------------------------------------------------------------------------
# Rows and errors
# ---------------------------------------------------------------------------
async def _locked(connection: Any, *, tenant_id: UUID, key: str, version: int) -> Any:
    """The entity's row, held until the transaction ends; 409 when it moved on from ``version``."""
    row = await connection.fetchrow(
        "SELECT id, draft_version, applied_version FROM meta.custom_entity"
        " WHERE tenant_id = $1 AND key = $2 FOR UPDATE",
        tenant_id,
        key,
    )
    if row is None:
        raise _unknown(key)
    if row["draft_version"] != version:
        conflict = errors.ConflictError(
            f"{key} was changed by somebody else (current version: {row['draft_version']})"
        )
        conflict.details["current_version"] = int(row["draft_version"])
        raise conflict
    return row


def _content(definition: Mapping[str, Any], permissions: Sequence[Any]) -> dict[str, Any]:
    """The columns of a draft, which may be unfinished but not beyond storing."""
    for path, message in implausible({"definition": definition, "permissions": list(permissions)}):
        raise _invalid(".".join(map(str, path)) or "definition", message)
    draft, roles = json.dumps(definition), json.dumps(list(permissions))
    most, size = DefinitionLimits.from_env().characters, len(draft) + len(roles)
    if size > most:
        raise _invalid("definition", f"is too large: {size:,} characters of at most {most:,}")
    return {"draft": draft, "draft_permissions": roles}


def _touched(user_id: UUID | None) -> dict[str, Any]:
    return {
        "draft_version": Increment(1),
        "draft_modified_at": NOW,
        "draft_modified_by": user_id,
    }


def _key(definition: Mapping[str, Any]) -> str:
    name = definition.get("entity")
    if not isinstance(name, str) or ENTITY_NAME.fullmatch(name) is None:
        message = "must start with a capital letter and have only letters and digits, at most 63"
        raise _invalid("definition.entity", message)
    return key_of(name)


class _free_key:  # noqa: N801 reads as a statement
    """Turns the violation of the unique key into a 409 that names it."""

    def __init__(self, key: str) -> None:
        self._key = key

    def __enter__(self) -> None:
        return None

    def __exit__(self, _type: object, error: BaseException | None, _trace: object) -> None:
        if isinstance(error, asyncpg.UniqueViolationError):
            message = f"There is an entity {self._key} already"
            raise errors.ConflictError(
                message,
                field_errors=[
                    {"field": "definition.entity", "code": "duplicate", "message": message}
                ],
            ) from error


def _draft(row: Any) -> Draft:
    definition = _json(row["definition"])
    return Draft(
        id=row["id"],
        key=str(row["key"]),
        version=int(row["draft_version"]),
        is_open=bool(row["is_open"]),
        applied_version=row["applied_version"],
        definition=definition if row["is_open"] else _shown(definition),
        permissions=_json(row["permissions"]),
        modified_at=row["draft_modified_at"],
        modified_by=row["draft_modified_by"],
    )


def _shown(definition: Mapping[str, Any]) -> dict[str, Any]:
    """A definition without what the engine filled in (:func:`~.rules.completed`)."""
    return {key: value for key, value in definition.items() if key not in ("module", "table")}


def _json(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else value


def _unknown(key: str) -> errors.NotFound:
    return errors.NotFound(f"There is no entity {key!r}")


def _invalid(path: str, message: str) -> errors.ValidationError:
    return errors.ValidationError(
        f"Invalid {path}: {message}", field_errors=[{"field": path, "message": message}]
    )


def _problems_error(key: str, problems: Sequence[Problem]) -> errors.ValidationError:
    return errors.ValidationError(
        f"{key} cannot be applied: {len(problems)} problem{'s' if len(problems) > 1 else ''}",
        field_errors=[
            {"field": ".".join(map(str, problem.path)), "message": problem.message}
            for problem in problems
        ],
        code="custom_entity_has_problems",
        params={"entity": key, "problems": len(problems)},
    )
