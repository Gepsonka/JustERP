"""Creating service accounts, their scopes and their secrets (ADR 0014).

The rules of managing an account live here, for the API and the command line:

- nobody gives an account more than they may do themselves
  (:func:`require_held`), also not by changing it, enabling it again or issuing
  a secret for it;
- an account has at most two live secrets, and a new one ends the one before
  after an overlap;
- a secret is returned once and stored as a hash.

Whether the caller may manage accounts at all is checked by the caller, and so
is whether the records of a limit exist. The audit trail takes the person
from the transaction (:func:`~erp_core.kernel.audit.audit_actor`).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.custom_entities.applied import applied_entities
from erp_core.custom_entities.names import BUILDER
from erp_core.data import NOW, Increment, delete_where, insert, update
from erp_core.kernel import KERNEL_NAME
from erp_core.permissions import PEOPLE_ONLY_SQL, PermissionStore
from erp_core.service_accounts import (
    LIVE_SECRET_SQL,
    AccountAccess,
    Guarantor,
    RecordLimit,
    Scope,
    load_guarantor,
    parse_scopes,
    stored_json,
)
from erp_core.tables import IDEMPOTENCY_KEY, SERVICE_ACCOUNT, SERVICE_ACCOUNT_SECRET

__all__ = [
    "DEFAULT_OVERLAP",
    "LIFECYCLE_ACTIONS",
    "MAX_DESCRIPTION_LENGTH",
    "MAX_NAME_LENGTH",
    "MAX_OVERLAP",
    "HeldRights",
    "IssuedSecret",
    "change_account",
    "checked_scopes",
    "create_account",
    "delete_account",
    "hash_secret",
    "issue_secret",
    "open_record_types",
    "read_account",
    "require_held",
    "revoke_secret",
    "secret_claims",
]

#: Marks a JustERP service account secret, so that scanners can find a leaked one.
SECRET_PREFIX: Final = "jerp_sa_"  # noqa: S105 a prefix, not a secret
SECRET_BYTES: Final = 32

#: An account may hold two live secrets: the new one and the one it replaces.
MAX_LIVE_SECRETS: Final = 2
DEFAULT_OVERLAP: Final = timedelta(hours=24)
MAX_OVERLAP: Final = timedelta(days=30)

MAX_NAME_LENGTH: Final = 100
MAX_DESCRIPTION_LENGTH: Final = 500

#: Actions that only a document with a submitted state knows.
LIFECYCLE_ACTIONS: Final = frozenset({"submit", "cancel", "amend"})


def hash_secret(secret: str) -> str:
    """The stored form of a secret.

    Plain SHA-256: a secret is 256 random bits, so there is nothing to guess
    that a slow password hash would protect. The sign-in service computes the
    same (``apps/auth/src/service-account.ts``).
    """
    return hashlib.sha256(secret.encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class IssuedSecret:
    """A new secret: ``secret`` is known here and nowhere afterwards."""

    id: UUID
    secret: str
    expires_at: datetime | None

    def __repr__(self) -> str:
        return f"IssuedSecret(id={self.id!r}, expires_at={self.expires_at!r})"


# ---------------------------------------------------------------------------
# What a scope may name
# ---------------------------------------------------------------------------
async def open_record_types(connection: Any, tenant_id: UUID) -> dict[str, Any]:
    """The record types a scope can name: installed, enabled here and open to accounts.

    By key, with ``module``, ``label`` and ``is_submittable``. Rows have no
    scope of their own: they follow their document. The right to make entities
    (:data:`~erp_core.custom_entities.names.BUILDER`) is a scope, but no type.
    """
    rows = await connection.fetch(
        "SELECT e.key, e.module, e.label, e.is_submittable FROM meta.entity e"  # noqa: S608 a constant condition
        f" WHERE e.is_active AND NOT e.is_child AND NOT {PEOPLE_ONLY_SQL}"
        " AND (e.module = $2 OR EXISTS (SELECT 1 FROM meta.tenant_module t"
        " WHERE t.tenant_id = $1 AND t.module = e.module AND t.state = 'enabled'))"
        " ORDER BY e.key",
        tenant_id,
        KERNEL_NAME,
    )
    made = await applied_entities(connection, tenant_id=tenant_id)
    return {row["key"]: row for row in rows} | {
        key: entity.listed
        for key, entity in made.items()
        if not entity.is_child and not entity.definition.get("people_only", False)
    }


async def checked_scopes(connection: Any, tenant_id: UUID, wanted: Any) -> tuple[Scope, ...]:
    """Scopes from their JSON form, on record types that accounts can use here."""
    scopes = parse_scopes(wanted)
    known = await open_record_types(connection, tenant_id) | {BUILDER: {"is_submittable": False}}
    for scope in scopes:
        record_type = known.get(scope.entity)
        if record_type is None:
            message = f"{scope.entity} is not a record type an account can use"
            code = "service_account_scope_unknown"
        elif scope.actions & LIFECYCLE_ACTIONS and not record_type["is_submittable"]:
            message = f"{scope.entity} can't be submitted, cancelled or amended"
            code = "service_account_scope_not_submittable"
        else:
            continue
        raise errors.ValidationError(
            f"Invalid scopes: {message}",
            field_errors=[{"field": "scopes", "message": message, "code": code}],
            code=code,
            params={"entity": scope.entity},
        )
    return scopes


# ---------------------------------------------------------------------------
# What a person may give
# ---------------------------------------------------------------------------
class HeldRights:
    """Compares scopes with what people hold, reading each role grant and person once.

    Make one per request and ask it about as many accounts as needed.
    """

    def __init__(self, connection: Any, tenant_id: UUID) -> None:
        self._connection = connection
        self._tenant_id = tenant_id
        self._store = PermissionStore()
        self._people: dict[UUID, Guarantor] = {}

    async def missing(
        self, row: Any, person: UUID | None, *, scopes: Sequence[Scope] | None = None
    ) -> dict[str, list[str]]:
        """Per record type, what ``scopes`` say but ``person`` doesn't hold.

        ``row`` is the account; its stored scopes count when none are given.
        Nobody (``None``) holds nothing. An action held for owned documents
        only counts as held: the account then has it for its own. Field levels
        appear as ``level 1``.
        """
        wanted = parse_scopes(stored_json(row["scopes"])) if scopes is None else tuple(scopes)
        store = self._store.answering_for(
            AccountAccess(
                account_id=row["id"],
                user_id=row["auth_user_id"],
                name=row["name"],
                scopes=wanted,
                guarantors=() if person is None else (await self._guarantor(person),),
            )
        )
        found: dict[str, list[str]] = {}
        for scope in wanted:
            bundle = await store.for_entity(
                self._connection, tenant_id=self._tenant_id, entity_key=scope.entity
            )
            granted: dict[int, set[str]] = {}
            for grant in bundle.permissions:
                granted.setdefault(grant.permlevel, set()).update(grant.rights)
            gaps = [
                action
                for action in scope.as_json()["actions"]
                if action not in granted.get(0, set())
            ]
            gaps += [
                f"level {level}"
                for level in sorted(scope.field_levels)
                if (scope.actions & {"read", "write"}) - granted.get(level, set())
            ]
            if gaps:
                found[scope.entity] = gaps
        return dict(sorted(found.items()))

    async def _guarantor(self, person: UUID) -> Guarantor:
        known = self._people.get(person)
        if known is None:
            known = self._people[person] = await load_guarantor(
                self._connection, tenant_id=self._tenant_id, user_id=person
            )
        return known


async def require_held(
    connection: Any, tenant_id: UUID, row: Any, person: UUID, *, scopes: Sequence[Scope]
) -> None:
    """403 unless ``person`` holds everything ``scopes`` would let the account do."""
    missing = await HeldRights(connection, tenant_id).missing(row, person, scopes=scopes)
    if not missing:
        return
    listed = "; ".join(f"{entity}: {', '.join(gaps)}" for entity, gaps in missing.items())
    raise errors.PermissionDenied(
        f"You can only give an account what you may do yourself. Missing: {listed}",
        code="service_account_beyond_own_rights",
        params={"missing": listed},
    )


# ---------------------------------------------------------------------------
# Accounts
# ---------------------------------------------------------------------------
def _clean_name(name: str) -> str:
    cleaned = name.strip()
    if not 1 <= len(cleaned) <= MAX_NAME_LENGTH:
        raise errors.ValidationError(
            f"Invalid name: must be 1 to {MAX_NAME_LENGTH} characters",
            field_errors=[
                {"field": "name", "message": f"must be 1 to {MAX_NAME_LENGTH} characters"}
            ],
        )
    return cleaned


def _clean_description(description: str | None) -> str | None:
    cleaned = (description or "").strip()
    if len(cleaned) > MAX_DESCRIPTION_LENGTH:
        message = f"must be at most {MAX_DESCRIPTION_LENGTH} characters"
        raise errors.ValidationError(
            f"Invalid description: {message}",
            field_errors=[{"field": "description", "message": message}],
        )
    return cleaned or None


async def _require_free_name(
    connection: Any, tenant_id: UUID, name: str, *, except_id: UUID | None = None
) -> None:
    taken = await connection.fetchval(
        "SELECT 1 FROM core.service_account"
        " WHERE tenant_id = $1 AND lower(name) = lower($2) AND deleted_at IS NULL"
        " AND id IS DISTINCT FROM $3",
        tenant_id,
        name,
        except_id,
    )
    if taken:
        raise errors.ConflictError(
            f"A service account named {name!r} exists already",
            field_errors=[{"field": "name", "message": "this name is taken"}],
            code="service_account_name_taken",
            params={"name": name},
        )


async def read_account(
    connection: Any, tenant_id: UUID, account_id: UUID, *, lock: bool = False
) -> Any:
    """One account that is not deleted; 404 otherwise. ``lock`` holds its row."""
    query = (
        "SELECT * FROM core.service_account WHERE tenant_id = $1 AND id = $2 AND deleted_at IS NULL"
    )
    row = await connection.fetchrow(f"{query} FOR UPDATE" if lock else query, tenant_id, account_id)
    if row is None:
        raise errors.NotFound(f"Unknown service account {account_id}")
    return row


async def create_account(
    connection: Any,
    tenant_id: UUID,
    *,
    auth_user_id: UUID,
    name: str,
    description: str | None,
    scopes: Sequence[Scope],
    limits: Sequence[RecordLimit],
    person: UUID,
) -> Any:
    """Store a new account that ``person`` answers for; it has no secret yet."""
    cleaned = _clean_name(name)
    await _require_free_name(connection, tenant_id, cleaned)
    row = await insert(
        connection,
        SERVICE_ACCOUNT,
        {
            "auth_user_id": auth_user_id,
            "name": cleaned,
            "description": _clean_description(description),
            "scopes": json.dumps([scope.as_json() for scope in scopes]),
            "limits": json.dumps([limit.as_json() for limit in limits]),
            "granted_by": person,
            "created_by": person,
        },
    )
    await require_held(connection, tenant_id, row, person, scopes=scopes)
    return row


async def change_account(
    connection: Any,
    tenant_id: UUID,
    account_id: UUID,
    *,
    version: int,
    person: UUID,
    name: str | None = None,
    description: str | None = None,
    enabled: bool | None = None,
    scopes: Sequence[Scope] | None = None,
    limits: Sequence[RecordLimit] | None = None,
) -> Any:
    """Change an account; what is ``None`` stays.

    Setting scopes or limits makes ``person`` the one who answers for them, so
    they must hold all of the account's scopes, not only the new ones. So must
    somebody who enables an account.
    """
    row = await read_account(connection, tenant_id, account_id, lock=True)
    if row["version"] != version:
        raise errors.ConflictError(
            "This service account was changed by somebody else", code="stale_version"
        )
    values: dict[str, Any] = {}
    if name is not None:
        values["name"] = _clean_name(name)
        await _require_free_name(connection, tenant_id, values["name"], except_id=account_id)
    if description is not None:
        values["description"] = _clean_description(description)
    if enabled is not None:
        values["enabled"] = enabled
    if scopes is not None:
        values["scopes"] = json.dumps([scope.as_json() for scope in scopes])
    if limits is not None:
        values["limits"] = json.dumps([limit.as_json() for limit in limits])
    if scopes is not None or limits is not None:
        values["granted_by"] = person
    if "granted_by" in values or (enabled and not row["enabled"]):
        wanted = parse_scopes(stored_json(row["scopes"])) if scopes is None else scopes
        await require_held(connection, tenant_id, row, person, scopes=wanted)
    if not values:
        return row
    return await update(
        connection, SERVICE_ACCOUNT, account_id, {**values, "version": Increment(1)}
    )


async def delete_account(connection: Any, tenant_id: UUID, account_id: UUID) -> Any:
    """Delete an account: it can't sign in, and only its name stays for the history."""
    row = await read_account(connection, tenant_id, account_id, lock=True)
    for secret in await _live_secrets(connection, tenant_id, account_id):
        await update(connection, SERVICE_ACCOUNT_SECRET, secret["id"], {"revoked_at": NOW})
    await update(
        connection,
        SERVICE_ACCOUNT,
        account_id,
        {
            "enabled": False,
            "scopes": "[]",
            "limits": "[]",
            "deleted_at": NOW,
            "version": Increment(1),
        },
    )
    # They hold documents as the account saw them.
    await delete_where(connection, IDEMPOTENCY_KEY, {"user_id": row["auth_user_id"]})
    return row


