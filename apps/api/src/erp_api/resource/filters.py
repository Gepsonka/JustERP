"""Dot-path joins, filter compilation, sorting and order-by parsing."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from erp_core import errors
from erp_core.custom_entities.source import filled_first
from erp_core.custom_values import custom_value_sql
from erp_core.data.pages import PagePart
from erp_core.engine import EngineHandle
from erp_core.filters import (
    MAX_CONDITIONS,
    MAX_DEPTH,
    TREE_OPERATORS,
    FieldType,
    FilterError,
    coerce_value,
    compile_filter,
    compile_to_sql,
)
from erp_core.metadata.compiler import get_compiled_entity
from erp_core.permissions import PermissionBundle, readable_fields

from erp_api.models import READABLE_STANDARD_FIELDS, WriteSpec, get_write_spec
from erp_api.resource.common import (
    _CHILD_SORTABLE,
    _IDENTIFIER,
    _SORTABLE_STANDARD,
    _check_identifier,
    _filter_fields,
    _offset_placeholders,
    _parse_json_object,
    _split_table,
    filterable_type,
)
from erp_api.resource.compiled import (
    CompiledRequest,
    _bundle_for,
    _ensure_any_grant,
    _field_levels,
    _qualified,
    _readable_names,
    _record_clause,
    level0_field_names,
    shared_document_ids,
)

# ---------------------------------------------------------------------------
# Dot-path joins (issue #25, §12)
# ---------------------------------------------------------------------------


@dataclass
class _DotHop:
    """One link hop of a dot path: the declared link and its target entity."""

    link_name: str
    storage: str  # "column" | "custom"
    target_key: str
    target: CompiledRequest
    grants: PermissionBundle
    readable: set[str]


@dataclass
class _DotTarget:
    """A resolved dot path: one or two hops plus the filterable final field."""

    hops: list[_DotHop]
    final_name: str
    fieldtype: FieldType


def _dot_identifier(part: object, *, path: str) -> str:
    """Validate one dot-path segment; anything hostile is a 400 (never SQL)."""
    if not isinstance(part, str) or _IDENTIFIER.match(part) is None:
        raise FilterError(f"{path}.field: invalid field path segment {part!r}", path=path)
    return part


def _naming_field(error: FilterError, field: object) -> FilterError:
    """The same 400 for a condition, with the name of its field."""
    if not isinstance(field, str) or error.field_errors:
        return error
    text = str(error)
    message = text if repr(field) in text else f"{text} (field {field!r})"
    return FilterError(
        message, path=error.path, field_errors=[{"field": field, "message": message}]
    )


def _dot_not_readable(entity_key: str, field_path: str, name: str) -> errors.ValidationError:
    return errors.ValidationError(
        f"Invalid field on {entity_key}: field {field_path!r} is not readable for your roles",
        field_errors=[
            {
                "field": field_path,
                "message": f"field {field_path!r} is not readable for your roles",
            }
        ],
    )


def _link_storage(spec: WriteSpec, *, entity_key: str, field_name: str) -> str:
    """Where a link field's UUID lives: a real column or the custom JSONB."""
    if field_name in spec.selectable:
        return "column"
    if field_name in spec.custom_fields:
        return "custom"
    raise errors.IntegrationError(
        f"Entity {entity_key!r} field {field_name!r}: link has no column or custom storage"
    )


