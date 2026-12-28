"""Link validation (issue #25, §11 step 9)."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any
from uuid import UUID

from erp_core import errors
from erp_core.engine import EngineHandle
from erp_core.metadata.compiler import CompiledEntity, CompiledField, get_compiled_entity

from erp_api.models import get_write_spec
from erp_api.resource.children import _load_child_rows
from erp_api.resource.common import _ENTITY_KEY, _LINK_TYPES, _row_to_document, _split_table
from erp_api.resource.compiled import (
    CompiledRequest,
    _bundle_for,
    _ensure_any_grant,
    _qualified,
    _record_clause,
    check_user_permission_links,
)


# ---------------------------------------------------------------------------
# Link validation (issue #25, §11 step 9)
# ---------------------------------------------------------------------------
def _link_field_map(compiled: CompiledEntity) -> dict[str, CompiledField]:
    """Declared ``link`` / ``dynamic_link`` fields indexed by field name."""
    return {item.name: item for item in compiled.fields if item.type in _LINK_TYPES}


def _dynamic_sibling_field(field: CompiledField) -> str | None:
    """Name of the column holding a ``dynamic_link`` field's entity key.

    A ``dynamic_link`` stores the target UUID; the target *entity* lives in a
    sibling text column named by the field's ``entity_field`` option (the
    ``uuid + entity key column`` pair from §7.2).
    """
    options = field.options if isinstance(field.options, dict) else {}
    sibling = options.get("entity_field", options.get("doctype_field"))
    return sibling if isinstance(sibling, str) and sibling else None


def _coerce_link_id(value: Any, *, entity_key: str, field_name: str) -> UUID | None:
    """Coerce a validated link value to ``UUID``; 400 with the field."""
    if value is None:
        return None
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except (ValueError, TypeError, AttributeError) as exc:
        raise errors.ValidationError(
            f"Invalid {entity_key} document: link {field_name!r} is not a valid id",
            field_errors=[
                {"field": field_name, "message": f"link {field_name!r} is not a valid id"}
            ],
        ) from exc


def _invalid_link(entity_key: str, field_name: str, message: str) -> errors.ValidationError:
    """400 naming the link field (never the target's tenant, id or reason)."""
    return errors.ValidationError(
        f"Invalid {entity_key} document: {message}",
        field_errors=[{"field": field_name, "message": message}],
    )


async def _assert_link_visible(
    engine: EngineHandle,
    *,
    entity_key: str,
    field_name: str,
    target_key: str,
    target_id: UUID,
    person: bool,
) -> None:
    """Verify one link target exists and the caller may read it (§11 step 9).

    The check runs the same path as reads: the caller needs a read grant on
    the target entity and the row must satisfy the tenant scope plus the
    target's record rules. Every failure — missing row, foreign tenant,
    hidden row, unknown or disabled target entity, missing grant — is a 400
    naming the link field, so writes never leak which linked rows exist.
    Without a ``person`` (the operator's command line) there are no grants and
    record rules to judge by; the row must still exist in the tenant.
    """
    try:
        target_compiled, etag = await get_compiled_entity(
            engine.tx, tenant_id=engine.tenant_id, entity_key=target_key
        )
    except errors.NotFound as exc:
        raise _invalid_link(
            entity_key,
            field_name,
            f"link {field_name!r} points at an unknown or disabled entity",
        ) from exc
    if target_compiled.is_child:
        raise _invalid_link(
            entity_key,
            field_name,
            f"link {field_name!r} points at an unknown or disabled entity",
        )
    grants = None
    if person:
        grants = await _bundle_for(engine, target_key)
        try:
            await _ensure_any_grant(grants, engine=engine, entity_key=target_key, right="read")
        except errors.PermissionDenied as exc:
            raise _invalid_link(
                entity_key,
                field_name,
                f"link {field_name!r} points at a document you cannot read",
            ) from exc
    spec = get_write_spec(str(engine.tenant_id), target_key, target_compiled, etag)
    schema, table = _split_table(target_compiled.table)
    target = CompiledRequest(
        entity=target_compiled, etag=etag, spec=spec, schema=schema, table=table
    )
    clause: str | None = None
    extra: list[Any] = []
    if grants is not None:
        clause, extra = await _record_clause(engine, grants, spec, target_key, "read", offset=2)
    query = (
        f"SELECT 1 FROM {_qualified(target)}"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL"
    )
    params: list[Any] = [target_id, engine.tenant_id, *extra]
    if clause is not None:
        query += f" AND {clause}"
    found = await engine.tx.connection.fetchval(query, *params)
    if found is None:
        raise _invalid_link(
            entity_key,
            field_name,
            f"link {field_name!r} points at a document you cannot read",
        )


async def _child_link_existing(
    engine: EngineHandle,
    *,
    child_bundle: CompiledRequest,
    parent_id: UUID,
    parent_field: str,
) -> dict[UUID, dict[str, Any]]:
    """Current child rows indexed by id for link fallback on PATCH.

    Partial child updates only validate the fields they carry; when a
    ``dynamic_link`` sibling column is unchanged, its stored value resolves
    the target entity. Only loaded when a child entity declares link fields.
    """
    if not _link_field_map(child_bundle.entity):
        return {}
    stored = await _load_child_rows(
        engine.tx.connection,
        tenant_id=engine.tenant_id,
        bundle=child_bundle,
        parent_ids=[parent_id],
        parent_field=parent_field,
    )
    existing: dict[UUID, dict[str, Any]] = {}
    for item in stored:
        document = _row_to_document(item, child_bundle.spec)
        try:
            row_id = UUID(str(document["id"]))
        except (KeyError, ValueError, TypeError, AttributeError):
            continue
        existing[row_id] = document
    return existing


@contextmanager
def _naming_row(table_field: str, index: int) -> Iterator[None]:
    """Errors about a child row name its cell: ``lines[1].item``, not ``item``."""
    try:
        yield
    except errors.ValidationError as exc:
        for problem in exc.field_errors:
            problem["field"] = f"{table_field}[{index}].{problem['field']}"
        raise


async def _validate_link_values(
    engine: EngineHandle,
    *,
    entity_key: str,
    compiled: CompiledEntity,
    values: Mapping[str, Any],
    existing: Mapping[str, Any] | None = None,
    emptied: frozenset[str] = frozenset(),
    person: bool = True,
) -> None:
    """Validate the link fields present in ``values`` (§11 step 9).

    Only fields carried by the write are checked, so PATCH bodies validate
    just what changes; ``existing`` (the current document) resolves a
    ``dynamic_link`` sibling column the PATCH body does not resend, and
    ``emptied`` are the fields it empties. ``person=False`` leaves out what
    only a person has: User Permissions, grants and record rules.
    """
    link_fields = _link_field_map(compiled)
    if not link_fields:
        return
    user_rows = (
        await engine.permissions.for_user_permissions(
            engine.tx.connection, tenant_id=engine.tenant_id, user_id=engine.user_id
        )
        if person
        else ()
    )
    if user_rows:
        # User Permissions first: a restricted value is a 403 naming the
        # field, before target-visibility checks (§11 step 9, issue #92).
        check_user_permission_links(entity_key, compiled, values, rows=user_rows, emptied=emptied)
    stored = existing or {}
    for name, link_field in link_fields.items():
        if link_field.type == "dynamic_link":
            sibling = _dynamic_sibling_field(link_field)
            if sibling is None:
                raise errors.IntegrationError(
                    f"Entity {entity_key!r} field {name!r}: dynamic_link needs"
                    " an 'entity_field' option naming the entity key column"
                )
            target_key = values.get(sibling, stored.get(sibling))
            # Neither a document nor the kind of one: the link is empty.
            nothing = not target_key and values.get(name, stored.get(name)) is None
            if nothing or (name not in values and sibling not in values):
                continue
            if not isinstance(target_key, str) or not _ENTITY_KEY.match(target_key):
                raise _invalid_link(
                    entity_key,
                    sibling,
                    f"link {name!r} needs a valid entity in {sibling!r}",
                )
            link_id = _coerce_link_id(
                values.get(name, stored.get(name)),
                entity_key=entity_key,
                field_name=name,
            )
            if link_id is None:
                continue
            await _assert_link_visible(
                engine,
                entity_key=entity_key,
                field_name=name,
                target_key=target_key,
                target_id=link_id,
                person=person,
            )
        else:
            if name not in values:
                continue
            if not link_field.target:
                raise errors.IntegrationError(
                    f"Entity {entity_key!r} field {name!r}: link needs a target entity"
                )
            link_id = _coerce_link_id(values[name], entity_key=entity_key, field_name=name)
            if link_id is None:
                continue
            await _assert_link_visible(
                engine,
                entity_key=entity_key,
                field_name=name,
                target_key=link_field.target,
                target_id=link_id,
                person=person,
            )


async def check_link_values(
    engine: EngineHandle,
    compiled: CompiledEntity,
    values: Mapping[str, Any],
    *,
    existing: Mapping[str, Any] | None = None,
    emptied: frozenset[str] = frozenset(),
    person: bool = True,
) -> None:
    """The link rule of a saved form, for values that no form sends."""
    await _validate_link_values(
        engine,
        entity_key=compiled.key,
        compiled=compiled,
        values=values,
        existing=existing,
        emptied=emptied,
        person=person,
    )
