"""Document comments with mentions (issue #35, ``ARCHITECTURE.md`` §19, §20).

``core.Comment`` targets any document through ``reference_entity`` +
``reference_id`` (the same idea as a ``dynamic_link``), so commenting
needs no per-entity code::

    GET    /api/v1/resource/{entity}/{id}/comments
    POST   /api/v1/resource/{entity}/{id}/comments
    PATCH  /api/v1/resource/{entity}/{id}/comments/{comment_id}
    DELETE /api/v1/resource/{entity}/{id}/comments/{comment_id}

Authorisation mirrors reads: the caller needs a read grant on the target
entity and the target document must be visible through tenant scope and
record rules (404 otherwise, exactly like a normal read), so comments on
other tenants' documents are impossible. The author always comes from the
token, never from the client. Comments are never hard-deleted by users:
DELETE soft-deletes (the timeline keeps a tombstone). An author may edit
their own comment; an author or a Tenant Admin may delete it.

Mentions are user ids sent with the body. Each one must be a member of
the tenant AND may read the target document (a 400 naming the offending
id otherwise), so a mention never notifies someone who could not open the
document. One ``core.Comment.mentioned`` outbox event is emitted per
mentioned user, plus ``core.Comment.created`` for the comment itself.
When the optional ``notifications`` module is enabled the mentions also
fan out through the ``notifications.send`` feature (``comment_mentioned``
template, in-app only, same transaction); without the module comments
and mentions still work and no notification row is created (``ARCHITECTURE.md``
§9.12, issue #225: the kernel never imports the module).
"""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from typing import Any
from uuid import UUID

from erp_core import errors, naming
from erp_core.data import NOW, Increment, insert, update
from erp_core.engine import EngineHandle
from erp_core.kernel.schema.writes import kernel_table
from erp_core.outbox import emit_event
from erp_core.permissions import PermissionStore, forbidden

from erp_api.resource.common import (
    _check_entity_key,
)
from erp_api.resource.compiled import (
    CompiledRequest,
    _bundle_for,
    _ensure_any_grant,
    _qualified,
    _read_spec,
    _record_clause,
)

_COMMENT_LIMIT_DEFAULT = 50
_COMMENT_LIMIT_MAX = 200

_COMMENT_BODY_MIN = 1
_COMMENT_BODY_MAX = 10_000
_COMMENT_MENTIONS_MAX = 20

_COMMENT_NAMING_SERIES = "COMM-.#####"

_MENTIONABLE_LIMIT_DEFAULT = 20
_MENTIONABLE_LIMIT_MAX = 20
# Candidates scanned per request before the may-read filter; the response
# itself never exceeds _MENTIONABLE_LIMIT_MAX.

_ADMIN_ROLE = "Tenant Admin"


# ---------------------------------------------------------------------------
# Keyset cursor (wire-compatible with the timeline cursor)
# ---------------------------------------------------------------------------
def _encode_comment_cursor(at: datetime, row_id: UUID) -> str:
    """Encode a ``(created_at, id)`` page position (same shape as timeline)."""
    payload = json.dumps({"at": at.isoformat(), "id": str(row_id)}).encode()
    return base64.urlsafe_b64encode(payload).decode()


def _decode_comment_cursor(cursor: str) -> tuple[datetime, UUID]:
    """Decode a page cursor; 400 when it is not decodable."""
    try:
        payload = json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
        return datetime.fromisoformat(payload["at"]), UUID(str(payload["id"]))
    except (ValueError, KeyError, TypeError, binascii.Error) as exc:
        raise errors.ValidationError(
            "Invalid cursor: not decodable",
            field_errors=[{"field": "cursor", "message": "cursor is not decodable"}],
        ) from exc