async def _follow_links(
    engine: EngineHandle,
    *,
    bundle: CompiledRequest,
    grants: PermissionBundle,
    segments: list[str],
    path: str,
) -> list[_DotHop]:
    """Follow the links of ``a.b`` / ``a.b.c`` to the document of its last field (issue #25).

    Only ``link`` fields are followed — never arbitrary identifiers, never
    ``dynamic_link`` (its target varies per row). Every hop's link column
    must be readable at the caller's permlevel; every traversed entity needs
    a read grant. Failures are 400s naming the path, except a missing read
    grant, which stays 403 like the base list.
    """
    field_path = ".".join(segments)
    current_key, current_compiled, current_spec = bundle.entity.key, bundle.entity, bundle.spec
    current_readable = _readable_names(
        grants,
        engine=engine,
        entity_key=current_key,
        spec=current_spec,
        compiled=current_compiled,
    )
    hops: list[_DotHop] = []
    for link_name in segments[:-1]:
        if link_name in READABLE_STANDARD_FIELDS or link_name not in current_readable:
            raise _dot_not_readable(current_key, field_path, link_name)
        declared = next((item for item in current_compiled.fields if item.name == link_name), None)
        if declared is None or declared.type not in ("link", "dynamic_link"):
            raise FilterError(f"{path}.field: unknown link field {field_path!r}", path=path)
        if declared.type == "dynamic_link":
            raise FilterError(
                f"{path}.field: cannot follow dynamic_link {field_path!r};"
                " filter the entity key column instead",
                path=path,
            )
        if not declared.target:
            raise errors.IntegrationError(
                f"Entity {current_key!r} field {link_name!r}: link needs a target entity"
            )
        storage = _link_storage(current_spec, entity_key=current_key, field_name=link_name)
        try:
            target_compiled, etag = await get_compiled_entity(
                engine.tx, tenant_id=engine.tenant_id, entity_key=declared.target
            )
        except errors.NotFound as exc:
            raise errors.ValidationError(
                f"Invalid field on {bundle.entity.key}: {field_path!r} points at an"
                " unknown or disabled entity",
                field_errors=[
                    {
                        "field": field_path,
                        "message": f"{field_path!r} points at an unknown or disabled entity",
                    }
                ],
            ) from exc
        if target_compiled.is_child:
            raise FilterError(
                f"{path}.field: cannot follow {field_path!r} into a child entity",
                path=path,
            )
        target_grants = await _bundle_for(engine, declared.target)
        await _ensure_any_grant(
            target_grants, engine=engine, entity_key=declared.target, right="read"
        )
        target_spec = get_write_spec(str(engine.tenant_id), declared.target, target_compiled, etag)
        schema, table = _split_table(target_compiled.table)
        hops.append(
            _DotHop(
                link_name=link_name,
                storage=storage,
                target_key=declared.target,
                target=CompiledRequest(
                    entity=target_compiled,
                    etag=etag,
                    spec=target_spec,
                    schema=schema,
                    table=table,
                ),
                grants=target_grants,
                readable=set(
                    readable_fields(
                        target_grants,
                        roles=engine.roles,
                        entity_key=declared.target,
                        fields=_field_levels(target_compiled),
                    )
                ),
            )
        )
        current_key, current_compiled, current_spec = (
            declared.target,
            target_compiled,
            target_spec,
        )
        current_readable = hops[-1].readable
    return hops


def _require_dot_readable(hop: _DotHop, *, name: str, field_path: str) -> None:
    """Refuse the last field of a dot path above the caller's permlevel."""
    if name not in READABLE_STANDARD_FIELDS and name not in hop.readable:
        raise _dot_not_readable(hop.target_key, field_path, name)


async def _resolve_dot_target(
    engine: EngineHandle,
    *,
    bundle: CompiledRequest,
    grants: PermissionBundle,
    segments: list[str],
    path: str,
    for_order: bool,
    order_by: str | None = None,
) -> _DotTarget:
    """Resolve a dot path to a field that can be filtered or sorted by."""
    hops = await _follow_links(engine, bundle=bundle, grants=grants, segments=segments, path=path)
    field_path, final_name, last = ".".join(segments), segments[-1], hops[-1]
    declared = _filter_fields(last.target.spec).get(final_name)
    if declared is None:
        raise FilterError(f"{path}.field: unknown field {field_path!r}", path=path)
    _require_dot_readable(last, name=final_name, field_path=field_path)
    if for_order:
        _require_dot_sortable(
            last.target.spec,
            final_name=final_name,
            field_path=field_path,
            order_by=order_by,
            readable=last.readable,
        )
    return _DotTarget(hops=hops, final_name=final_name, fieldtype=declared.fieldtype)


async def _resolve_link_column(
    engine: EngineHandle, *, bundle: CompiledRequest, grants: PermissionBundle, name: str
) -> tuple[str, list[Any]]:
    """The value of ``link.field`` as a column of a query on ``bundle`` (local ``$n``).

    ``NULL`` where the linked document is hidden from the caller, like the value
    a sort by the same path uses.
    """
    segments = name.split(".")
    if len(segments) not in (2, 3) or not all(_IDENTIFIER.match(part) for part in segments):
        raise errors.ValidationError(
            f"Invalid field {name!r}: must be a field of a linked document, such as link.field",
            field_errors=[{"field": name, "message": f"invalid field path {name!r}"}],
        )
    try:
        hops = await _follow_links(
            engine, bundle=bundle, grants=grants, segments=segments, path="$"
        )
    except FilterError as exc:
        raise _naming_field(exc, name) from exc
    last, leaf = hops[-1], segments[-1]
    spec = last.target.spec
    _require_dot_readable(last, name=leaf, field_path=name)
    alias, field = _dot_alias(len(hops) - 1), _check_identifier("column", leaf)
    if leaf in spec.custom_fields:
        select = f"(\"{alias}\".custom ->> '{field}')"
        declared = _filter_fields(spec).get(leaf)
        if declared is not None and declared.fieldtype != "text":
            # A stored value that does not fit the field's type is empty (issue #482).
            typed = custom_value_sql(field, declared.fieldtype, tenant="$1", table=alias)
            select = f"CASE WHEN {typed} IS NOT NULL THEN {select} END"
    elif leaf in READABLE_STANDARD_FIELDS or leaf in spec.column_fields:
        select = f'"{alias}"."{field}"'
    else:
        raise errors.ValidationError(
            f"Invalid field {name!r}: has no value a list can show",
            field_errors=[{"field": name, "message": f"field {name!r} has no value to show"}],
        )
    return await _dot_value_sql(engine, base_bundle=bundle, hops=hops, select=select)