# ---------------------------------------------------------------------------
# Secrets
# ---------------------------------------------------------------------------
async def _live_secrets(connection: Any, tenant_id: UUID, account_id: UUID) -> list[Any]:
    rows: list[Any] = await connection.fetch(
        "SELECT s.id, s.expires_at FROM core.service_account_secret s"  # noqa: S608 a constant condition
        f" WHERE s.tenant_id = $1 AND s.account_id = $2 AND {LIVE_SECRET_SQL}"
        " ORDER BY s.created_at, s.id",
        tenant_id,
        account_id,
    )
    return rows


async def issue_secret(
    connection: Any,
    tenant_id: UUID,
    account_id: UUID,
    *,
    person: UUID,
    overlap: timedelta = DEFAULT_OVERLAP,
    lifetime: timedelta | None = None,
) -> IssuedSecret:
    """Issue a secret and return it, the only time it is known.

    The secret before it ends after ``overlap`` (at once when zero). A third
    live secret is refused: revoke one first. ``person`` knows the secret, so
    they must hold everything the account may do.
    """
    if not timedelta(0) <= overlap <= MAX_OVERLAP:
        raise errors.ValidationError(
            f"Invalid overlap: at most {MAX_OVERLAP.days} days",
            field_errors=[{"field": "overlap_hours", "message": "out of range"}],
        )
    # The lock makes a second request wait, so two can't both see one live secret.
    row = await read_account(connection, tenant_id, account_id, lock=True)
    scopes = parse_scopes(stored_json(row["scopes"]))
    await require_held(connection, tenant_id, row, person, scopes=scopes)
    live = await _live_secrets(connection, tenant_id, account_id)
    if len(live) >= MAX_LIVE_SECRETS:
        raise errors.ConflictError(
            f"This account has {MAX_LIVE_SECRETS} secrets already: revoke one first",
            code="service_account_too_many_secrets",
        )
    # The database's clock, as in every check of a secret: this server's may differ.
    now: datetime = await connection.fetchval("SELECT now()")
    for earlier in live:
        if not overlap:
            ending: dict[str, Any] = {"revoked_at": NOW}
        elif earlier["expires_at"] is None or earlier["expires_at"] > now + overlap:
            ending = {"expires_at": now + overlap}
        else:
            continue  # It ends sooner by itself.
        await update(connection, SERVICE_ACCOUNT_SECRET, earlier["id"], ending)
    secret = SECRET_PREFIX + secrets.token_urlsafe(SECRET_BYTES)
    stored = await insert(
        connection,
        SERVICE_ACCOUNT_SECRET,
        {
            "account_id": account_id,
            "secret_hash": hash_secret(secret),
            "hint": secret[-4:],
            "created_by": person,
            "expires_at": None if lifetime is None else now + lifetime,
        },
    )
    return IssuedSecret(id=stored["id"], secret=secret, expires_at=stored["expires_at"])