# ---------------------------------------------------------------------------
# Target visibility (mirrors reads)
# ---------------------------------------------------------------------------
async def _assert_comment_target(
    engine: EngineHandle, entity_key: str, document_id: UUID
) -> CompiledRequest:
    """Check the target document is visible; 404 when hidden, like a read.

    The caller needs a read grant on the entity (403 otherwise) and the
    row must pass tenant scope plus record rules, so cross-tenant comment
    reads and writes are impossible.
    """
    _check_entity_key(entity_key)
    bundle, _ = await _read_spec(engine.tx, engine.tenant_id, entity_key)
    grants = await _bundle_for(engine, entity_key)
    await _ensure_any_grant(grants, engine=engine, entity_key=entity_key, right="read")
    clause, extra = await _record_clause(engine, grants, bundle.spec, entity_key, "read", offset=2)
    visibility = (
        f"SELECT 1 FROM {_qualified(bundle)}"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL"
    )
    params: list[Any] = [document_id, engine.tenant_id, *extra]
    if clause is not None:
        visibility += f" AND {clause}"
    if await engine.tx.connection.fetchval(visibility, *params) is None:
        raise errors.NotFound(f"Unknown {entity_key} document {document_id}")
    return bundle


async def _require_more_than_reading(engine: EngineHandle, entity_key: str) -> None:
    """403 for a service account that may only read (ADR 0014).

    A comment notifies the people it mentions, so a program needs ``create`` or
    ``write`` on the document's type for it.
    """
    if engine.account is None:
        return
    grants = await _bundle_for(engine, entity_key)
    if not any(
        row.permlevel == 0 and {"create", "write"} & row.rights for row in grants.permissions
    ):
        raise forbidden(entity_key, "write")


async def _user_may_read(
    engine: EngineHandle,
    bundle: CompiledRequest,
    *,
    entity_key: str,
    document_id: UUID,
    user_id: UUID,
    roles: Sequence[str],
) -> bool:
    """Whether ``user_id`` with ``roles`` may read the target document.

    Same path as reads — a read grant plus tenant scope and record rules —
    evaluated for the mentioned user instead of the caller.
    """
    if engine.account is not None:
        # The caller's store answers from the scopes of the account; this is about a person.
        engine = replace(engine, permissions=PermissionStore())
    grants = await _bundle_for(engine, entity_key)
    if not any("read" in row.rights for row in grants.for_roles(roles)):
        return False
    clause, extra = await _record_clause(
        engine, grants, bundle.spec, entity_key, "read", offset=2, roles=roles, user_id=user_id
    )
    query = (
        f"SELECT 1 FROM {_qualified(bundle)}"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL"
    )
    params: list[Any] = [document_id, engine.tenant_id, *extra]
    if clause is not None:
        query += f" AND {clause}"
    return await engine.tx.connection.fetchval(query, *params) is not None


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------
def _validate_body(body: Any) -> str:
    """Body is plain text, 1 to 10,000 characters."""
    if not isinstance(body, str) or not _COMMENT_BODY_MIN <= len(body) <= _COMMENT_BODY_MAX:
        raise errors.ValidationError(
            "Invalid comment: body must be between 1 and 10000 characters",
            field_errors=[{"field": "body", "message": "must be between 1 and 10000 characters"}],
        )
    return body


def _invalid_mention(user_id: str, message: str) -> errors.ValidationError:
    """400 naming the offending mentioned id (never the reason's details)."""
    return errors.ValidationError(
        f"Invalid mentions: user {user_id} {message}",
        field_errors=[{"field": "mentions", "message": f"user {user_id} {message}"}],
    )