def indexed_sort_fields(spec: WriteSpec, readable: Collection[str] | None = None) -> list[str]:
    """Sort fields backed by a per-tenant access-path index (ADR 0006).

    ``id`` and ``modified_at`` have dedicated ``(tenant_id, ...)`` indexes,
    ``name`` is covered by the ``(tenant_id, name)`` unique index, child
    tables sort by ``idx`` through ``(parent_id, parent_field, idx)``, and
    every other entry is a sortable ``in_list_view``/``search_field`` column
    the metadata sync keeps a ``(tenant_id, column, id)`` index for.
    ``readable`` leaves out the fields that the caller may not know about.
    """
    ordered = ["id", "name", "modified_at"]
    if spec.is_child:
        ordered.append("idx")
    for name in list(spec.in_list_view) + list(spec.search_fields):
        if (
            name not in ordered
            and (readable is None or name in readable)
            and name in spec.selectable
            and filterable_type(spec, name) is not None
        ):
            ordered.append(name)
    return sorted(ordered)


def _require_dot_sortable(
    spec: WriteSpec,
    *,
    final_name: str,
    field_path: str,
    order_by: str | None,
    readable: Collection[str],
) -> None:
    """Mirror :func:`_parse_order_by` for a dot-path final field.

    Only real columns sort in v0; custom JSONB keyset ordering arrives later.
    """
    if final_name in _SORTABLE_STANDARD:
        return
    if final_name in spec.custom_fields and final_name not in spec.selectable:
        raise errors.ValidationError(
            f"Invalid order_by {order_by!r}: custom fields cannot sort in v0"
            " (no per-tenant index covers custom-field sorts)."
            f" Indexed sort fields: {', '.join(indexed_sort_fields(spec, readable))}",
            field_errors=[{"field": "order_by", "message": "custom fields cannot sort in v0"}],
        )
    mapped = filterable_type(spec, final_name)
    if final_name and final_name in spec.selectable and mapped is not None:
        return
    raise errors.ValidationError(
        f"Invalid order_by {order_by!r}: unknown or unsortable field {field_path!r}."
        f" Indexed sort fields: {', '.join(indexed_sort_fields(spec, readable))}",
        field_errors=[
            {"field": "order_by", "message": f"unknown or unsortable field {field_path!r}"}
        ],
    )


def _link_ref_sql(*, parent: str, storage: str, field_name: str) -> str:
    """SQL for a link's UUID: a qualified column or a custom field's value.

    ``parent`` is the base table's name or a join's alias (``customer``,
    ``__link0``). The statement binds the tenant to its first parameter. The
    field name passed :func:`_check_identifier`, so inlining it is safe.
    """
    column = _check_identifier("column", field_name)
    if storage == "column":
        return f'"{parent}"."{column}"'
    return custom_value_sql(column, "uuid", tenant="$1", table=parent)


def _dot_alias(index: int) -> str:
    """Join alias for one dot-path level (internal constant, always valid)."""
    return _check_identifier("table", f"__link{index}")


def _compile_aliased_leaf(
    *, spec: WriteSpec, alias: str, field_name: str, op: object, value: Any, tenant_id: UUID
) -> tuple[str, list[Any]]:
    """Compile one ``{field, op, value}`` leaf against an aliased table."""
    predicate = compile_filter(
        {"field": field_name, "op": op, "value": value},
        fields=_filter_fields(spec, table_alias=alias),
        tenant_id=tenant_id,
    )
    assert predicate is not None
    sql, bound = compile_to_sql(predicate)
    return sql, list(bound.values())


