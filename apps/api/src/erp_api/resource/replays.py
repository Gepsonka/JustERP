"""Whether a stored answer may still be given (issue #536).

A repeated request gets the answer that its ``Idempotency-Key`` stored
(:mod:`erp_api.idempotency`). Since then the caller may have lost the right to
read the record type, a limit may hide the record, or a field may have moved
above the caller's level. So a stored answer passes the checks of a read before
it leaves: 403 without the right to read, 404 for a record that a read would not
find now, and no field that a read would leave out. Such a refusal says that the
request went through (``details.went_through``) and nothing else: whoever made it
may know that, and must not take it for undone (issue #538).

The stored answer itself stays. Without it the same request would run again and
make a second record.

An answer also names the records it holds (:func:`records_in`), and an
anonymization empties the answers that hold one of its records (issue #550,
:mod:`erp_core.kernel.stored_answers`). A repeated request then gets a 410 that
names the records (:func:`require_kept`).
"""

from __future__ import annotations

from collections.abc import Collection, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import replace
from typing import Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.engine import EngineHandle
from erp_core.kernel.stored_answers import ANY_RECORD, record_name

from erp_api.idempotency import StoredReplay
from erp_api.resource.children import _child_request, _readable_row_names
from erp_api.resource.compiled import (
    CompiledRequest,
    _bundle_for,
    _ensure_any_grant,
    _qualified,
    _read_spec,
    _readable_names,
    _record_clause,
    _strip_unreadable,
    level0_field_names,
    shared_document_ids,
)

#: Names a comment in a stored answer.
COMMENT_ENTITY: Final = "core.Comment"


@contextmanager
def saying_it_went_through() -> Iterator[None]:
    """A refusal to show a stored answer tells that there is one, and nothing about its records."""
    try:
        yield
    except (errors.NotFound, errors.PermissionDenied) as refusal:
        told = type(refusal)(
            "This went through the first time and was not done again,"
            " but you can no longer open the record.",
            code="went_through_out_of_sight",
        )
        told.details["went_through"] = True
        raise told from None


async def require_readable_documents(
    engine: EngineHandle, entity_key: str, document_ids: Collection[UUID]
) -> CompiledRequest:
    """403 without the right to read the type, 404 unless every document is visible."""
    bundle, _ = await _read_spec(engine.tx, engine.tenant_id, entity_key)
    grants = await _bundle_for(engine, entity_key)
    await _ensure_any_grant(grants, engine=engine, entity_key=entity_key, right="read")
    clause, extra = await _record_clause(engine, grants, bundle.spec, entity_key, "read", offset=2)
    query = (
        f"SELECT id FROM {_qualified(bundle)}"  # noqa: S608 - checked identifiers
        " WHERE id = ANY($1::uuid[]) AND tenant_id = $2 AND deleted_at IS NULL"
    )
    if clause is not None:
        query += f" AND {clause}"
    rows = await engine.tx.connection.fetch(query, list(document_ids), engine.tenant_id, *extra)
    visible = {row["id"] for row in rows}
    for document_id in document_ids:
        if document_id not in visible:
            raise errors.NotFound(
                f"Unknown {entity_key} document {document_id}",
                code="not_found",
                params={"entity": entity_key},
            )
    return bundle


def records_in(entities: str | Mapping[str, str], body: dict[str, Any]) -> list[str]:
    """The names of the records in an answer, to store beside it; what the request made is first.

    ``entities`` is the type of the document or of the items of a bulk, or, for
    an answer that holds one record under each of several names, their types. The
    messages about failed items of a bulk may quote any record.
    """
    if not isinstance(entities, str):
        parts = [(entity_key, body[name]) for name, entity_key in entities.items()]
        return [name for entity_key, part in parts if part for name in records_in(entity_key, part)]
    names = [record_name(entities, document["id"]) for document in _documents(body)]
    if _is_bulk(body) and body.get("errors"):
        names.append(ANY_RECORD)
    return names


async def require_kept(engine: EngineHandle, replay: StoredReplay) -> None:
    """410 with the records it held, if the answer was emptied; the checks of a read come first."""
    if replay.kept:
        return
    held: dict[str, list[str]] = {}
    for name in replay.records:
        if name != ANY_RECORD:
            entity_key, _, record_id = name.partition(":")
            held.setdefault(entity_key, []).append(record_id)
    # A comment is no record to go to; its document is named beside it.
    held.pop(COMMENT_ENTITY, None)
    with saying_it_went_through():
        for entity_key, ids in held.items():
            await require_readable_documents(engine, entity_key, [UUID(item) for item in ids])
    raise errors.AnswerGone(
        "This request went through the first time and was not carried out again."
        " Its answer is no longer kept.",
        records=[{"entity": entity, "id": item} for entity, ids in held.items() for item in ids],
    )


async def readable_replay(
    engine: EngineHandle, entity_key: str, replay: StoredReplay
) -> StoredReplay:
    """The stored answer of a write to one entity, as far as a read would show it."""
    await require_kept(engine, replay)
    documents = list(_documents(replay.body))
    with saying_it_went_through():
        bundle = await require_readable_documents(
            engine, entity_key, [UUID(str(document["id"])) for document in documents]
        )
    shown = {str(document["id"]): await _shown(engine, bundle, document) for document in documents}
    if not _is_bulk(replay.body):
        return replace(replay, body=shown[str(replay.body["id"])])
    items = [item and shown[str(item["id"])] for item in replay.body["items"]]
    return replace(replay, body={**replay.body, "items": items})


async def readable_answer(
    engine: EngineHandle, records: str | Mapping[str, str], replay: StoredReplay
) -> StoredReplay:
    """The stored answer of a module's route, as far as reads of its records would show it.

    ``records`` is what the route declared (``erp_core.sdk.http.repeat_safe``).
    """
    await require_kept(engine, replay)
    if isinstance(records, str):
        return await readable_replay(engine, records, replay)
    body = dict(replay.body)
    for name, entity_key in records.items():
        if body[name] is not None:
            record = replace(replay, body=body[name])
            body[name] = (await readable_replay(engine, entity_key, record)).body
    return replace(replay, body=body)


def _is_bulk(body: dict[str, Any]) -> bool:
    # A document always has an id; the answer of a bulk never has.
    return "id" not in body


def _documents(body: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """The documents of an answer; a failed item of a bulk has none."""
    if _is_bulk(body):
        yield from (item for item in body["items"] if item is not None)
    else:
        yield body


async def _shown(
    engine: EngineHandle, bundle: CompiledRequest, document: dict[str, Any]
) -> dict[str, Any]:
    """The document without the fields that are above the caller's level now."""
    entity_key = bundle.entity.key
    grants = await _bundle_for(engine, entity_key)
    readable = _readable_names(
        grants, engine=engine, entity_key=entity_key, spec=bundle.spec, compiled=bundle.entity
    )
    shared = str(document["id"]) in await shared_document_ids(engine, entity_key=entity_key)
    if shared:
        readable |= level0_field_names(bundle.entity)
    shown = _strip_unreadable(document, readable=readable)
    for field_name, child_key in bundle.spec.child_targets.items():
        if field_name in shown:
            child = await _child_request(engine, child_key)
            names = await _readable_row_names(engine, child, shared=shared)
            rows = shown[field_name]
            shown[field_name] = [_strip_unreadable(row, readable=names) for row in rows]
    return shown