async def _validate_mentions(
    engine: EngineHandle,
    bundle: CompiledRequest,
    *,
    entity_key: str,
    document_id: UUID,
    mentions: Any,
) -> list[str]:
    """Validate mention ids; duplicates collapse, order is kept.

    Every id must parse as a UUID, belong to a member of the tenant, and
    may read the target document — a mention never notifies someone who
    could not open the document.
    """
    if mentions is None:
        return []
    if not isinstance(mentions, list):
        raise errors.ValidationError(
            "Invalid mentions: expected a list of user ids",
            field_errors=[{"field": "mentions", "message": "expected a list of user ids"}],
        )
    seen: list[str] = []
    for raw in mentions:
        try:
            candidate = UUID(str(raw))
        except (ValueError, TypeError, AttributeError) as exc:
            raise _invalid_mention(str(raw), "is not a valid user id") from exc
        if str(candidate) not in seen:
            seen.append(str(candidate))
    if len(seen) > _COMMENT_MENTIONS_MAX:
        raise errors.ValidationError(
            f"Invalid mentions: at most {_COMMENT_MENTIONS_MAX} users may be mentioned",
            field_errors=[
                {
                    "field": "mentions",
                    "message": f"at most {_COMMENT_MENTIONS_MAX} users may be mentioned",
                }
            ],
        )
    for user_id in seen:
        member = await engine.tx.connection.fetchval(
            "SELECT 1 FROM core.user_role WHERE tenant_id = $1 AND user_id = $2",
            engine.tenant_id,
            UUID(user_id),
        )
        if member is None:
            raise _invalid_mention(user_id, "is not a member of this tenant")
        role_rows = await engine.tx.connection.fetch(
            "SELECT r.name FROM core.role r"
            " JOIN core.user_role ur ON ur.tenant_id = r.tenant_id AND ur.role_id = r.id"
            " WHERE ur.tenant_id = $1 AND ur.user_id = $2",
            engine.tenant_id,
            UUID(user_id),
        )
        if not await _user_may_read(
            engine,
            bundle,
            entity_key=entity_key,
            document_id=document_id,
            user_id=UUID(user_id),
            roles=[row["name"] for row in role_rows],
        ):
            raise _invalid_mention(user_id, "cannot read this document")
    return seen


async def _actor_labels(engine: EngineHandle, user_ids: Sequence[UUID]) -> dict[str, str | None]:
    r"""Display names for timeline actors (issue #168), one query.

    Returns ``{str(id): display_name or None}``; unknown ids are absent so
    callers fall back to ``"Someone"`` instead of showing a raw UUID.
    Email is not read here (it lives in the sign-in service's own database,
    reached only through its internal API), so the label is the
    ``core.\"user\".display_name`` when set.
    """
    unique = list(dict.fromkeys(user_ids))
    if not unique:
        return {}
    # Only members of this tenant are labelled: the user directory is
    # shared by every tenant. A service account keeps its name when deleted.
    rows = await engine.tx.connection.fetch(
        'SELECT u.id, u.display_name FROM core."user" u'
        " WHERE u.id = ANY($1::uuid[]) AND EXISTS (SELECT 1 FROM core.user_role m"
        " WHERE m.tenant_id = $2 AND m.user_id = u.id)"
        " UNION ALL SELECT a.auth_user_id, a.name FROM core.service_account a"
        " WHERE a.tenant_id = $2 AND a.auth_user_id = ANY($1::uuid[])",
        unique,
        engine.tenant_id,
    )
    return {str(row["id"]): row["display_name"] for row in rows}


def _display_label(display_name: Any) -> str:
    """Human label for a member; never a raw UUID (issue #168)."""
    if isinstance(display_name, str) and display_name.strip() != "":
        return display_name.strip()[:200]
    return "Someone"


def _clean_label(labels: dict[str, str | None], row: Any) -> str | None:
    """Author label for a comment row, or None when unknown.

    Takes the display name from a ``_actor_labels`` map keyed by string
    id; blank and missing names yield None so ``_comment_item`` omits
    the additive ``label`` key instead of sending a blank label.
    """
    created_by = row["created_by"]
    if created_by is None:
        return None
    name = labels.get(str(created_by))
    if isinstance(name, str) and name.strip() != "":
        return name.strip()[:200]
    return None