async def _dot_exists_sql(
    engine: EngineHandle,
    *,
    base_bundle: CompiledRequest,
    dot: _DotTarget,
    op: object,
    value: Any,
    path: str,
) -> tuple[str, list[Any]]:
    """Compile a dot-path leaf to an ``EXISTS`` subquery (local ``$n``).

    Each join applies the target level's tenant scope, soft-delete guard and
    record rules, so a base row only matches when its linked row is visible
    to the caller through the same path as reads.
    """
    del path  # inner leaf errors already carry the field; the 400 maps the same.
    aliases = [_dot_alias(index) for index in range(len(dot.hops))]
    final_alias = aliases[-1]
    final_bundle = dot.hops[-1].target
    final_key = dot.hops[-1].target_key
    leaf_sql_raw, leaf_params = _compile_aliased_leaf(
        spec=final_bundle.spec,
        alias=final_alias,
        field_name=dot.final_name,
        op=op,
        value=value,
        tenant_id=engine.tenant_id,
    )
    final_rec_sql, final_rec_params = await _record_clause(
        engine,
        dot.hops[-1].grants,
        final_bundle.spec,
        final_key,
        "read",
        offset=1,
        table_alias=final_alias,
    )
    final_alias_quoted = f'"{final_alias}".'
    final_table = _qualified(final_bundle, final_alias)
    if len(dot.hops) == 1:
        parent_ref = _link_ref_sql(
            parent=base_bundle.table_name,
            storage=dot.hops[0].storage,
            field_name=dot.hops[0].link_name,
        )
        body = (
            f'{final_alias_quoted}"id" = {parent_ref}'
            f' AND {final_alias_quoted}"tenant_id" = $1'
            f' AND {final_alias_quoted}"deleted_at" IS NULL'
        )
        params: list[Any] = [engine.tenant_id]
        if final_rec_sql is not None:
            body += f" AND {final_rec_sql}"
            params.extend(final_rec_params)
        body += f" AND ({_offset_placeholders(leaf_sql_raw, len(params))})"
        params.extend(leaf_params)
        return f"EXISTS(SELECT 1 FROM {final_table} WHERE {body})", params
    outer_alias = aliases[0]
    outer = dot.hops[0]
    outer_bundle = outer.target
    outer_table = _qualified(outer_bundle, outer_alias)
    outer_alias_quoted = f'"{outer_alias}".'
    outer_rec_sql, outer_rec_params = await _record_clause(
        engine,
        outer.grants,
        outer_bundle.spec,
        outer.target_key,
        "read",
        offset=1,
        table_alias=outer_alias,
    )
    inner_parent_ref = _link_ref_sql(
        parent=outer_alias,
        storage=dot.hops[1].storage,
        field_name=dot.hops[1].link_name,
    )
    inner_body = (
        f'{final_alias_quoted}"id" = {inner_parent_ref}'
        f' AND {final_alias_quoted}"tenant_id" = $1'
        f' AND {final_alias_quoted}"deleted_at" IS NULL'
    )
    inner_params: list[Any] = [engine.tenant_id]
    if final_rec_sql is not None:
        # Already offset for a leading tenant $1, which is also $1 locally here.
        inner_body += f" AND {final_rec_sql}"
        inner_params.extend(final_rec_params)
    inner_body += f" AND ({_offset_placeholders(leaf_sql_raw, len(inner_params))})"
    inner_params.extend(leaf_params)
    outer_parent_ref = _link_ref_sql(
        parent=base_bundle.table_name, storage=outer.storage, field_name=outer.link_name
    )
    outer_body = (
        f'{outer_alias_quoted}"id" = {outer_parent_ref}'
        f' AND {outer_alias_quoted}"tenant_id" = $1'
        f' AND {outer_alias_quoted}"deleted_at" IS NULL'
    )
    params = [engine.tenant_id]
    if outer_rec_sql is not None:
        outer_body += f" AND {outer_rec_sql}"
        params.extend(outer_rec_params)
    inner_exists = f"EXISTS(SELECT 1 FROM {final_table} WHERE {inner_body})"
    outer_body += f" AND ({_offset_placeholders(inner_exists, len(params))})"
    params.extend(inner_params)
    return (
        f"EXISTS(SELECT 1 FROM {outer_table} WHERE {outer_body})",
        params,
    )


