"""Bulk create and update (``ARCHITECTURE.md`` §12).

``POST /api/v1/resource/{entity}/bulk`` runs up to 200 writes through the
same single-document path (``create_document`` / ``patch_document``), so
validation, permissions, record rules, hooks, naming, audit and outbox
behave exactly like the single endpoints. Larger sets belong to the
import/export job tickets: the cap rejects them with a message saying so.

``?atomic=true`` (default) runs all-or-nothing in the request
transaction; ``?atomic=false`` isolates each item in a savepoint and
returns per-item results, with failures reported in the same
``{type, title, errors}`` shape the single endpoints use, plus the item
index. Optimistic locking (``version``) applies to updates item by item.
Creates take the locks of all items before the first one
(:mod:`erp_api.resource.batch_locks`).
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from erp_core import errors
from erp_core.engine import EngineHandle
from erp_core.metadata.compiler import get_compiled_entity

from erp_api.resource.batch_locks import lock_new_documents
from erp_api.resource.common import _check_entity_key
from erp_api.resource.write import create_document, patch_document
from erp_api.text_input import refuse_unstorable_value

#: Hard cap per bulk request; larger sets belong to the import/export jobs.
BULK_MAX_ITEMS = 200

_BULK_MODES = ("create", "update")


def _error_status(exc: errors.DomainError) -> tuple[int, str]:
    """Map a per-item failure onto the status/type the routes use."""
    if isinstance(exc, errors.ValidationError):
        return 400, "validation_error"
    if isinstance(exc, errors.PermissionDenied):
        return 403, "forbidden"
    if isinstance(exc, errors.NotFound):
        return 404, "not_found"
    if isinstance(exc, errors.ConflictError):
        return 409, "conflict"
    raise exc


def _error_body(index: int, exc: errors.DomainError) -> dict[str, Any]:
    status, kind = _error_status(exc)
    body: dict[str, Any] = {"index": index, "status": status, "type": kind, "title": str(exc)}
    if isinstance(exc, (errors.ValidationError, errors.ConflictError)) and exc.field_errors:
        body["errors"] = exc.field_errors
    if isinstance(exc, errors.ConflictError) and exc.details:
        body["details"] = exc.details
    return body


def _update_id(entity_key: str, index: int, item: dict[str, Any]) -> tuple[UUID, dict[str, Any]]:
    """Split an update item into its document id and the patch body."""
    raw_id = item.get("id")
    if not isinstance(raw_id, str) or not raw_id:
        raise errors.ValidationError(
            f"Invalid {entity_key} bulk item {index}: update items need an 'id'",
            field_errors=[{"field": "id", "message": "this field is required"}],
        )
    try:
        wanted = UUID(raw_id)
    except ValueError as exc:
        raise errors.NotFound(f"Unknown {entity_key} document {raw_id!r}") from exc
    body = {key: value for key, value in item.items() if key != "id"}
    return wanted, body


async def bulk_write(
    engine: EngineHandle,
    entity_key: str,
    mode: str,
    items: list[dict[str, Any]],
    *,
    atomic: bool = True,
) -> tuple[int, dict[str, Any]]:
    """Run the bulk request; return ``(status, body)`` for the route.

    ``mode`` is ``"create"`` or ``"update"``. With ``atomic`` every item
    shares the request transaction (an item failure rolls all of them
    back); otherwise each item runs in its own savepoint and failures are
    collected per item. Non-domain errors always propagate and roll the
    whole request back.
    """
    _check_entity_key(entity_key)
    # Unknown entities fail identically in both modes (and for empty item
    # lists): the single endpoints 404 unknown entities, so bulk does too.
    await get_compiled_entity(engine.tx, tenant_id=engine.tenant_id, entity_key=entity_key)
    if mode not in _BULK_MODES:
        raise errors.ValidationError(
            f"Invalid {entity_key} bulk mode {mode!r}: expected 'create' or 'update'",
            field_errors=[{"field": "mode", "message": "expected 'create' or 'update'"}],
        )
    if len(items) > BULK_MAX_ITEMS:
        raise errors.ValidationError(
            f"Bulk {entity_key} limited to {BULK_MAX_ITEMS} items per request;"
            f" got {len(items)}: split the set or use an import/export job for large sets",
            field_errors=[
                {
                    "field": "items",
                    "message": (
                        f"at most {BULK_MAX_ITEMS} items per request;"
                        " large sets belong to the import/export jobs"
                    ),
                }
            ],
        )
    if mode == "create":
        await lock_new_documents(
            engine, entity_key, [item for item in items if isinstance(item, dict)]
        )
    if atomic:
        documents = [
            await _apply_item(engine, entity_key, mode, index, item)
            for index, item in enumerate(items)
        ]
        return (201 if mode == "create" else 200), {"items": documents}

    stored: list[dict[str, Any] | None] = []
    failures: list[dict[str, Any]] = []
    for index, item in enumerate(items):
        try:
            async with engine.tx.connection.transaction():
                stored.append(await _apply_item(engine, entity_key, mode, index, item))
        except errors.DomainError as exc:
            stored.append(None)
            failures.append(_error_body(index, exc))
    body: dict[str, Any] = {"items": stored}
    if not failures:
        return (201 if mode == "create" else 200), body
    # 207 (Multi-Status): some items stored, some failed; per-item detail
    # lives in ``errors`` with the index of each failed item.
    body["errors"] = failures
    return 207, body


async def _apply_item(
    engine: EngineHandle, entity_key: str, mode: str, index: int, item: dict[str, Any]
) -> dict[str, Any]:
    """Run one item through the single-document write path."""
    if not isinstance(item, dict):
        raise errors.ValidationError(
            f"Invalid {entity_key} bulk item {index}: expected an object",
            field_errors=[{"field": str(index), "message": "expected an object"}],
        )
    refuse_unstorable_value(item)
    if mode == "create":
        if "id" in item:
            raise errors.ValidationError(
                f"Invalid {entity_key} bulk item {index}: create items must not carry an 'id'",
                field_errors=[{"field": "id", "message": "create items must not carry an 'id'"}],
            )
        return await create_document(engine, entity_key, item)
    wanted, body = _update_id(entity_key, index, item)
    return await patch_document(engine, entity_key, wanted, body)