async def list_mentionable(
    engine: EngineHandle,
    entity_key: str,
    document_id: UUID,
    *,
    q: str | None = None,
    limit: int = _MENTIONABLE_LIMIT_DEFAULT,
) -> dict[str, Any]:
    """Members of the current tenant who may read the document (issue #168).

    ``GET /api/v1/resource/{entity}/{id}/mentionable`` backs the comment
    mention picker: at most ``limit`` (default 20, max 20) ``{id, label}``
    rows for tenant members who pass the same visibility rule
    ``_validate_mentions`` enforces, optionally matching ``q`` against the
    display name (case-insensitive substring). The target resolves exactly
    like a read (404 when hidden), so other tenants' documents — and their
    members — are never visible. Email is not readable by the engine role,
    so ``label`` is the display name, or ``"Someone"`` when unset.
    """
    if not 1 <= limit <= _MENTIONABLE_LIMIT_MAX:
        raise errors.ValidationError(
            f"Invalid limit {limit}: must be between 1 and {_MENTIONABLE_LIMIT_MAX}",
            field_errors=[{"field": "limit", "message": "must be between 1 and 20"}],
        )
    needle = q.strip() if isinstance(q, str) else ""
    if len(needle) > 200:
        raise errors.ValidationError(
            "Invalid q: must be at most 200 characters",
            field_errors=[{"field": "q", "message": "must be at most 200 characters"}],
        )
    bundle = await _assert_comment_target(engine, entity_key, document_id)
    pattern = f"%{needle}%" if needle != "" else None
    rows = await engine.tx.connection.fetch(
        "SELECT DISTINCT u.id AS id, u.display_name AS display_name"
        ' FROM core."user" u'
        " JOIN core.user_role ur ON ur.user_id = u.id"
        " WHERE ur.tenant_id = $1"
        + (" AND u.display_name ILIKE $2" if pattern else "")
        + " ORDER BY u.display_name NULLS LAST, u.id LIMIT 100",
        *([engine.tenant_id] + ([pattern] if pattern is not None else [])),
    )
    items: list[dict[str, str]] = []
    for row in rows:
        if len(items) >= limit:
            break
        candidate = row["id"]
        role_rows = await engine.tx.connection.fetch(
            "SELECT r.name FROM core.role r"
            " JOIN core.user_role ur ON ur.tenant_id = r.tenant_id AND ur.role_id = r.id"
            " WHERE ur.tenant_id = $1 AND ur.user_id = $2",
            engine.tenant_id,
            candidate,
        )
        if not await _user_may_read(
            engine,
            bundle,
            entity_key=entity_key,
            document_id=document_id,
            user_id=candidate,
            roles=[role_row["name"] for role_row in role_rows],
        ):
            continue
        items.append({"id": str(candidate), "label": _display_label(row["display_name"])})
    return {"items": items}


def _parse_mentions_column(value: Any) -> list[str]:
    """Read the ``mentions`` jsonb column back as a list of id strings."""
    if value is None:
        return []
    try:
        parsed = json.loads(value) if isinstance(value, str) else value
    except (ValueError, TypeError):
        return []
    if not isinstance(parsed, list):
        return []
    return [str(item) for item in parsed]


def _comment_item(row: Any, *, author_label: str | None = None) -> dict[str, Any]:
    """Serialize one comment row (never a deleted row; see tombstones).

    ``author_label`` is the author's display name when known; the key is
    omitted otherwise so older clients keep seeing plain ``{id}``.
    """
    edited_at = row["edited_at"]
    author: dict[str, Any] = {
        "id": str(row["created_by"]) if row["created_by"] is not None else None
    }
    if author_label is not None:
        author["label"] = author_label
    return {
        "id": str(row["id"]),
        "author": author,
        "at": row["created_at"].isoformat(),
        "edited": edited_at is not None,
        "edited_at": edited_at.isoformat() if edited_at is not None else None,
        "body": row["body"],
        "mentions": _parse_mentions_column(row["mentions"]),
    }