# ---------------------------------------------------------------------------
# Dot-path filter recursion, dot-path sort, and search (issue #25, §12)
# ---------------------------------------------------------------------------
async def _compile_filter_node(
    engine: EngineHandle,
    *,
    bundle: CompiledRequest,
    grants: PermissionBundle,
    node: object,
    path: str,
    depth: int,
    budget: list[int],
) -> tuple[str, list[Any]]:
    """Compile one filter node to SQL with local ``$n`` (dot paths join).

    Mirrors :func:`erp_core.filters.compile_filter` node for node — same
    depth/condition budgets and the same 400s — except dotted leaves, which
    compile to ``EXISTS`` subqueries over declared link fields (§12).
    """
    if depth > MAX_DEPTH:
        raise FilterError(f"{path}: filter nesting exceeds maximum depth of {MAX_DEPTH}", path=path)
    if not isinstance(node, Mapping):
        raise FilterError(f"{path}: filter must be a JSON object", path=path)
    keys = set(node.keys())
    if keys in ({"and"}, {"or"}):
        keyword = "and" if "and" in node else "or"
        children = node[keyword]
        if not isinstance(children, list) or not children:
            raise FilterError(f"{path}.{keyword}: must be a non-empty list of filters", path=path)
        parts: list[str] = []
        params: list[Any] = []
        for index, child in enumerate(children):
            child_sql, child_params = await _compile_filter_node(
                engine,
                bundle=bundle,
                grants=grants,
                node=child,
                path=f"{path}.{keyword}[{index}]",
                depth=depth + 1,
                budget=budget,
            )
            parts.append(f"({_offset_placeholders(child_sql, len(params))})")
            params.extend(child_params)
        joiner = " AND " if keyword == "and" else " OR "
        return f"({joiner.join(parts)})", params
    if "field" in node:
        allowed = {"field", "op", "value"}
        if node.get("op") in TREE_OPERATORS:
            allowed.add("include_self")
        extra = keys - allowed
        if extra:
            raise FilterError(
                f"{path}: unexpected keys {sorted(extra)}; a condition needs only field/op/value",
                path=path,
            )
        try:
            return await _compile_filter_leaf(
                engine, bundle=bundle, grants=grants, node=node, path=path, budget=budget
            )
        except FilterError as exc:
            raise _naming_field(exc, node["field"]) from exc
    raise FilterError(
        f'{path}: filter must be {{"and": [...]}}/{{"or": [...]}} '
        'or a {"field": ..., "op": ..., "value": ...} condition',
        path=path,
    )


async def _compile_filter_leaf(
    engine: EngineHandle,
    *,
    bundle: CompiledRequest,
    grants: PermissionBundle,
    node: Mapping[str, Any],
    path: str,
    budget: list[int],
) -> tuple[str, list[Any]]:
    """Compile one ``{field, op, value}`` leaf (dot paths become joins)."""
    budget[0] += 1
    if budget[0] > MAX_CONDITIONS:
        raise FilterError(f"{path}: too many conditions (at most {MAX_CONDITIONS})", path=path)
    field_name = node.get("field")
    if not isinstance(field_name, str) or not field_name:
        raise FilterError(f"{path}.field: must be a non-empty string", path=path)
    if node.get("op") in TREE_OPERATORS:
        return await _compile_tree_leaf(engine, bundle=bundle, grants=grants, node=node, path=path)
    if "." in field_name and not field_name.startswith("custom."):
        parts = field_name.split(".")
        if len(parts) not in (2, 3):
            raise FilterError(
                f"{path}.field: invalid field path {field_name!r}:"
                " only one or two link levels are supported",
                path=path,
            )
        segments = [_dot_identifier(part, path=path) for part in parts]
        dot = await _resolve_dot_target(
            engine,
            bundle=bundle,
            grants=grants,
            segments=segments,
            path=path,
            for_order=False,
        )
        return await _dot_exists_sql(
            engine,
            base_bundle=bundle,
            dot=dot,
            op=node.get("op"),
            value=node.get("value"),
            path=path,
        )
    known_fields = _filter_fields(bundle.spec, table_alias=bundle.alias)
    if field_name in known_fields:
        # Unknown names fall through to the unknown-field 400 below; known
        # but unreadable names fail like unreadable dot-path hops.
        await _require_flat_readable(engine, bundle, grants, field_name)
    predicate = compile_filter(
        {"field": field_name, "op": node.get("op"), "value": node.get("value")},
        fields=known_fields,
        tenant_id=engine.tenant_id,
    )
    assert predicate is not None
    sql, bound = compile_to_sql(predicate)
    return sql, list(bound.values())


async def _require_flat_readable(
    engine: EngineHandle,
    bundle: CompiledRequest,
    grants: PermissionBundle,
    field_name: str,
) -> None:
    """Reject flat filter/sort names above the caller's permlevel (issue #274).

    Dotted paths already gate every hop through :func:`_resolve_dot_target`;
    flat names never did, so a hidden field's values could be read back by
    bisection through filters and ordering. Standard columns and child link
    columns are readable to every read grant; ``custom.x`` gates on ``x``.
    """
    _require_in(await _flat_readable(engine, bundle, grants), bundle, field_name)


def _require_in(readable: Collection[str], bundle: CompiledRequest, field_name: str) -> None:
    base = field_name.removeprefix("custom.")
    if base not in readable:
        raise _dot_not_readable(bundle.entity.key, field_name, base)


