"""Document timeline: audit versions with lifecycle transitions (§19).

``GET /api/v1/resource/{entity}/{id}/timeline`` returns the document's
``audit.change_log`` rows newest first, keyset-paginated on
``(created_at, id)``. Every item looks like::

    {id, kind, action, actor: {id}, at, changes: [{field, label, old, new}]}

``kind`` is derived from the row: ``insert`` → ``created`` (relabeled to
``amended`` when the lifecycle outbox holds an ``amended`` event for the
document), updates carrying a ``0 → 1`` / ``1 → 2`` ``docstatus`` change →
``submitted`` / ``cancelled``, ``delete`` → ``deleted`` and ``sudo`` →
``system``. Comments (``core.Comment`` rows on the document, issue #35)
appear interleaved as ``kind: "comment"`` items carrying ``body``,
``mentions`` and an ``edited`` flag; deleted comments appear as tombstones
(``deleted: true``) without body or mentions. The schema is extensible
(``kind`` is an open set): emails and attachments do not exist yet, so
nothing is invented for them.

Visibility mirrors reads: the caller needs a read grant on the entity and
the document must pass tenant scope plus record rules, otherwise the
timeline is 404 like a normal read. ``changes`` only contains fields the
caller may read at their permlevel (system columns are always hidden and
``custom`` is expanded to its own keys) and only values that say something
(no empty to empty); an update whose changes are all hidden is omitted
rather than shown empty. ``system`` (sudo) entries are
visible only to the Tenant Admin role. Child-table rows of the document
are included with a ``child`` marker. Other tenants' rows are never
visible (the forced ``tenant_isolation`` policy plus an explicit
``tenant_id`` filter).
"""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Mapping
from datetime import datetime
from typing import Any
from uuid import UUID

from erp_core import errors
from erp_core.engine import EngineHandle
from erp_core.metadata.compiler import CompiledField

from erp_api.models import READABLE_STANDARD_FIELDS
from erp_api.resource.children import _child_request
from erp_api.resource.comments import _actor_labels, read_target_comments
from erp_api.resource.common import (
    CHILD_LINK_COLUMNS,
    _check_entity_key,
)
from erp_api.resource.compiled import (
    _bundle_for,
    _ensure_any_grant,
    _qualified,
    _read_spec,
    _readable_names,
    _record_clause,
    _shared_by,
    level0_field_names,
    shared_document_ids,
)

_TIMELINE_LIMIT_DEFAULT = 50
_TIMELINE_LIMIT_MAX = 200

#: Standard columns whose changes tell a person something, with their labels.
#: The document's own fields bring theirs from the metadata.
_STANDARD_LABELS = {"name": "Name", "workflow_state": "State"}

#: Audit payload keys that are engine bookkeeping, never user data. Leaving
#: them out is the server's job: every client gets the same history, and a
#: page is counted in entries that are shown.
_SYSTEM_COLUMNS = frozenset(READABLE_STANDARD_FIELDS) - _STANDARD_LABELS.keys()

_ADMIN_ROLE = "Tenant Admin"

#: Audit rows about how a write was allowed, not what it changed: a hook's
#: escalation, and a system submit or cancel past the approval workflow (#410).
_SYSTEM_ACTIONS = frozenset({"sudo", "workflow_skip"})


def _encode_timeline_cursor(at: datetime, row_id: UUID) -> str:
    payload = json.dumps({"at": at.isoformat(), "id": str(row_id)}).encode()
    return base64.urlsafe_b64encode(payload).decode()


def _decode_timeline_cursor(cursor: str) -> tuple[datetime, UUID]:
    try:
        payload = json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
        return datetime.fromisoformat(payload["at"]), UUID(str(payload["id"]))
    except (ValueError, KeyError, TypeError, binascii.Error) as exc:
        raise errors.ValidationError(
            "Invalid cursor: not decodable",
            field_errors=[{"field": "cursor", "message": "cursor is not decodable"}],
        ) from exc