async def revoke_secret(
    connection: Any, tenant_id: UUID, account_id: UUID, secret_id: UUID
) -> None:
    """End a secret, and every token made with it, at once. 404 when it has ended already."""
    await read_account(connection, tenant_id, account_id)
    live = await _live_secrets(connection, tenant_id, account_id)
    if secret_id not in {secret["id"] for secret in live}:
        raise errors.NotFound(f"Unknown secret {secret_id}")
    await update(connection, SERVICE_ACCOUNT_SECRET, secret_id, {"revoked_at": NOW})


# ---------------------------------------------------------------------------
# Sign-in
# ---------------------------------------------------------------------------
async def secret_claims(
    connection: Any, account_id: UUID, secret_hash: str
) -> tuple[UUID, dict[str, Any]] | None:
    """The identity user and token claims for a secret, or ``None`` for any failure.

    The caller must not say why it failed: an unknown account, a disabled one, one
    of a suspended tenant and a wrong secret look the same.
    """
    rows = await connection.fetch(
        "SELECT a.tenant_id, a.auth_user_id, s.id, s.secret_hash"  # noqa: S608 a constant condition
        " FROM core.service_account a"
        " JOIN core.service_account_secret s"
        " ON s.tenant_id = a.tenant_id AND s.account_id = a.id"
        " JOIN core.tenant t ON t.id = a.tenant_id AND t.status = 'active'"
        f" WHERE a.id = $1 AND a.enabled AND a.deleted_at IS NULL AND {LIVE_SECRET_SQL}",
        account_id,
    )
    for row in rows:
        if hmac.compare_digest(row["secret_hash"].encode(), secret_hash.encode()):
            await update(
                connection,
                SERVICE_ACCOUNT_SECRET,
                row["id"],
                {"last_used_at": NOW},
                tenant_id=row["tenant_id"],
            )
            return row["auth_user_id"], {
                "tenant_id": str(row["tenant_id"]),
                "principal_type": "service",
                "secret_id": str(row["id"]),
                "platform_admin": False,
            }
    return None