async def _flat_readable(
    engine: EngineHandle, bundle: CompiledRequest, grants: PermissionBundle
) -> set[str]:
    """What the caller may filter and sort a list by."""
    readable = _readable_names(
        grants,
        engine=engine,
        entity_key=bundle.entity.key,
        spec=bundle.spec,
        compiled=bundle.entity,
    )
    if await shared_document_ids(engine, entity_key=bundle.entity.key):
        # A share opens its document's level-0 fields outside the
        # recipient's roles (slice 1): lists and search already show them
        # through the same union, so filters and sorts must accept them.
        readable |= level0_field_names(bundle.entity)
    readable |= set(READABLE_STANDARD_FIELDS)
    return readable | set(_CHILD_SORTABLE) if bundle.spec.is_child else readable


async def _compile_tree_leaf(
    engine: EngineHandle,
    *,
    bundle: CompiledRequest,
    grants: PermissionBundle,
    node: Mapping[str, Any],
    path: str,
) -> tuple[str, list[Any]]:
    """Compile ``descendant_of``/``ancestor_of`` to a tenant-scoped CTE (issue #263).

    The value is a document id or a name: ids anchor the walk directly,
    names resolve to the tenant's live row first. An unknown id or name
    is an empty result (``FALSE``), never an error that leaks existence
    in another tenant; an ambiguous name is a 422. The walk itself
    compiles through :func:`erp_core.filters.compile_filter`, so record
    rules and permission wrappers apply exactly as for any other leaf.
    """
    del grants  # visibility rides on the caller's grants via ``_record_clause``.
    op = node.get("op")
    field_name = node.get("field")
    assert isinstance(op, str)
    assert isinstance(field_name, str)
    tree = bundle.entity.tree
    if tree is None or field_name != tree.parent:
        expected = tree.parent if tree is not None else None
        raise FilterError(
            f"{path}.field: {op!r} needs the tree parent field"
            + (f" {expected!r}" if expected is not None else "")
            + f" (entity {bundle.entity.key!r}"
            + (" is not a tree entity" if tree is None else "")
            + ")",
            path=path,
        )
    include_self = node.get("include_self", False)
    if type(include_self) is not bool:
        raise FilterError(
            f"{path}.include_self: expected true or false, got {include_self!r}",
            path=path,
        )
    value = node.get("value")
    if not isinstance(value, str) or not value:
        raise FilterError(
            f"{path}.value: {op!r} needs a document id or name, got {value!r}",
            path=path,
        )
    coerce_value(value, "text", name=field_name)
    root_id = await _resolve_tree_anchor(
        engine, bundle=bundle, field_name=field_name, value=value, path=path
    )
    if root_id is None:
        return "FALSE", []
    predicate = compile_filter(
        {
            "field": field_name,
            "op": op,
            "value": str(root_id),
            "include_self": include_self,
        },
        fields=_filter_fields(bundle.spec, table_alias=bundle.alias),
        tenant_id=engine.tenant_id,
    )
    assert predicate is not None
    sql, bound = compile_to_sql(predicate)
    return sql, list(bound.values())


async def _resolve_tree_anchor(
    engine: EngineHandle,
    *,
    bundle: CompiledRequest,
    field_name: str,
    value: str,
    path: str,
) -> UUID | None:
    """Resolve a tree filter value to the anchor row id (issue #263).

    A UUID anchors directly when it names a live row of the caller's
    tenant; any other string matches the tenant-scoped ``name``. Returns
    ``None`` when nothing matches (the caller answers an empty result).
    Several live rows under one name cannot happen (names are unique per
    tenant) but stay a 422 instead of an arbitrary pick.
    """
    qualified = _qualified(bundle)
    try:
        candidate = UUID(value)
    except (ValueError, AttributeError, TypeError):
        candidate = None
    if candidate is not None:
        row = await engine.tx.connection.fetchrow(
            f"SELECT id FROM {qualified} WHERE tenant_id = $1 AND id = $2 AND deleted_at IS NULL",
            engine.tenant_id,
            candidate,
        )
        return UUID(str(row["id"])) if row is not None else None
    rows = await engine.tx.connection.fetch(
        f"SELECT id FROM {qualified} WHERE tenant_id = $1 AND name = $2 AND deleted_at IS NULL",
        engine.tenant_id,
        value,
    )
    if not rows:
        return None
    if len(rows) > 1:
        raise errors.UnprocessableError(
            f"Invalid tree filter at {path}: name {value!r} matches"
            f" several {bundle.entity.key} documents",
            field_errors=[{"field": field_name, "message": "ambiguous name"}],
        )
    return UUID(str(rows[0]["id"]))


async def _compile_list_filter(
    engine: EngineHandle,
    *,
    bundle: CompiledRequest,
    grants: PermissionBundle,
    filters: str | None,
) -> tuple[str | None, list[Any]]:
    """Compile the list ``filters`` query param (``None`` when absent)."""
    if filters is None:
        return None, []
    node = _parse_json_object(filters, what="filters")
    sql, params = await _compile_filter_node(
        engine, bundle=bundle, grants=grants, node=node, path="$", depth=0, budget=[0]
    )
    return sql, params