async def _notify_mentioned(
    engine: EngineHandle,
    *,
    entity_key: str,
    document_id: UUID,
    author_label: str | None,
    body: str,
    mentions: Sequence[str],
) -> None:
    """Fan out mention notifications through the optional feature (issue #225).

    Goes through ``ctx.features.call("notifications.send", ...)`` — the same
    service the notification module provides — instead of importing the
    module, so the kernel never names it (``ARCHITECTURE.md`` §9.11). The
    author is skipped (mentioning yourself notifies nobody) and the channel
    is in-app only; email stays opt-in per template. Rows are created in the
    comment's transaction, so a rolled-back comment leaves no notification
    behind. With the module absent the call degrades to a typed skip and
    comments still work.
    """
    targets = [user_id for user_id in mentions if user_id != str(engine.user_id)]
    if not targets:
        return
    commenter = author_label or "Someone"
    excerpt = body if len(body) <= 280 else body[:277] + "..."
    await engine.features.call(
        "notifications.send",
        engine.tx.connection,
        tenant_id=engine.tenant_id,
        template="comment_mentioned",
        context={
            "commenter": commenter,
            "document_label": entity_key,
            "excerpt": excerpt,
        },
        recipients=targets,
        channels=["in_app"],
        link_entity=entity_key,
        link_id=document_id,
        fallback="skip",
    )


_COMMENT_COLUMNS = "id, created_by, created_at, edited_at, body, mentions::text AS mentions"

COMMENT = kernel_table("core.comment")


async def _load_comment(
    engine: EngineHandle, *, entity_key: str, document_id: UUID, comment_id: UUID
) -> Any:
    """Load one live comment of the target document; 404 when missing.

    Takes a row lock: the only callers patch or delete the row, so
    concurrent writers serialize here instead of racing the later UPDATE
    (two simultaneous deletes used to turn the loser into a 500).
    """
    row = await engine.tx.connection.fetchrow(
        "SELECT id, created_by, created_at, edited_at, body, mentions::text AS mentions"
        " FROM core.comment"
        " WHERE id = $1 AND tenant_id = $2 AND reference_entity = $3"
        " AND reference_id = $4 AND deleted_at IS NULL FOR UPDATE",
        comment_id,
        engine.tenant_id,
        entity_key,
        document_id,
    )
    if row is None:
        raise errors.NotFound(f"Unknown comment {comment_id} on {entity_key} {document_id}")
    return row


# ---------------------------------------------------------------------------
# CRUD
# ---------------------------------------------------------------------------
async def list_comments(
    engine: EngineHandle,
    entity_key: str,
    document_id: UUID,
    *,
    limit: int = _COMMENT_LIMIT_DEFAULT,
    cursor: str | None = None,
) -> dict[str, Any]:
    """List a document's live comments, newest first, keyset-paginated."""
    if not 1 <= limit <= _COMMENT_LIMIT_MAX:
        raise errors.ValidationError(
            f"Invalid limit {limit}: must be between 1 and {_COMMENT_LIMIT_MAX}",
            field_errors=[{"field": "limit", "message": "must be between 1 and 200"}],
        )
    since: tuple[datetime, UUID] | None = None
    if cursor is not None:
        since = _decode_comment_cursor(cursor)
    await _assert_comment_target(engine, entity_key, document_id)

    rows = await engine.tx.connection.fetch(
        "SELECT id, created_by, created_at, edited_at, body, mentions::text AS mentions"
        " FROM core.comment"
        " WHERE tenant_id = $1 AND reference_entity = $2 AND reference_id = $3"
        " AND deleted_at IS NULL"
        + (" AND (created_at, id) < ($4, $5)" if since is not None else "")
        + " ORDER BY created_at DESC, id DESC"
        + f" LIMIT {limit + 1}",
        *(
            [engine.tenant_id, entity_key, document_id]
            + ([since[0], since[1]] if since is not None else [])
        ),
    )
    author_ids = [row["created_by"] for row in rows[:limit] if row["created_by"] is not None]
    labels = await _actor_labels(engine, author_ids)
    items = [_comment_item(row, author_label=_clean_label(labels, row)) for row in rows[:limit]]
    next_cursor = (
        _encode_comment_cursor(rows[limit - 1]["created_at"], rows[limit - 1]["id"])
        if len(rows) > limit
        else None
    )
    return {"items": items, "next_cursor": next_cursor}


