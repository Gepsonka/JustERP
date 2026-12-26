"""Creating service accounts, their scopes and their secrets (ADR 0014).

The rules of managing an account live here, for the API and the command line:

- nobody gives an account more than they may do themselves
  (:func:`require_held`), also not by changing it, enabling it again or issuing
  a secret for it;
- an account has at most two live secrets, and a new one ends the one before
  after an overlap;
- a secret is returned once and stored as a hash.

Whether the caller may manage accounts at all is checked by the caller, and so
is whether the record types and records exist. The audit trail takes the person
from the transaction (:func:`~erp_core.kernel.audit.audit_actor`).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.data import NOW, Increment, insert, update
from erp_core.permissions import PermissionStore
from erp_core.service_accounts import (
    AccountAccess,
    Guarantor,
    RecordLimit,
    Scope,
    load_guarantor,
    parse_scopes,
    stored_json,
)
from erp_core.tables import SERVICE_ACCOUNT, SERVICE_ACCOUNT_SECRET

__all__ = [
    "DEFAULT_OVERLAP",
    "MAX_OVERLAP",
    "IssuedSecret",
    "change_account",
    "create_account",
    "delete_account",
    "guaranteed_access",
    "hash_secret",
    "issue_secret",
    "read_account",
    "require_held",
    "revoke_secret",
    "secret_claims",
    "unheld_actions",
]

#: Marks a JustERP service account secret, so that scanners can find a leaked one.
SECRET_PREFIX: Final = "jerp_sa_"  # noqa: S105 a prefix, not a secret
SECRET_BYTES: Final = 32

#: An account may hold two live secrets: the new one and the one it replaces.
MAX_LIVE_SECRETS: Final = 2
DEFAULT_OVERLAP: Final = timedelta(hours=24)
MAX_OVERLAP: Final = timedelta(days=30)

MAX_NAME_LENGTH: Final = 100

_LIVE: Final = "revoked_at IS NULL AND (expires_at IS NULL OR expires_at > now())"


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
# What a person may give
# ---------------------------------------------------------------------------
def guaranteed_access(
    row: Any, *, scopes: Sequence[Scope] | None = None, guarantors: Sequence[Guarantor]
) -> AccountAccess:
    """The account of ``row`` as it would be with these scopes and people."""
    stored = parse_scopes(stored_json(row["scopes"]))
    return AccountAccess(
        account_id=row["id"],
        user_id=row["auth_user_id"],
        name=row["name"],
        scopes=stored if scopes is None else tuple(scopes),
        guarantors=tuple(guarantors),
    )


async def unheld_actions(
    connection: Any, tenant_id: UUID, access: AccountAccess
) -> dict[str, list[str]]:
    """Per record type, what the scopes say but the people behind them don't hold.

    An action held for owned documents only counts as held: the account then has
    it for its own. Field levels appear as ``level 1``.
    """
    store = PermissionStore(account=access)
    missing: dict[str, list[str]] = {}
    for scope in access.scopes:
        bundle = await store.for_entity(connection, tenant_id=tenant_id, entity_key=scope.entity)
        granted: dict[int, set[str]] = {}
        for row in bundle.permissions:
            granted.setdefault(row.permlevel, set()).update(row.rights)
        gaps = [
            action for action in scope.as_json()["actions"] if action not in granted.get(0, set())
        ]
        gaps += [
            f"level {level}"
            for level in sorted(scope.field_levels)
            if (scope.actions & {"read", "write"}) - granted.get(level, set())
        ]
        if gaps:
            missing[scope.entity] = gaps
    return missing


async def require_held(
    connection: Any, tenant_id: UUID, row: Any, person: UUID, *, scopes: Sequence[Scope]
) -> None:
    """403 unless ``person`` holds everything ``scopes`` would let the account do."""
    guarantor = await load_guarantor(connection, tenant_id=tenant_id, user_id=person)
    access = guaranteed_access(row, scopes=scopes, guarantors=[guarantor])
    missing = await unheld_actions(connection, tenant_id, access)
    if not missing:
        return
    listed = "; ".join(f"{entity}: {', '.join(gaps)}" for entity, gaps in sorted(missing.items()))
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


async def _require_free_name(
    connection: Any, tenant_id: UUID, name: str, *, except_id: UUID | None = None
) -> None:
    taken = await connection.fetchval(
        "SELECT 1 FROM core.service_account"
        " WHERE tenant_id = $1 AND name = $2 AND deleted_at IS NULL AND id IS DISTINCT FROM $3",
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
            "description": (description or "").strip() or None,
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
        values["description"] = description.strip() or None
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
    return row


# ---------------------------------------------------------------------------
# Secrets
# ---------------------------------------------------------------------------
async def _live_secrets(connection: Any, tenant_id: UUID, account_id: UUID) -> list[Any]:
    rows: list[Any] = await connection.fetch(
        "SELECT id, expires_at FROM core.service_account_secret"  # noqa: S608 a constant condition
        f" WHERE tenant_id = $1 AND account_id = $2 AND {_LIVE} ORDER BY created_at, id",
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
    now = datetime.now(UTC)
    for earlier in live:
        if earlier["expires_at"] is None or earlier["expires_at"] > now + overlap:
            await update(
                connection, SERVICE_ACCOUNT_SECRET, earlier["id"], {"expires_at": now + overlap}
            )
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

    The caller must not say why it failed: an unknown account, a disabled one and
    a wrong secret look the same.
    """
    rows = await connection.fetch(
        "SELECT a.tenant_id, a.auth_user_id, s.id, s.secret_hash"
        " FROM core.service_account a"
        " JOIN core.service_account_secret s"
        " ON s.tenant_id = a.tenant_id AND s.account_id = a.id"
        " WHERE a.id = $1 AND a.enabled AND a.deleted_at IS NULL AND s.revoked_at IS NULL"
        " AND (s.expires_at IS NULL OR s.expires_at > now())",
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