@dataclass
class _SortPlan:
    """How one list page is ordered: a base column or a dot-path subquery."""

    key: str  # cursor "f" and page lookup key: column name or dotted path
    direction: str
    fieldtype: FieldType
    is_dot: bool
    column: str | None  # base column when not dot
    nullable: bool  # whether a row can sort as NULL (NULLs come last, both ways)
    expr_sql: str  # ORDER/keyset fragment with local $n (column or subquery)
    expr_params: list[Any]
    id_sql: str  # the tie-breaker column
    filled_first: bool = False  # its index has no empty values: read those as a part of their own

    @property
    def order_sql(self) -> str:
        """The ``ORDER BY`` terms, tie-breaker included (binds :attr:`expr_params`).

        ``DESC`` alone puts NULLs first, and that is how an index descends.
        ``NULLS LAST`` on a column without NULLs therefore changes no order but
        keeps Postgres from using the index (ADR 0006).
        """
        nulls = " NULLS LAST" if self.nullable else ""
        return f"{self.expr_sql} {self.direction.upper()}{nulls}, {self.id_sql} ASC"

    def parts(self, after: tuple[str | None, str] | None = None) -> tuple[PagePart, ...]:
        """The parts to read the list in, from the placeholders ``after`` on."""
        if not self.filled_first:
            return ()
        return filled_first(self.expr_sql, self.direction, self.id_sql, after)


async def _column_plan(
    engine: EngineHandle,
    bundle: CompiledRequest,
    *,
    column: str,
    direction: str,
    fieldtype: FieldType,
) -> _SortPlan:
    """Order by a column of the listed table.

    The table says whether the column can be NULL. Metadata does not: a field's
    ``column`` block and a tenant's override make ``required`` differ from it,
    and paging would skip the rows whose NULLs it does not expect.
    """
    # From Postgres 18 on, attnotnull is also true for a NOT VALID constraint, whose
    # table may still hold NULLs: then ask pg_constraint.convalidated as well.
    not_null = await engine.tx.connection.fetchval(
        "SELECT attnotnull FROM pg_attribute"
        " WHERE attrelid = to_regclass(format('%I.%I', $1::text, $2::text)) AND attname = $3",
        bundle.schema,
        bundle.table,
        column,
    )
    source = bundle.spec.source
    return _SortPlan(
        key=column,
        direction=direction,
        fieldtype=fieldtype,
        is_dot=False,
        column=column,
        nullable=not not_null,
        expr_sql=bundle.column(column),
        expr_params=[],
        id_sql=bundle.column("id"),
        filled_first=source is not None and source.index_lacks_empty(column),
    )


async def _resolve_sort(
    engine: EngineHandle,
    *,
    bundle: CompiledRequest,
    grants: PermissionBundle,
    order_by: str | None,
) -> _SortPlan:
    """Resolve ``order_by`` to a base column or a dot-path scalar subquery."""
    raw = (order_by or "").strip()
    if not raw:
        return await _column_plan(
            engine, bundle, column="modified_at", direction="desc", fieldtype="datetime"
        )
    if "," in raw:
        raise errors.ValidationError(
            f"Invalid order_by {order_by!r}: only one sort field is supported in v0",
            field_errors=[{"field": "order_by", "message": "only one sort field is supported"}],
        )
    direction = "asc"
    name = raw
    if raw.startswith("-"):
        direction = "desc"
        name = raw[1:]
    if "." not in name or name.startswith("custom."):
        readable = await _flat_readable(engine, bundle, grants)
        column, resolved_direction, fieldtype = _parse_order_by(
            bundle.spec, order_by, readable=readable
        )
        _require_in(readable, bundle, name)
        return await _column_plan(
            engine, bundle, column=column, direction=resolved_direction, fieldtype=fieldtype
        )
    parts = name.split(".")
    if len(parts) not in (2, 3):
        raise errors.ValidationError(
            f"Invalid order_by {order_by!r}: only one or two link levels are supported",
            field_errors=[
                {"field": "order_by", "message": "only one or two link levels are supported"}
            ],
        )
    for part in parts:
        if _IDENTIFIER.match(part) is None:
            raise errors.ValidationError(
                f"Invalid order_by {order_by!r}: invalid field path segment {part!r}",
                field_errors=[{"field": "order_by", "message": "invalid field path"}],
            )
    try:
        dot = await _resolve_dot_target(
            engine,
            bundle=bundle,
            grants=grants,
            segments=list(parts),
            path="$.order_by",
            for_order=True,
            order_by=order_by,
        )
    except FilterError as exc:
        raise errors.ValidationError(
            f"Invalid order_by {order_by!r}: {exc}",
            field_errors=[{"field": "order_by", "message": str(exc)}],
        ) from exc
    column = _check_identifier("column", dot.final_name)
    expr_sql, expr_params = await _dot_value_sql(
        engine,
        base_bundle=bundle,
        hops=dot.hops,
        select=f'"{_dot_alias(len(dot.hops) - 1)}"."{column}"',
    )
    return _SortPlan(
        key=name,
        direction=direction,
        fieldtype=dot.fieldtype,
        is_dot=True,
        column=None,
        nullable=True,
        expr_sql=expr_sql,
        expr_params=expr_params,
        id_sql=bundle.column("id"),
    )