async def create_comment(
    engine: EngineHandle,
    entity_key: str,
    document_id: UUID,
    values: Mapping[str, Any],
) -> dict[str, Any]:
    """Create a comment on a visible document; the author is the caller.

    Whoever reads a document may comment on it, except a service account
    (:func:`_require_more_than_reading`).
    """
    bundle = await _assert_comment_target(engine, entity_key, document_id)
    await _require_more_than_reading(engine, entity_key)
    if not isinstance(values, Mapping):
        raise errors.ValidationError(
            "Invalid comment: expected an object with body and mentions",
            field_errors=[{"field": "body", "message": "expected an object"}],
        )
    body = _validate_body(values.get("body"))
    mentions = await _validate_mentions(
        engine,
        bundle,
        entity_key=entity_key,
        document_id=document_id,
        mentions=values.get("mentions"),
    )

    name = await naming.allocate_name(
        engine.tx.connection,
        tenant_id=engine.tenant_id,
        series=_COMMENT_NAMING_SERIES,
        fields={"reference_entity": entity_key},
        gap_free=False,
    )
    row = await insert(
        engine.tx.connection,
        COMMENT,
        {
            "name": name,
            "owner_id": engine.user_id,
            "created_by": engine.user_id,
            "modified_by": engine.user_id,
            "reference_entity": entity_key,
            "reference_id": document_id,
            "body": body,
            "mentions": json.dumps(mentions),
            "custom": "{}",
        },
    )
    comment_id = row["id"]
    await emit_event(
        engine.tx.connection,
        tenant_id=engine.tenant_id,
        event_type="core.Comment.created",
        payload={
            "comment_id": str(comment_id),
            "reference_entity": entity_key,
            "reference_id": str(document_id),
            "author": str(engine.user_id),
            "mentions": mentions,
            "version": int(row["version"]),
        },
        entity_key="core.Comment",
        document_id=comment_id,
    )
    for mentioned_user_id in mentions:
        await emit_event(
            engine.tx.connection,
            tenant_id=engine.tenant_id,
            event_type="core.Comment.mentioned",
            payload={
                "comment_id": str(comment_id),
                "reference_entity": entity_key,
                "reference_id": str(document_id),
                "mentioned_user_id": mentioned_user_id,
                "author": str(engine.user_id),
            },
            entity_key="core.Comment",
            document_id=comment_id,
        )
    labels = await _actor_labels(engine, [row["created_by"]])
    await _notify_mentioned(
        engine,
        entity_key=entity_key,
        document_id=document_id,
        author_label=_clean_label(labels, row),
        body=body,
        mentions=mentions,
    )
    return _comment_item(row, author_label=_clean_label(labels, row))


async def patch_comment(
    engine: EngineHandle,
    entity_key: str,
    document_id: UUID,
    comment_id: UUID,
    values: Mapping[str, Any],
) -> dict[str, Any]:
    """Edit a comment's body and/or mentions; only the author may edit."""
    bundle = await _assert_comment_target(engine, entity_key, document_id)
    await _require_more_than_reading(engine, entity_key)
    stored = await _load_comment(
        engine, entity_key=entity_key, document_id=document_id, comment_id=comment_id
    )
    if stored["created_by"] != engine.user_id:
        raise errors.PermissionDenied(f"Requires 'write' on {entity_key}")
    if not isinstance(values, Mapping):
        raise errors.ValidationError(
            "Invalid comment: expected an object with body and mentions",
            field_errors=[{"field": "body", "message": "expected an object"}],
        )
    if "body" not in values and "mentions" not in values:
        raise errors.ValidationError(
            "Invalid comment: nothing to update (body and/or mentions)",
            field_errors=[{"field": "body", "message": "nothing to update"}],
        )
    body = _validate_body(values["body"]) if "body" in values else stored["body"]
    mentions = (
        await _validate_mentions(
            engine,
            bundle,
            entity_key=entity_key,
            document_id=document_id,
            mentions=values["mentions"],
        )
        if "mentions" in values
        else _parse_mentions_column(stored["mentions"])
    )
    row = await update(
        engine.tx.connection,
        COMMENT,
        comment_id,
        {
            "body": body,
            "mentions": json.dumps(mentions),
            "edited_at": NOW,
            "modified_at": NOW,
            "modified_by": engine.user_id,
            "version": Increment(1),
        },
        where={"deleted_at": None},
    )
    assert row is not None
    await emit_event(
        engine.tx.connection,
        tenant_id=engine.tenant_id,
        event_type="core.Comment.updated",
        payload={
            "comment_id": str(comment_id),
            "reference_entity": entity_key,
            "reference_id": str(document_id),
            "author": str(engine.user_id),
            "version": int(row["version"]),
        },
        entity_key="core.Comment",
        document_id=comment_id,
    )
    labels = await _actor_labels(engine, [row["created_by"]])
    return _comment_item(row, author_label=_clean_label(labels, row))