def _derive_kind(action: str, diff: dict[str, Any]) -> str:
    if action == "insert":
        return "created"
    if action == "delete":
        return "deleted"
    if action in _SYSTEM_ACTIONS:
        return "system"
    transition = diff.get("docstatus")
    if isinstance(transition, dict):
        if transition.get("old") == 0 and transition.get("new") == 1:
            return "submitted"
        if transition.get("old") == 1 and transition.get("new") == 2:
            return "cancelled"
    return "updated"


def _is_empty(value: Any) -> bool:
    return value is None or value in ("", [], {})


def _is_id(value: Any) -> bool:
    if not isinstance(value, str) or len(value) != 36:
        return False
    try:
        UUID(value)
    except ValueError:
        return False
    return True


def _change_entries(
    action: str,
    diff: dict[str, Any],
    *,
    readable: set[str],
    fields: Mapping[str, CompiledField],
) -> list[dict[str, Any]]:
    """Map one audit diff to visible ``changes`` entries.

    Inserts and deletes carry the full row (old ``None`` / new ``None``
    respectively); updates carry ``{field: {old, new}}`` pairs. ``custom``
    is expanded to its own keys. System columns stay out, and so do fields
    that were empty and still are, custom fields that stayed the same, and
    record ids that are no links: a client can show the title of a link, but
    only the id of the others.
    """

    def visible(field: str) -> bool:
        # Mirror reads: standard fields are always visible; permlevels
        # gate only the entity's own fields.
        return field in readable or field in READABLE_STANDARD_FIELDS

    def entry(field: str, old: Any, new: Any) -> dict[str, Any]:
        return {
            "field": field,
            "label": fields[field].label if field in fields else _STANDARD_LABELS.get(field, field),
            "old": old,
            "new": new,
        }

    def telling(change: dict[str, Any]) -> bool:
        old, new = change["old"], change["new"]
        # ``custom`` is one column: its diff has every custom field.
        if old == new or (_is_empty(old) and _is_empty(new)):
            return False
        field = fields.get(change["field"])
        return (field is not None and field.type == "link") or not (_is_id(old) or _is_id(new))

    def expand_custom(old: Any, new: Any) -> list[dict[str, Any]]:
        old_map = old if isinstance(old, dict) else {}
        new_map = new if isinstance(new, dict) else {}
        return [
            entry(key, old_map.get(key), new_map.get(key))
            for key in sorted(set(old_map) | set(new_map))
            if key in readable
        ]

    changes: list[dict[str, Any]] = []
    if action in ("insert", "delete"):
        old_none = action == "insert"
        for field, value in diff.items():
            if field in _SYSTEM_COLUMNS or (field != "custom" and not visible(field)):
                continue
            if field == "custom":
                expanded = expand_custom(None if old_none else value, value if old_none else None)
                changes.extend(expanded)
                continue
            changes.append(entry(field, None if old_none else value, value if old_none else None))
        return [change for change in changes if telling(change)]
    for field, transition in diff.items():
        if field in _SYSTEM_COLUMNS or (field != "custom" and not visible(field)):
            continue
        if field == "custom":
            old = transition.get("old") if isinstance(transition, dict) else None
            new = transition.get("new") if isinstance(transition, dict) else None
            changes.extend(expand_custom(old, new))
            continue
        if not isinstance(transition, dict):
            continue
        changes.append(entry(field, transition.get("old"), transition.get("new")))
    return [change for change in changes if telling(change)]