async def _dot_value_sql(
    engine: EngineHandle, *, base_bundle: CompiledRequest, hops: list[_DotHop], select: str
) -> tuple[str, list[Any]]:
    """Scalar subquery yielding ``select`` from the last hop's document (local ``$n``).

    Record rules move into the subquery's ``WHERE``: a base row whose link
    target is hidden has the value ``NULL`` instead of disappearing.
    """
    aliases = [_dot_alias(index) for index in range(len(hops))]
    froms = [_qualified(hop.target, alias) for hop, alias in zip(hops, aliases, strict=True)]
    parent_refs = [
        _link_ref_sql(
            parent=base_bundle.table_name,
            storage=hops[0].storage,
            field_name=hops[0].link_name,
        )
    ]
    parent_refs.extend(
        _link_ref_sql(
            parent=aliases[index],
            storage=hop.storage,
            field_name=hop.link_name,
        )
        for index, hop in enumerate(hops[1:])
    )
    conditions: list[str] = []
    params: list[Any] = []
    for hop, alias, parent_ref in zip(hops, aliases, parent_refs, strict=True):
        alias_quoted = f'"{alias}".'
        level = (
            f'{alias_quoted}"id" = {parent_ref}'
            f' AND {alias_quoted}"tenant_id" = ${len(params) + 1}'
            f' AND {alias_quoted}"deleted_at" IS NULL'
        )
        params.append(engine.tenant_id)
        record_sql, record_params = await _record_clause(
            engine,
            hop.grants,
            hop.target.spec,
            hop.target_key,
            "read",
            offset=len(params),
            table_alias=alias,
        )
        if record_sql is not None:
            level += f" AND {record_sql}"
            params.extend(record_params)
        conditions.append(level)
    return (
        f"(SELECT {select} FROM {', '.join(froms)} WHERE {' AND '.join(conditions)})",
        params,
    )


def _parse_order_by(
    spec: WriteSpec, order_by: str | None, *, readable: Collection[str] | None = None
) -> tuple[str, str, FieldType]:
    """Resolve ``order_by`` to ``(column, direction, filter-field type)``.

    Accepts one field with an optional ``-`` prefix for descending; the
    default is ``modified_at`` descending. Only real columns sort in v0
    (custom JSONB keyset ordering arrives later); unknown fields are 400.
    The returned column always passes through :func:`_check_identifier`:
    sort names originate from metadata, but every identifier that reaches
    SQL text goes through that one function. The error names the fields that can
    sort, of those that are ``readable``.
    """
    raw = (order_by or "").strip()
    if not raw:
        return "modified_at", "desc", "datetime"
    if "," in raw:
        raise errors.ValidationError(
            f"Invalid order_by {order_by!r}: only one sort field is supported in v0",
            field_errors=[{"field": "order_by", "message": "only one sort field is supported"}],
        )
    direction = "asc"
    name = raw
    if raw.startswith("-"):
        direction = "desc"
        name = raw[1:]
    if name in _SORTABLE_STANDARD:
        return _check_identifier("column", name), direction, _SORTABLE_STANDARD[name]
    if spec.is_child and name in _CHILD_SORTABLE:
        return _check_identifier("column", name), direction, _CHILD_SORTABLE[name]
    bare = name.removeprefix("custom.")
    if bare in spec.custom_fields and bare not in spec.selectable:
        raise errors.ValidationError(
            f"Invalid order_by {order_by!r}: custom fields cannot sort in v0"
            " (no per-tenant index covers custom-field sorts)."
            f" Indexed sort fields: {', '.join(indexed_sort_fields(spec, readable))}",
            field_errors=[{"field": "order_by", "message": "custom fields cannot sort in v0"}],
        )
    mapped = filterable_type(spec, name)
    if name and name in spec.selectable and mapped is not None:
        return _check_identifier("column", name), direction, mapped
    raise errors.ValidationError(
        f"Invalid order_by {order_by!r}: unknown or unsortable field {name!r}."
        f" Indexed sort fields: {', '.join(indexed_sort_fields(spec, readable))}",
        field_errors=[{"field": "order_by", "message": f"unknown or unsortable field {name!r}"}],
    )