async def delete_comment(
    engine: EngineHandle, entity_key: str, document_id: UUID, comment_id: UUID
) -> None:
    """Soft-delete a comment; the author or a Tenant Admin may delete."""
    await _assert_comment_target(engine, entity_key, document_id)
    stored = await _load_comment(
        engine, entity_key=entity_key, document_id=document_id, comment_id=comment_id
    )
    if stored["created_by"] != engine.user_id and _ADMIN_ROLE not in engine.roles:
        raise errors.PermissionDenied(f"Requires 'delete' on {entity_key}")
    stamped = await update(
        engine.tx.connection,
        COMMENT,
        comment_id,
        {
            "deleted_at": NOW,
            "modified_at": NOW,
            "modified_by": engine.user_id,
            "version": Increment(1),
        },
        where={"deleted_at": None},
    )
    if stamped is None:
        # Unreachable through the API (the locked _load_comment above sees
        # the same snapshot), but a disappearing row must read as 404,
        # never as a 500 or a TypeError under `python -O`.
        raise errors.NotFound(f"Unknown comment {comment_id} on {entity_key} {document_id}")
    await emit_event(
        engine.tx.connection,
        tenant_id=engine.tenant_id,
        event_type="core.Comment.deleted",
        payload={
            "comment_id": str(comment_id),
            "reference_entity": entity_key,
            "reference_id": str(document_id),
            "author": str(engine.user_id),
            "version": int(stamped["version"]),
        },
        entity_key="core.Comment",
        document_id=comment_id,
    )


# ---------------------------------------------------------------------------
# Timeline merge
# ---------------------------------------------------------------------------
async def read_target_comments(
    engine: EngineHandle,
    *,
    entity_key: str,
    document_id: UUID,
    since: tuple[datetime, UUID] | None,
) -> list[dict[str, Any]]:
    """Timeline items for the target's comments, newest first.

    Deleted comments surface as tombstones (``deleted: true``) without
    body or mentions, so the timeline never leaks removed text.
    """
    rows = await engine.tx.connection.fetch(
        "SELECT id, created_by, created_at, edited_at, body,"
        " mentions::text AS mentions, deleted_at"
        " FROM core.comment"
        " WHERE tenant_id = $1 AND reference_entity = $2 AND reference_id = $3"
        + (" AND (created_at, id) < ($4, $5)" if since is not None else "")
        + " ORDER BY created_at DESC, id DESC",
        *(
            [engine.tenant_id, entity_key, document_id]
            + ([since[0], since[1]] if since is not None else [])
        ),
    )
    items: list[dict[str, Any]] = []
    for row in rows:
        actor = {"id": str(row["created_by"]) if row["created_by"] is not None else None}
        if row["deleted_at"] is not None:
            items.append(
                {
                    "id": str(row["id"]),
                    "kind": "comment",
                    "action": "delete",
                    "actor": actor,
                    "at": row["created_at"].isoformat(),
                    "deleted": True,
                }
            )
            continue
        edited_at = row["edited_at"]
        items.append(
            {
                "id": str(row["id"]),
                "kind": "comment",
                "action": "insert",
                "actor": actor,
                "at": row["created_at"].isoformat(),
                "edited": edited_at is not None,
                "edited_at": edited_at.isoformat() if edited_at is not None else None,
                "body": row["body"],
                "mentions": _parse_mentions_column(row["mentions"]),
            }
        )
    return items