async def read_timeline(
    engine: EngineHandle,
    entity_key: str,
    document_id: UUID,
    *,
    limit: int = _TIMELINE_LIMIT_DEFAULT,
    cursor: str | None = None,
) -> dict[str, Any]:
    """Return the document's timeline page (404 when hidden, like reads)."""
    if not 1 <= limit <= _TIMELINE_LIMIT_MAX:
        raise errors.ValidationError(
            f"Invalid limit {limit}: must be between 1 and {_TIMELINE_LIMIT_MAX}",
            field_errors=[{"field": "limit", "message": "must be between 1 and 200"}],
        )
    since: tuple[datetime, UUID] | None = None
    if cursor is not None:
        since = _decode_timeline_cursor(cursor)

    _check_entity_key(entity_key)
    bundle, _ = await _read_spec(engine.tx, engine.tenant_id, entity_key)
    grants = await _bundle_for(engine, entity_key)
    await _ensure_any_grant(grants, engine=engine, entity_key=entity_key, right="read")

    # The document must be visible through tenant scope and record rules,
    # exactly as a read: hidden rows surface as 404, never as an empty list.
    clause, extra = await _record_clause(engine, grants, bundle.spec, entity_key, "read", offset=2)
    visibility = (
        f"SELECT {_shared_by(bundle.spec)} FROM {_qualified(bundle)}"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL"
    )
    params: list[Any] = [document_id, engine.tenant_id, *extra]
    if clause is not None:
        visibility += f" AND {clause}"
    shared_by = await engine.tx.connection.fetchval(visibility, *params)
    if shared_by is None:
        raise errors.NotFound(f"Unknown {entity_key} document {document_id}")

    readable = _readable_names(
        grants, engine=engine, entity_key=entity_key, spec=bundle.spec, compiled=bundle.entity
    )
    # What a share shows of the document it also shows of its history.
    shared = str(shared_by) in await shared_document_ids(engine, entity_key=entity_key)
    if shared:
        readable |= level0_field_names(bundle.entity)
    fields = {field.name: field for field in bundle.entity.fields}
    schema_table = f"{bundle.schema}.{bundle.table}"
    show_system = _ADMIN_ROLE in engine.roles

    parent_rows = await engine.tx.connection.fetch(
        "SELECT id, action, diff::text AS diff, actor, created_at"
        " FROM audit.change_log"
        " WHERE tenant_id = $1 AND entity = $2 AND document_id = $3"
        + (" AND (created_at, id) < ($4, $5)" if since is not None else "")
        + " ORDER BY created_at DESC, id DESC",
        *(
            [engine.tenant_id, schema_table, document_id]
            + ([since[0], since[1]] if since is not None else [])
        ),
    )

    # An amend creates a fresh draft: relabel its creation when the
    # lifecycle outbox holds the matching amended event.
    amended = await engine.tx.connection.fetchval(
        "SELECT 1 FROM events.outbox"
        " WHERE tenant_id = $1 AND entity_key = $2 AND document_id = $3"
        " AND event_type = $4 LIMIT 1",
        engine.tenant_id,
        entity_key,
        document_id,
        f"{entity_key}.amended",
    )

    items: list[dict[str, Any]] = []
    for row in parent_rows:
        if row["action"] in _SYSTEM_ACTIONS and not show_system:
            continue
        diff = json.loads(row["diff"]) if isinstance(row["diff"], str) else dict(row["diff"])
        kind = _derive_kind(row["action"], diff)
        if kind == "created" and amended is not None and row["action"] == "insert":
            kind = "amended"
        changes = (
            []
            if row["action"] in _SYSTEM_ACTIONS
            else _change_entries(row["action"], diff, readable=readable, fields=fields)
        )
        if kind == "updated" and not changes:
            continue  # every visible change is hidden: omit, don't show empty
        actor = row["actor"]
        items.append(
            {
                "id": str(row["id"]),
                "kind": kind,
                "action": row["action"],
                "actor": {"id": str(actor) if actor is not None else None},
                "at": row["created_at"].isoformat(),
                "changes": changes,
            }
        )

    # Child-table rows of this document, one item per child write with a
    # child marker. Gated exactly like reads: the parent's table field must
    # be readable, and each change is filtered by the child permlevels.
    for field_name, child_key in bundle.spec.child_targets.items():
        if field_name not in readable:
            continue
        child_bundle = await _child_request(engine, child_key)
        child_schema_table = f"{child_bundle.schema}.{child_bundle.table}"
        child_grants = await _bundle_for(engine, child_key)
        child_readable = _readable_names(
            child_grants,
            engine=engine,
            entity_key=child_key,
            spec=child_bundle.spec,
            compiled=child_bundle.entity,
        ) | set(CHILD_LINK_COLUMNS)
        if shared:
            child_readable |= level0_field_names(child_bundle.entity)
        child_fields = {field.name: field for field in child_bundle.entity.fields}
        child_rows = await engine.tx.connection.fetch(
            "SELECT id, action, diff::text AS diff, actor, created_at, document_id"
            " FROM audit.change_log"
            " WHERE tenant_id = $1 AND entity = $2"
            " AND (diff->>'parent_id' = $3 OR document_id IN ("
            f' SELECT id FROM "{child_bundle.schema}"."{child_bundle.table}"'
            " WHERE tenant_id = $1 AND parent_id = $4))",
            engine.tenant_id,
            child_schema_table,
            str(document_id),
            document_id,
        )
        for row in child_rows:
            created_at = row["created_at"]
            if since is not None and not ((created_at, row["id"]) < (since[0], since[1])):
                continue
            if row["action"] in _SYSTEM_ACTIONS and not show_system:
                continue
            diff = json.loads(row["diff"]) if isinstance(row["diff"], str) else dict(row["diff"])
            changes = (
                []
                if row["action"] in _SYSTEM_ACTIONS
                else [
                    change
                    for change in _change_entries(
                        row["action"], diff, readable=child_readable, fields=child_fields
                    )
                    if change["field"] not in CHILD_LINK_COLUMNS
                ]
            )
            if row["action"] == "update" and not changes:
                continue
            actor = row["actor"]
            items.append(
                {
                    "id": str(row["id"]),
                    "kind": _derive_kind(row["action"], diff),
                    "action": row["action"],
                    "actor": {"id": str(actor) if actor is not None else None},
                    "at": created_at.isoformat(),
                    "changes": changes,
                    "child": {
                        "entity": child_key,
                        "field": field_name,
                        "id": str(row["document_id"]) if row["document_id"] is not None else None,
                    },
                }
            )

    # Comments on the document (issue #35), interleaved with audit items
    # below. Deleted comments surface as tombstones without body or mentions.
    # Both sources are filtered by the same (created_at, id) keyset, so the
    # merged stream paginates exactly like a single UNION ALL query would.
    items.extend(
        await read_target_comments(
            engine, entity_key=entity_key, document_id=document_id, since=since
        )
    )

    items.sort(key=lambda item: (item["at"], item["id"]), reverse=True)
    page = items[:limit]
    # Actor display names (issue #168), additive: callers that ignore
    # ``label`` see exactly the old ``{id}`` shape. Unknown or unset
    # names stay absent so the UI falls back to "Someone".
    actor_ids: list[UUID] = []
    for item in page:
        actor = item.get("actor") or {}
        raw = actor.get("id")
        if raw is not None:
            try:
                actor_ids.append(UUID(str(raw)))
            except ValueError:
                continue
    labels_by_id = await _actor_labels(engine, actor_ids)
    for item in page:
        actor = item.get("actor") or {}
        raw = actor.get("id")
        if raw is not None and str(raw) in labels_by_id:
            name = labels_by_id[str(raw)]
            if isinstance(name, str) and name.strip() != "":
                item["actor"] = {"id": str(raw), "label": name.strip()[:200]}
    next_cursor = (
        _encode_timeline_cursor(datetime.fromisoformat(page[-1]["at"]), UUID(page[-1]["id"]))
        if len(items) > limit and page
        else None
    )
    return {"items": page, "next_cursor": next_cursor}
