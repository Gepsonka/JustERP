"""Read one, search and keyset-paginated list (filter DSL, §12)."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any, cast
from uuid import UUID

from erp_core import errors
from erp_core.cursors import cursor_error, cursor_value, decode_cursor, encode_cursor
from erp_core.data.pages import page_sql
from erp_core.engine import EngineHandle
from erp_core.filters import (
    FieldType,
    coerce_value,
    compile_to_sql,
    tree_member_select,
)
from erp_core.permissions import PermissionBundle, share_allows

from erp_api.models import READABLE_STANDARD_FIELDS, WriteSpec
from erp_api.resource.attachments import attach_attachment_fields
from erp_api.resource.children import _attach_child_tables, _count_child_rows
from erp_api.resource.common import (
    _IDENTIFIER,
    _LIST_LIMIT_MAX,
    _SEARCH_LIMIT_MAX,
    _SEARCH_QUERY_MAX,
    CHILD_LINK_COLUMNS,
    _check_identifier,
    _offset_placeholders,
    _parse_json_object,
    _row_to_document,
)
from erp_api.resource.compiled import (
    CompiledRequest,
    _bundle_for,
    _ensure_any_grant,
    _qualified,
    _read_spec,
    _readable_names,
    _record_clause,
    _shared_by,
    _strip_unreadable,
    action_allowed,
    level0_field_names,
    read_only_names,
    shared_document_ids,
    writable_names,
)
from erp_api.resource.filters import _compile_list_filter, _resolve_sort
from erp_api.resource.parts import list_parts

logger = logging.getLogger(__name__)


def _known_field_names(spec: WriteSpec) -> dict[str, None]:
    """Field names ``?fields`` accepts (issues #104, #274).

    Writable fields plus every readable stored or virtual field: read-only
    columns and custom payloads, child tables and attachments. ``computed``
    names stay unknown — they have no storage and nothing serves them yet
    — as do standard columns the API never returns (``custom`` blobs,
    ``deleted_at``).
    """
    known = {
        **dict.fromkeys(READABLE_STANDARD_FIELDS),
        **dict.fromkeys(spec.writable),
        **dict.fromkeys(spec.column_fields),
        **dict.fromkeys(spec.custom_fields),
        **dict.fromkeys(spec.child_targets),
        **dict.fromkeys(spec.attachment_fields),
    }
    if spec.is_child:
        known.update(dict.fromkeys(CHILD_LINK_COLUMNS))
    known.pop("custom", None)
    known.pop("deleted_at", None)
    return known


def _apply_get_field_selection(
    document: dict[str, Any], spec: Any, *, fields: str | None
) -> dict[str, Any]:
    """Project one document onto ``?fields=a,b`` (issue #104, slice 1).

    Mirrors the list endpoint: unknown names are a 400, unreadable fields
    are silently absent (the document was already stripped to the caller's
    grants), and ``id`` plus ``version`` are always kept (the ETag and the
    next optimistic-locking write need the version). ``None`` returns the
    document as is, so existing callers see no behavior change.
    """
    if fields is None:
        return document
    known = _known_field_names(spec)
    wanted = [name.strip() for name in fields.split(",") if name.strip()]
    unknown = sorted(name for name in wanted if name not in known)
    if unknown:
        raise errors.ValidationError(
            f"Invalid fields {unknown[0]!r}: unknown field",
            field_errors=[
                {"field": name, "message": f"unknown field {name!r}"} for name in unknown
            ],
        )
    keep = {"id", "version", *(name for name in wanted if name not in ("id", "version"))}
    return {key: value for key, value in document.items() if key in keep}


async def read_document(
    engine: EngineHandle,
    entity_key: str,
    document_id: UUID,
    *,
    fields: str | None = None,
) -> dict[str, Any]:
    """Load one document; 403 without any read grant, 404 when hidden."""
    bundle, [document], readable = await _read_without_rows(engine, entity_key, [document_id])
    await _attach_rows_and_files(engine, bundle, [document], readable)
    return _apply_get_field_selection(document, bundle.spec, fields=fields)


#: How many documents, and about how many of their rows, are in memory at once
#: while many are read. A document with more rows than that comes alone.
DOCUMENTS_PER_PAGE = 200
ROWS_PER_PAGE = 20_000


async def read_documents(
    engine: EngineHandle,
    entity_key: str,
    document_ids: Sequence[UUID],
    *,
    max_rows: int | None = None,
) -> AsyncIterator[list[dict[str, Any]]]:
    """Load documents with their table rows page by page, in the order asked for.

    A page takes a few queries, however many documents it has. The first one
    the caller may not read raises what reading it alone would (403 without any
    read grant, 404 when hidden). More than ``max_rows`` table rows in all are a
    ``ValidationError`` with the code ``too_many_rows``. The rows of a page are
    counted for that before any of them is read.
    """
    # Documents carry their ids as text, and modules pass them on like that.
    wanted = list(dict.fromkeys(UUID(str(item)) for item in document_ids))
    total = 0
    for start in range(0, len(wanted), DOCUMENTS_PER_PAGE):
        bundle, documents, readable = await _read_without_rows(
            engine, entity_key, wanted[start : start + DOCUMENTS_PER_PAGE]
        )
        counts = await _count_child_rows(engine, bundle, list(readable), readable=readable)
        total += counts.total()
        if max_rows is not None and total > max_rows:
            raise errors.ValidationError(
                f"These {entity_key} documents have more than {max_rows} rows",
                code="too_many_rows",
            )
        page: list[dict[str, Any]] = []
        for part in _cut_by_rows(documents, counts):
            if page:
                # The page before took its time: these may be changed or gone.
                ids = [UUID(document["id"]) for document in part]
                bundle, page, readable = await _read_without_rows(engine, entity_key, ids)
            else:
                page = part
            await _attach_rows_and_files(engine, bundle, page, readable)
            yield page


def _cut_by_rows(
    documents: Sequence[dict[str, Any]], counts: Mapping[str, int]
) -> Iterator[list[dict[str, Any]]]:
    page: list[dict[str, Any]] = []
    rows = 0
    for document in documents:
        more = counts[str(document["id"])]
        if page and rows + more > ROWS_PER_PAGE:
            yield page
            page, rows = [], 0
        page.append(document)
        rows += more
    if page:
        yield page


async def _attach_rows_and_files(
    engine: EngineHandle,
    bundle: CompiledRequest,
    documents: Sequence[dict[str, Any]],
    readable: Mapping[str, set[str]],
) -> None:
    await _attach_child_tables(engine, bundle, documents, readable=readable)
    # Virtual attachment/image values (§20): id lists and single ids.
    await attach_attachment_fields(engine, bundle, documents, readable=readable)


async def _read_without_rows(
    engine: EngineHandle, entity_key: str, document_ids: Sequence[UUID]
) -> tuple[CompiledRequest, list[dict[str, Any]], dict[str, set[str]]]:
    """The documents without their tables and files, and what the caller reads of each by id."""
    wanted = [UUID(str(item)) for item in document_ids]
    bundle, select_list = await _read_spec(engine.tx, engine.tenant_id, entity_key)
    grants = await _bundle_for(engine, entity_key)
    await _ensure_any_grant(grants, engine=engine, entity_key=entity_key, right="read")
    clause, extra = await _record_clause(engine, grants, bundle.spec, entity_key, "read", offset=2)
    query = (
        f"SELECT {select_list} FROM {_qualified(bundle)}"
        " WHERE id = ANY($1::uuid[]) AND tenant_id = $2 AND deleted_at IS NULL"
    )
    if clause is not None:
        query += f" AND {clause}"
    rows = {
        row["id"]: row
        for row in await engine.tx.connection.fetch(query, wanted, engine.tenant_id, *extra)
    }
    hidden = next((item for item in wanted if item not in rows), None)
    if hidden is not None:
        # Whoever reads by shares alone has no grant on this one at all.
        await _ensure_any_grant(
            grants, engine=engine, entity_key=entity_key, right="read", document_id=hidden
        )
        raise errors.NotFound(
            f"Unknown {entity_key} document {hidden}",
            code="not_found",
            params={"entity": entity_key},
        )
    by_role = _readable_names(
        grants, engine=engine, entity_key=entity_key, spec=bundle.spec, compiled=bundle.entity
    )
    if bundle.spec.is_child:
        by_role |= set(CHILD_LINK_COLUMNS)
    by_share = by_role | level0_field_names(bundle.entity)
    shared_ids = await shared_document_ids(engine, entity_key=entity_key)
    readable: dict[str, set[str]] = {}
    documents = []
    for item in wanted:
        row = rows[item]
        names = by_share if str(row[_shared_by(bundle.spec)]) in shared_ids else by_role
        readable[str(item)] = names
        documents.append(_strip_unreadable(_row_to_document(row, bundle.spec), readable=names))
    return bundle, documents, readable


def _escape_like(value: str) -> str:
    r"""Escape ``%``, ``_`` and ``\\`` for an ``ILIKE ... ESCAPE '\\'`` match."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


async def search_documents(
    engine: EngineHandle,
    entity_key: str,
    *,
    q: str | None,
    limit: int,
    filters: str | None = None,
) -> dict[str, Any]:
    """Autocomplete search over an entity's ``search_fields`` (§12).

    Returns only ``id``/``name`` plus the entity's readable ``search_fields``
    and title field, ranked by name. Tenant scope, the soft-delete guard,
    record rules and permlevels apply exactly as in reads and lists; an
    optional ``filters`` DSL (including ``descendant_of``) narrows the
    candidates before matching.
    """
    if not 1 <= limit <= _SEARCH_LIMIT_MAX:
        raise errors.ValidationError(
            f"Invalid limit {limit}: must be between 1 and {_SEARCH_LIMIT_MAX}",
            field_errors=[{"field": "limit", "message": "must be between 1 and 50"}],
        )
    bundle, _ = await _read_spec(engine.tx, engine.tenant_id, entity_key)
    spec = bundle.spec
    compiled = bundle.entity
    grants = await _bundle_for(engine, entity_key)
    await _ensure_any_grant(grants, engine=engine, entity_key=entity_key, right="read")
    query = (q or "").strip()
    if not query:
        return {"items": []}
    if len(query) > _SEARCH_QUERY_MAX:
        raise errors.ValidationError(
            "Invalid q: search text is too long (at most 200 characters)",
            field_errors=[{"field": "q", "message": "search text is too long"}],
        )
    coerce_value(query, "text", name="q")
    readable = _readable_names(
        grants, engine=engine, entity_key=entity_key, spec=spec, compiled=compiled
    )
    # Slice-1 approximation: search matches at SQL level, so per-row field
    # scoping is infeasible; any read share on the entity opens the base
    # (level-0) fields for matching. Row visibility stays fully enforced
    # by the record clause above.
    if await shared_document_ids(engine, entity_key=entity_key):
        readable |= level0_field_names(compiled)
    wanted: list[str] = []
    candidates = [compiled.title_field or "", *compiled.search_fields]
    for candidate in (*candidates, "name"):
        if not candidate or candidate in wanted:
            continue
        if candidate not in READABLE_STANDARD_FIELDS and candidate not in readable:
            continue
        if _IDENTIFIER.match(candidate) is None:
            logger.warning("Search skips non-identifier field %r on %s", candidate, entity_key)
            continue
        if (
            candidate not in READABLE_STANDARD_FIELDS
            and candidate not in spec.column_fields
            and candidate not in spec.custom_fields
        ):
            logger.warning("Search skips unknown field %r on %s", candidate, entity_key)
            continue
        wanted.append(candidate)
    matchers: list[str] = []
    params: list[Any] = [engine.tenant_id]
    escaped = _escape_like(query)
    for candidate in wanted:
        params.append(escaped)
        placeholder = f"${len(params)}"
        if candidate not in READABLE_STANDARD_FIELDS and candidate not in spec.selectable:
            key = _check_identifier("custom_key", candidate)
            matchers.append(f"(custom ->> '{key}') ILIKE '%' || {placeholder} || '%' ESCAPE '\\'")
        else:
            column = _check_identifier("column", candidate)
            matchers.append(
                f"CAST(\"{column}\" AS TEXT) ILIKE '%' || {placeholder} || '%' ESCAPE '\\'"
            )
    select_names = [
        "id",
        "name",
        "custom",
        *(
            name
            for name in wanted
            if name not in ("id", "name", "custom") and name in spec.column_fields
        ),
    ]
    select_list = ", ".join(f'"{_check_identifier("column", name)}"' for name in select_names)
    clauses = ["tenant_id = $1", "deleted_at IS NULL", f"({' OR '.join(matchers)}) "]
    filter_sql, filter_params = await _compile_list_filter(
        engine, bundle=bundle, grants=grants, filters=filters
    )
    if filter_sql is not None:
        clauses.append(f"({_offset_placeholders(filter_sql, len(params))})")
        params.extend(filter_params)
    record_clause, record_params = await _record_clause(
        engine, grants, spec, entity_key, "read", offset=len(params)
    )
    if record_clause is not None:
        params.extend(record_params)
        clauses.append(record_clause)
    params.append(limit)
    limit_pos = len(params)
    rows = await engine.tx.connection.fetch(
        f"SELECT {select_list} FROM {_qualified(bundle)}"
        f" WHERE {' AND '.join(clauses)}"
        f' ORDER BY "name" ASC, "id" ASC LIMIT ${limit_pos}',
        *params,
    )
    items = []
    for row in rows:
        document = _row_to_document(row, spec)
        item = {"id": document["id"], "name": document.get("name")}
        for name in wanted:
            if name not in ("id", "name") and name in document:
                item[name] = document[name]
        items.append(item)
    return {"items": items}


def _cursor_json(value: Any) -> Any:
    if isinstance(value, UUID | datetime | date | time | Decimal):
        return str(value)
    return value


def _encode_cursor(column: str, direction: str, value: Any, document_id: UUID) -> str:
    return encode_cursor(
        {"f": column, "d": direction, "v": _cursor_json(value), "i": str(document_id)}
    )


def _decode_cursor(
    raw: str, *, column: str, direction: str, fieldtype: FieldType
) -> tuple[Any, UUID]:
    payload = decode_cursor(raw)
    if payload.get("f") != column or payload.get("d") != direction or "v" not in payload:
        raise cursor_error("cursor does not match this list (sort field or direction changed)")
    value = payload["v"]
    return (
        None if value is None else cursor_value(value, fieldtype),
        cast("UUID", cursor_value(payload.get("i"), "uuid")),
    )


async def list_documents(
    engine: EngineHandle,
    entity_key: str,
    *,
    filters: str | None,
    fields: str | None,
    order_by: str | None,
    limit: int,
    cursor: str | None,
    max_limit: int = _LIST_LIMIT_MAX,
) -> dict[str, Any]:
    """List documents with filter DSL and keyset pagination (§12).

    Pages are read one after the other: a document that is edited in between
    can change its place and be missed. Who needs all of them as they are at
    one moment raises ``max_limit`` and reads them in one statement.
    """
    if not 1 <= limit <= max_limit:
        raise errors.ValidationError(
            f"Invalid limit {limit}: must be between 1 and {max_limit}",
            field_errors=[{"field": "limit", "message": f"must be between 1 and {max_limit}"}],
        )
    bundle, _ = await _read_spec(engine.tx, engine.tenant_id, entity_key)
    spec = bundle.spec
    grants = await _bundle_for(engine, entity_key)
    await _ensure_any_grant(grants, engine=engine, entity_key=entity_key, right="read")
    sort = await _resolve_sort(engine, bundle=bundle, grants=grants, order_by=order_by)

    readable = _known_field_names(spec)
    if fields is not None:
        wanted = [name.strip() for name in fields.split(",") if name.strip()]
        unknown = sorted(name for name in wanted if name not in readable)
        if unknown:
            raise errors.ValidationError(
                f"Invalid fields {unknown[0]!r}: unknown field",
                field_errors=[
                    {"field": name, "message": f"unknown field {name!r}"} for name in unknown
                ],
            )
        selected = ["id", *(name for name in wanted if name != "id")]
    else:
        selected = list(readable)
    # Only physical columns are selected; custom fields ride along in the
    # `custom` JSONB column and are projected after the read.
    column_field_names = set(spec.column_fields)
    select_names = [
        "custom",
        *(
            name
            for name in selected
            if name != "custom"
            and (
                name in READABLE_STANDARD_FIELDS
                or name in column_field_names
                or (spec.is_child and name in CHILD_LINK_COLUMNS)
            )
        ),
    ]
    # The cursor needs the sort value of the page's last row, also when the
    # caller did not ask for that column; the projection below drops it.
    if sort.column is not None and sort.column not in select_names:
        select_names.append(sort.column)
    if _shared_by(spec) not in select_names:
        select_names.append(_shared_by(spec))
    select_list = ", ".join(f'"{_check_identifier("column", name)}"' for name in select_names)

    params: list[Any] = [engine.tenant_id]
    clauses = ["tenant_id = $1", "deleted_at IS NULL"]
    filter_sql, filter_params = await _compile_list_filter(
        engine, bundle=bundle, grants=grants, filters=filters
    )
    reached = await list_parts(
        engine,
        bundle=bundle,
        grants=grants,
        sort=sort,
        filter_node=None if filters is None else _parse_json_object(filters, what="filters"),
        limit=limit,
        params=params,
    )
    if filter_sql is not None and not reached.filtered:
        clauses.append(f"({_offset_placeholders(filter_sql, len(params))})")
        params.extend(filter_params)
    if sort.is_dot:
        select_list += f', ({_offset_placeholders(sort.expr_sql, len(params))}) AS "__sort"'
        params.extend(sort.expr_params)
    parts = sort.parts()
    if cursor is not None:
        last_value, last_id = _decode_cursor(
            cursor, column=sort.key, direction=sort.direction, fieldtype=sort.fieldtype
        )
        # A cursor's number may be larger than the column's type can hold.
        value_cast = "::bigint" if sort.fieldtype == "int" else ""
        if sort.is_dot:
            dot_base = len(params)
            dot_width = len(sort.expr_params)
            if last_value is None:
                params.extend(sort.expr_params)
                params.append(last_id)
                id_pos = len(params)
                first = _offset_placeholders(sort.expr_sql, dot_base)
                clauses.append(f'({first} IS NULL AND "id" > ${id_pos})')
            else:
                params.extend(sort.expr_params)
                params.append(last_value)
                value_sql = f"${len(params)}{value_cast}"
                params.extend(sort.expr_params)
                params.extend(sort.expr_params)
                params.append(last_id)
                id_pos = len(params)
                first = _offset_placeholders(sort.expr_sql, dot_base)
                second = _offset_placeholders(sort.expr_sql, dot_base + dot_width + 1)
                third = _offset_placeholders(sort.expr_sql, dot_base + 2 * dot_width + 1)
                comparator = ">" if sort.direction == "asc" else "<"
                clauses.append(
                    f"({first} {comparator} {value_sql} OR {second} IS NULL"
                    f' OR ({third} = {value_sql} AND "id" > ${id_pos}))'
                )
        else:
            if last_value is not None:  # Postgres refuses a parameter no condition uses
                params.append(last_value)
            value_sql = f"${len(params)}{value_cast}"
            params.append(last_id)
            id_pos = len(params)
            quoted = f'"{sort.column}"'
            if sort.filled_first:
                parts = sort.parts((None if last_value is None else value_sql, f"${id_pos}"))
            elif last_value is None:
                clauses.append(f'({quoted} IS NULL AND "id" > ${id_pos})')
            elif not sort.nullable:
                # The first condition alone lets the index start at the cursor.
                comparator = ">" if sort.direction == "asc" else "<"
                clauses.append(
                    f"{quoted} {comparator}= {value_sql}"
                    f' AND ({quoted} {comparator} {value_sql} OR "id" > ${id_pos})'
                )
            elif sort.direction == "asc":
                clauses.append(
                    f"({quoted} > {value_sql} OR {quoted} IS NULL"
                    f' OR ({quoted} = {value_sql} AND "id" > ${id_pos}))'
                )
            else:
                clauses.append(
                    f"({quoted} < {value_sql} OR {quoted} IS NULL"
                    f' OR ({quoted} = {value_sql} AND "id" > ${id_pos}))'
                )
    if any(part.each is not None for part in reached.parts):
        # Postgres expects a hundred values and would compile the statement for them,
        # which takes longer than all the rest.
        await engine.tx.connection.execute("SET LOCAL jit = off")
    params.append(limit + 1)
    limit_pos = len(params)
    order_clause = _offset_placeholders(sort.order_sql, len(params))
    params.extend(sort.expr_params)
    rows = await engine.tx.connection.fetch(
        page_sql(
            columns=select_list,
            source=_qualified(bundle),
            name=bundle.table_name,
            where=clauses,
            reached=reached,
            parts=parts,
            order_sql=order_clause,
            limit=f"${limit_pos}",
        ),
        *params,
    )
    overflow = len(rows) > limit
    page = rows[:limit]
    readable_names = _readable_names(
        grants, engine=engine, entity_key=entity_key, spec=spec, compiled=bundle.entity
    )
    if spec.is_child:
        readable_names |= set(CHILD_LINK_COLUMNS)
    shared_ids = await shared_document_ids(engine, entity_key=entity_key)
    shared_names = level0_field_names(bundle.entity) if shared_ids else set()
    items = [
        _strip_unreadable(
            _row_to_document(row, spec),
            readable=(
                readable_names | shared_names
                if str(row[_shared_by(spec)]) in shared_ids
                else readable_names
            ),
        )
        for row in page
    ]
    if fields is not None:
        keep = set(selected)
        items = [{k: v for k, v in item.items() if k in keep} for item in items]
    next_cursor = (
        _encode_cursor(
            sort.key,
            sort.direction,
            page[-1]["__sort" if sort.is_dot else sort.column or sort.key],
            page[-1]["id"],
        )
        if overflow and page
        else None
    )
    return {"items": items, "next_cursor": next_cursor}


async def _require_tree_bundle(
    engine: EngineHandle, entity_key: str
) -> tuple[CompiledRequest, PermissionBundle]:
    """Load the compiled bundle for a tree endpoint (issue #263).

    Unknown entities are 404 (via ``_read_spec``); non-tree entities are
    a 400 naming the entity; callers without any read grant are 403.
    Returns the bundle with its read grants for the endpoint to reuse.
    """
    bundle, _ = await _read_spec(engine.tx, engine.tenant_id, entity_key)
    if bundle.entity.tree is None:
        raise errors.ValidationError(
            f"Unknown tree entity {entity_key!r}: children and ancestors"
            " are only available on entities declaring 'tree'",
            field_errors=[{"field": "entity", "message": "entity is not a tree"}],
        )
    grants = await _bundle_for(engine, entity_key)
    await _ensure_any_grant(grants, engine=engine, entity_key=entity_key, right="read")
    return bundle, grants


async def _require_visible_document(
    engine: EngineHandle,
    bundle: CompiledRequest,
    grants: PermissionBundle,
    entity_key: str,
    document_id: UUID,
) -> None:
    """404 unless the document is visible to the caller (read path parity).

    Mirrors :func:`read_document`'s gate: the row must exist in the
    caller's tenant, be live, and pass the record rules (a share opens
    its document the same way). Missing, deleted, foreign or hidden
    rows are all 404, never a leak.
    """
    clause, extra = await _record_clause(engine, grants, bundle.spec, entity_key, "read", offset=2)
    query = (
        f"SELECT 1 FROM {_qualified(bundle)}"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL"
    )
    params: list[Any] = [document_id, engine.tenant_id, *extra]
    if clause is not None:
        query += f" AND {clause}"
    row = await engine.tx.connection.fetchrow(query, *params)
    if row is None:
        raise errors.NotFound(
            f"Unknown {entity_key} document {document_id}",
            code="not_found",
            params={"entity": entity_key},
        )


@dataclass(frozen=True, slots=True)
class DocumentAccess:
    """What the caller may do with one document they can read (issue #538)."""

    write: bool
    read_only_fields: list[str]


async def document_rights(
    engine: EngineHandle, entity_key: str, document_id: UUID
) -> DocumentAccess:
    """The caller's rights on one document, as its PATCH goes by them.

    The rights in the entity metadata are those of the caller's roles. A share
    can add to them on one document, and a record rule can take from them.
    """
    bundle, _ = await _read_spec(engine.tx, engine.tenant_id, entity_key)
    grants = await _bundle_for(engine, entity_key)
    await _ensure_any_grant(
        grants, engine=engine, entity_key=entity_key, right="read", document_id=document_id
    )
    await _require_visible_document(engine, bundle, grants, entity_key, document_id)
    readable = _readable_names(
        grants, engine=engine, entity_key=entity_key, spec=bundle.spec, compiled=bundle.entity
    )
    shared_for_reading, shared_for_writing = [
        await share_allows(
            engine.permissions,
            engine.tx.connection,
            tenant_id=engine.tenant_id,
            user_id=engine.user_id,
            entity_key=entity_key,
            right=right,
            document_id=document_id,
        )
        for right in ("read", "write")
    ]
    if shared_for_reading:
        readable |= level0_field_names(bundle.entity)
    return DocumentAccess(
        write=await action_allowed(engine, grants, bundle, document_id, "write"),
        read_only_fields=await read_only_names(
            engine.tx,
            engine.permissions,
            roles=engine.roles,
            compiled=bundle.entity,
            readable=readable,
            writable=await writable_names(engine, grants, bundle.entity, document_id),
            shared=shared_for_writing,
        ),
    )


async def list_child_documents(
    engine: EngineHandle,
    entity_key: str,
    document_id: UUID,
    *,
    fields: str | None,
    order_by: str | None,
    limit: int,
    cursor: str | None,
) -> dict[str, Any]:
    """List the direct children of one tree document (issue #263, §12).

    Permission-checked like a read (403 without any read grant, 404 when
    the parent is missing, deleted, foreign or hidden by record rules),
    then served by the list path, so pagination, field selection and
    record rules apply exactly as in lists.
    """
    bundle, grants = await _require_tree_bundle(engine, entity_key)
    assert bundle.entity.tree is not None
    await _require_visible_document(engine, bundle, grants, entity_key, document_id)
    child_filter = json.dumps(
        {"field": bundle.entity.tree.parent, "op": "=", "value": str(document_id)}
    )
    return await list_documents(
        engine,
        entity_key,
        filters=child_filter,
        fields=fields,
        order_by=order_by,
        limit=limit,
        cursor=cursor,
    )


async def list_ancestor_documents(
    engine: EngineHandle, entity_key: str, document_id: UUID
) -> dict[str, Any]:
    """List the path from one tree document to the root (issue #263, §12).

    Permission-checked like a read, then walked with the same
    tenant-scoped, depth-bounded, cycle-safe CTE the ``ancestor_of``
    filter uses. Items come back root-first as full reads (one indexed
    fetch per level, bounded by the entity's ``max_depth``), so field
    visibility, shares and record rules match ``GET`` exactly.
    """
    bundle, grants = await _require_tree_bundle(engine, entity_key)
    await _require_visible_document(engine, bundle, grants, entity_key, document_id)
    scope = bundle.entity.tree_scope
    assert scope is not None
    members = tree_member_select(
        scope,
        direction="ancestors",
        root_id=document_id,
        include_self=False,
        tenant_id=engine.tenant_id,
    )
    sql, bound = compile_to_sql(members)
    rows = await engine.tx.connection.fetch(sql, *list(bound.values()))
    ordered = sorted(rows, key=lambda row: int(row["depth"]), reverse=True)
    items = []
    for row in ordered:
        try:
            items.append(await read_document(engine, entity_key, UUID(str(row["id"]))))
        except errors.NotFound:
            # An ancestor hidden by record rules (or deleted mid-flight)
            # is omitted like a row filtered from a list: the caller
            # learns nothing about it, and the visible path stays intact.
            continue
    return {"items": items}
