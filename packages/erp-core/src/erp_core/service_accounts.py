"""What a service account may do: scopes, limits and who answers for them (ADR 0014).

A service account is an identity for a program. It has no roles. Its rights
come from **scopes** (a record type and actions) and are narrowed by **limits**
(certain records of one type, such as one customer). The people who answer for
the account, whoever set its scopes and whoever issued the secret in use, bound
it further: it never does what one of them may not do at that moment.

This module holds the values and reads them for one request
(:func:`load_account_access`). :mod:`erp_core.permissions` turns them into the
grants that every read and write asks for.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.kernel.tenant_status import TENANT_SUSPENDED

__all__ = [
    "ALWAYS_INCLUDED",
    "LIVE_SECRET_SQL",
    "SCOPE_ACTIONS",
    "AccountAccess",
    "Guarantor",
    "RecordLimit",
    "Scope",
    "load_account_access",
    "load_guarantor",
    "parse_limits",
    "parse_scopes",
]

#: What a scope can allow, in the order it is shown. The other rights people
#: have (``share``, ``import``, ``print``, ``email`` and
#: ``set_user_permissions``) can't be given to an account.
SCOPE_ACTIONS: Final[tuple[str, ...]] = (
    "read",
    "create",
    "write",
    "delete",
    "submit",
    "cancel",
    "amend",
    "report",
    "export",
)

#: Every scope can read: the API answers each write with the document.
ALWAYS_INCLUDED: Final = "read"

#: Whether a ``core.service_account_secret`` row ``s`` works right now.
LIVE_SECRET_SQL: Final = "s.revoked_at IS NULL AND (s.expires_at IS NULL OR s.expires_at > now())"  # noqa: S105 a condition

#: Limits on what is stored per account, so that each request stays cheap.
MAX_SCOPES: Final = 200
MAX_LIMIT_VALUES: Final = 200
MAX_FIELD_LEVEL: Final = 9


@dataclass(frozen=True, slots=True)
class Scope:
    """The actions an account may take on one record type."""

    entity: str
    actions: frozenset[str]
    #: Field levels above 0 it may use as well; level 0 is always included.
    field_levels: frozenset[int] = frozenset()

    def as_json(self) -> dict[str, Any]:
        """The stored form (and the API's)."""
        return {
            "entity": self.entity,
            "actions": [action for action in SCOPE_ACTIONS if action in self.actions],
            "field_levels": sorted(self.field_levels),
        }

    def as_text(self) -> list[str]:
        """One ``<record type>:<action>`` per action."""
        return [f"{self.entity}:{action}" for action in SCOPE_ACTIONS if action in self.actions]


@dataclass(frozen=True, slots=True)
class RecordLimit:
    """The only records of one type the account works with."""

    entity: str
    values: tuple[str, ...]

    def as_json(self) -> dict[str, Any]:
        """The stored form (and the API's)."""
        return {"entity": self.entity, "values": list(self.values)}


@dataclass(frozen=True, slots=True)
class Guarantor:
    """A person who answers for an account, with the roles they hold right now."""

    user_id: UUID
    roles: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class AccountAccess:
    """One account as the permission checks see it.

    ``guarantors`` bound it: the account may do what each of them may do.
    Without one it may do nothing.
    """

    account_id: UUID
    user_id: UUID
    name: str
    scopes: tuple[Scope, ...] = ()
    limits: tuple[RecordLimit, ...] = ()
    guarantors: tuple[Guarantor, ...] = ()

    def scope_for(self, entity_key: str) -> Scope | None:
        """The scope on ``entity_key``, if there is one."""
        return next((scope for scope in self.scopes if scope.entity == entity_key), None)


def _invalid(field: str, message: str) -> errors.ValidationError:
    return errors.ValidationError(
        f"Invalid {field}: {message}", field_errors=[{"field": field, "message": message}]
    )


def _entries(raw: Any, field: str) -> list[Mapping[str, Any]]:
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        raise _invalid(field, "must be a list")
    if len(raw) > MAX_SCOPES:
        raise _invalid(field, f"at most {MAX_SCOPES} entries")
    seen: set[str] = set()
    for item in raw:
        entity = item.get("entity") if isinstance(item, Mapping) else None
        if not isinstance(entity, str) or not entity:
            raise _invalid(field, "every entry needs an 'entity'")
        if entity in seen:
            raise _invalid(field, f"{entity} is named twice")
        seen.add(entity)
    return list(raw)


def parse_scopes(raw: Any) -> tuple[Scope, ...]:
    """Scopes from their JSON form; ``read`` is added to every one of them.

    Raises :class:`~erp_core.errors.ValidationError` for an unknown action or
    level. Whether the record type exists is the caller's question.
    """
    scopes: list[Scope] = []
    for item in _entries(raw, "scopes"):
        actions = item.get("actions", [])
        if not isinstance(actions, Sequence) or isinstance(actions, str) or not actions:
            raise _invalid("scopes", f"{item['entity']} needs at least one action")
        unknown = sorted({str(action) for action in actions} - set(SCOPE_ACTIONS))
        if unknown:
            raise _invalid(
                "scopes",
                f"unknown action {', '.join(unknown)} on {item['entity']};"
                f" expected {', '.join(SCOPE_ACTIONS)}",
            )
        if "amend" in actions and "create" not in actions:
            raise _invalid("scopes", f"amend on {item['entity']} needs create: it makes a new one")
        levels = item.get("field_levels", [])
        if not isinstance(levels, Sequence) or not all(
            type(level) is int and 0 <= level <= MAX_FIELD_LEVEL for level in levels
        ):
            raise _invalid("scopes", f"field_levels must be numbers from 0 to {MAX_FIELD_LEVEL}")
        scopes.append(
            Scope(
                entity=item["entity"],
                actions=frozenset({ALWAYS_INCLUDED, *actions}),
                field_levels=frozenset(levels) - {0},
            )
        )
    return tuple(sorted(scopes, key=lambda scope: scope.entity))


def parse_limits(raw: Any) -> tuple[RecordLimit, ...]:
    """Limits from their JSON form; a limit without any record is refused."""
    limits: list[RecordLimit] = []
    for item in _entries(raw, "limits"):
        values = item.get("values")
        if not isinstance(values, Sequence) or isinstance(values, str) or not values:
            raise _invalid("limits", f"the limit on {item['entity']} names no record")
        if len(values) > MAX_LIMIT_VALUES:
            raise _invalid("limits", f"at most {MAX_LIMIT_VALUES} records per limit")
        try:
            ids = sorted({str(UUID(str(value))) for value in values})
        except ValueError:
            raise _invalid("limits", f"the limit on {item['entity']} needs record ids") from None
        limits.append(RecordLimit(entity=item["entity"], values=tuple(ids)))
    return tuple(sorted(limits, key=lambda limit: limit.entity))


def stored_json(value: Any) -> Any:
    """A JSON column as asyncpg returns it (text, unless a codec is set)."""
    return json.loads(value) if isinstance(value, str) else value


async def load_guarantor(connection: Any, *, tenant_id: UUID, user_id: UUID) -> Guarantor:
    """A person with their current roles; none once they are deactivated or gone."""
    from erp_core.db import current_roles_for, is_member_active

    active = await is_member_active(connection, tenant_id=tenant_id, user_id=user_id)
    roles = (
        await current_roles_for(connection, tenant_id=tenant_id, user_id=user_id) if active else ()
    )
    return Guarantor(user_id=user_id, roles=roles)


async def load_account_access(
    connection: Any, *, tenant_id: UUID, user_id: UUID, secret_id: UUID
) -> AccountAccess | None:
    """The account behind a token, or ``None`` when it may not be used any more.

    Read on every request, so disabling or deleting the account, revoking or
    ending the secret and changing scopes take effect with the next one. In a
    suspended tenant it raises :class:`~erp_core.errors.TenantSuspendedError`.
    """
    row = await connection.fetchrow(
        "SELECT a.id, a.name, a.scopes, a.limits, a.granted_by,"  # noqa: S608 a constant condition
        " s.created_by AS issued_by, t.status AS tenant_status"
        " FROM core.service_account a"
        " JOIN core.tenant t ON t.id = a.tenant_id"
        " JOIN core.service_account_secret s"
        " ON s.tenant_id = a.tenant_id AND s.account_id = a.id"
        " WHERE a.tenant_id = $1 AND a.auth_user_id = $2 AND s.id = $3"
        f" AND a.enabled AND a.deleted_at IS NULL AND {LIVE_SECRET_SQL}",
        tenant_id,
        user_id,
        secret_id,
    )
    if row is None:
        return None
    if row["tenant_status"] == TENANT_SUSPENDED:
        raise errors.TenantSuspendedError
    return AccountAccess(
        account_id=row["id"],
        user_id=user_id,
        name=row["name"],
        scopes=parse_scopes(stored_json(row["scopes"])),
        limits=parse_limits(stored_json(row["limits"])),
        guarantors=await _guarantors(
            connection, tenant_id=tenant_id, people=(row["granted_by"], row["issued_by"])
        ),
    )


async def _guarantors(
    connection: Any, *, tenant_id: UUID, people: Iterable[UUID | None]
) -> tuple[Guarantor, ...]:
    """The people behind an account. One who is unknown now leaves it with nobody."""
    known = list(dict.fromkeys(people))
    if None in known:
        return ()
    return tuple(
        [
            await load_guarantor(connection, tenant_id=tenant_id, user_id=person)
            for person in known
            if person is not None
        ]
    )
