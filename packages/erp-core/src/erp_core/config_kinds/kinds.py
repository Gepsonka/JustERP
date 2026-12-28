"""Kernel-owned configuration kinds (issue #106, issue #224).

What an export carries and how each kernel-owned layer applies:

| kind              | source rows                              | stable identifier              |
| ----------------- | ---------------------------------------- | ------------------------------ |
| ``modules``       | ``meta.tenant_module`` enabled flags     | module name                    |
| ``roles``         | ``core.role`` definitions                | role name                      |
| ``role_profiles`` | ``core.role_profile`` + member roles     | profile name                   |
| ``module_profiles``| ``core.module_profile``                 | profile name                   |
| ``customizations``| ``meta.customization`` (every kind)      | target + kind + natural key    |
| ``settings``      | singleton entity documents               | entity key                     |

Kinds for module-owned objects live in their own module and register
through the same interface: ``webhooks`` (``webhooks.webhook_subscription``
without secrets) lives in the optional ``webhooks`` module
(``modules/webhooks/src/erp_webhooks/config_kind.py``) and is simply
unused when the ``config_as_code`` engine is absent.

Deliberately **excluded** (data, not configuration): user assignments —
``core.user_role``, ``core.user_role_profile``,
``core.user_module_profile`` (who holds what), ``core.user_permission``
(per-user link-value restrictions), ``core.doc_share`` (per-document
grants) and ``core."user"`` rows. Copying memberships between
deployments would grant access to people who may not exist there; the
standard roles (``Administrator``, ``System Manager``) are seeded for
every new tenant by migration ``0032``.

Workflows, print formats, label templates, reports and automation do not
exist yet as metadata: ``customizations`` already stores and reapplies
rows of those kinds (they validate as non-empty mappings and round-trip
byte-identical), so each one becomes a first-class kind by adding a
dedicated entry here — the registry, planner and applier need no change.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.config_kinds.canonical import hash_canonical
from erp_core.config_kinds.links import changed_values, check_links, new_link_field
from erp_core.config_kinds.model import ApplyContext, ConfigKind
from erp_core.config_kinds.registry import identify, register_config_kind
from erp_core.custom_values import default_problem
from erp_core.data.writes import (
    NOW,
    Excluded,
    In,
    Increment,
    Table,
    delete_where,
    insert,
    update,
    upsert,
)
from erp_core.db import EngineConnection, EngineTransaction
from erp_core.i18n.metadata_labels import select_choices
from erp_core.kernel.access_guards import lock_admin_roles, set_profile_roles
from erp_core.metadata.compiler import (
    CompiledEntity,
    enabled_patch_modules,
    get_compiled_entity,
)
from erp_core.metadata.customizations import ROW_COLUMN_NAMES
from erp_core.metadata.patches import FIELD_TYPES, FILE_FIELD_TYPES
from erp_core.tables import CUSTOMIZATION, MODULE_PROFILE, ROLE, ROLE_PROFILE

__all__ = [
    "KERNEL_KINDS",
    "ConfigKind",
    "register_kernel_kinds",
]

_MODULE_NAME: Final = re.compile(r"^[a-z][a-z0-9_]*$")
_ROLE_NAME_MIN: Final = 1
_ROLE_NAME_MAX: Final = 100


def _coerce_json(value: Any) -> Any:
    """Parse a JSONB value, which arrives as text over asyncpg."""
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError as exc:
            raise errors.IntegrationError("Stored configuration data is not valid JSON") from exc
    return value


# ---------------------------------------------------------------------------
# Identifiers and fingerprints (pure, shared by export and plan).
# ---------------------------------------------------------------------------


def _customization_identifier(data: Mapping[str, Any]) -> str:
    """Stable id for a customization: target, kind, then the natural key.

    Database ids and timestamps never appear: re-exporting the same state
    yields the same identifiers, which is what makes re-applying
    idempotent. Kinds without a natural key (``record_rule`` and the
    not-yet-consumed ``print_format``/``report``/``automation``)
    use a fingerprint suffix: editing one plans as delete + create, which
    is honest for keyless rule sets.
    """
    target = str(data.get("target"))
    kind = str(data.get("kind"))
    payload = data.get("payload")
    base = f"{target}#{kind}"
    if isinstance(payload, Mapping):
        if kind == "custom_field":
            return f"{base}#{payload.get('name')}"
        if kind == "property_override":
            return f"{base}#{payload.get('field')}.{payload.get('property')}"
        if kind == "permission_rule":
            return (
                f"{payload.get('entity')}#{kind}#{payload.get('role')}"
                f"@{payload.get('permlevel', 0)}#{bool(payload.get('if_owner', False))}"
            )
        if kind in ("view_patch", "naming_override", "theme"):
            return base
    elif kind == "view_patch":
        return base
    return f"{base}#{hash_canonical(payload)[:12]}"


# ---------------------------------------------------------------------------
# Catalog helper: liveness checks and validation bases for apply.
# ---------------------------------------------------------------------------


@dataclass
class _Catalog:
    """Live deployment state an apply validates against (one query batch)."""

    entities: set[str] = field(default_factory=set)
    #: Module fields, those of the enabled modules' patches included.
    fields_by_entity: dict[str, set[str]] = field(default_factory=dict)
    views: set[str] = field(default_factory=set)
    customization_rows: list[dict[str, Any]] = field(default_factory=list)
    installed_modules: set[str] = field(default_factory=set)
    _base_docs: dict[str, CompiledEntity] = field(default_factory=dict)

    @property
    def customization_ids(self) -> list[str]:
        return [str(row["id"]) for row in self.customization_rows]


async def _load_catalog(connection: EngineConnection, tenant_id: UUID) -> _Catalog:
    """Read the deployment catalog plus the tenant's customization rows."""
    from erp_core.metadata.customizations import load_patch_fields

    catalog = _Catalog()
    for row in await connection.fetch("select key from meta.entity where is_active"):
        catalog.entities.add(str(row["key"]))
    for row in await connection.fetch(
        "select entity_key, fieldname from meta.field where is_active"
    ):
        catalog.fields_by_entity.setdefault(str(row["entity_key"]), set()).add(
            str(row["fieldname"])
        )
    patch_fields = await load_patch_fields(connection)
    for module in await enabled_patch_modules(connection, tenant_id=tenant_id):
        for entity_key, names in patch_fields.get(module, {}).items():
            catalog.fields_by_entity.setdefault(entity_key, set()).update(names)
    for row in await connection.fetch("select key from meta.view where is_active"):
        catalog.views.add(str(row["key"]))
    for row in await connection.fetch(
        "select id, target, kind, payload from meta.customization where tenant_id = $1",
        tenant_id,
    ):
        catalog.customization_rows.append(
            {"id": row["id"], "target": str(row["target"]), "kind": str(row["kind"])}
        )
    for row in await connection.fetch(
        "select name from meta.installed_module where state = 'installed'"
    ):
        catalog.installed_modules.add(str(row["name"]))
    return catalog


def _resolve_entity(target: str, entities: set[str]) -> str | None:
    """Longest-prefix entity match for a customization target (§8)."""
    candidates = [key for key in entities if target == key or target.startswith(key + ".")]
    return max(candidates, key=len) if candidates else None


def _liveness(
    catalog: _Catalog, *, kind: str, target: str, payload: Any
) -> tuple[str | None, str | None]:
    """Return ``(entity_key, orphan_reason)`` for a customization target.

    Mirrors ``find_orphan_reason`` so apply skips exactly what the upgrade
    hook would flag, instead of failing the whole layer on a target the
    deployment no longer has.
    """
    from erp_core.metadata.customizations import find_orphan_reason

    entity_key = _resolve_entity(target, catalog.entities)
    reason = find_orphan_reason(
        kind=kind,
        target=target,
        payload=payload if isinstance(payload, Mapping) else None,
        entity_active=entity_key is not None,
        active_fields=catalog.fields_by_entity.get(entity_key or "", set()),
        active_views=catalog.views,
    )
    return entity_key, reason


async def _base_document(ctx: ApplyContext, catalog: _Catalog, entity_key: str) -> CompiledEntity:
    """Compile an entity without any tenant customization (validation base).

    Cached per apply: every property override and view patch of one entity
    validates against the same base, exactly like the admin endpoints'
    update paths (which compile skipping the row being replaced).
    """
    cached = catalog._base_docs.get(entity_key)
    if cached is not None:
        return cached
    document, _etag = await get_compiled_entity(
        EngineTransaction(ctx.connection),
        tenant_id=ctx.tenant_id,
        entity_key=entity_key,
        skip_customization_ids=catalog.customization_ids,
    )
    catalog._base_docs[entity_key] = document
    return document


async def _check_workflow(
    ctx: ApplyContext, catalog: _Catalog, *, entity_key: str, payload: Any
) -> None:
    """Hold a workflow to the designer's rules, the tenant's custom fields included."""
    from erp_core.metadata.workflows import check_tenant_workflow

    module_workflow = (await _base_document(ctx, catalog, entity_key)).workflow
    document, _etag = await get_compiled_entity(
        EngineTransaction(ctx.connection), tenant_id=ctx.tenant_id, entity_key=entity_key
    )
    check_tenant_workflow(
        payload,
        entity_key=entity_key,
        base=module_workflow,
        field_names={item.name for item in document.fields},
        submittable=document.is_submittable,
        source=f"config apply (workflow on {entity_key!r})",
    )


def _wrap_patch_error(exc: Exception, *, field_name: str) -> errors.ValidationError:
    return errors.ValidationError(
        str(exc), field_errors=[{"field": field_name, "message": str(exc)}]
    )


# ---------------------------------------------------------------------------
# Kind: customizations (every kind in meta.customization, §8 layer 3).
# ---------------------------------------------------------------------------


async def _export_customizations(
    connection: EngineConnection, tenant_id: UUID
) -> list[dict[str, Any]]:
    rows = await connection.fetch(
        "select target, kind, payload, is_orphaned from meta.customization where tenant_id = $1",
        tenant_id,
    )
    items = [
        {
            "target": str(row["target"]),
            "kind": str(row["kind"]),
            "payload": _coerce_json(row["payload"]),
            "orphaned": bool(row["is_orphaned"]),
        }
        for row in rows
    ]
    items.sort(
        key=lambda item: (
            item["target"],
            item["kind"],
            hash_canonical(item["payload"]),
        )
    )
    return items


def _fingerprint_customization(data: Mapping[str, Any]) -> str:
    return hash_canonical(
        {"target": data.get("target"), "kind": data.get("kind"), "payload": data.get("payload")}
    )


def _refuse_on_row(
    document: CompiledEntity, custom_field: Mapping[str, Any], *, source: str
) -> None:
    """Refuse what a row type cannot take as a custom field."""
    if document.is_child and custom_field.get("name") in ROW_COLUMN_NAMES:
        message = f"name {custom_field['name']!r} is reserved on a row type"
        raise errors.ValidationError(
            f"{source}: custom_field {message}",
            field_errors=[{"field": "name", "message": message}],
        )
    if document.is_child and custom_field.get("type") in FILE_FIELD_TYPES:
        raise errors.ValidationError(
            f"{source}: custom_field {custom_field.get('name')!r} of type"
            f" {custom_field['type']!r} is not possible: files belong to a document,"
            " not to one of its rows. Put the field on the document",
            field_errors=[
                {"field": "type", "message": "files belong to a document, not to one of its rows"}
            ],
        )


async def _check_default(
    ctx: ApplyContext,
    catalog: _Catalog,
    *,
    entity_key: str,
    target: str,
    kind: str,
    payload: Mapping[str, Any],
) -> None:
    """Hold a default that the item sets to its field's type, and on a link to a link's rule.

    That is the ``default`` of a custom field and a ``default`` override of a
    module's field. A link that is stored already is not looked at again.
    """
    name = str(payload.get("name" if kind == "custom_field" else "field"))
    if kind == "custom_field":
        fieldtype = payload.get("type")
        # An unknown type is for the validation of the whole payload to refuse.
        if isinstance(fieldtype, str) and fieldtype in FIELD_TYPES:
            choices = select_choices(payload.get("options"))
            problem = default_problem(fieldtype, payload.get("default"), choices)
            if problem is not None:
                message = f"custom_field {name!r} default: {problem}"
                raise errors.ValidationError(
                    f"config apply ({kind} on {target!r}): {message}",
                    field_errors=[{"field": "default", "message": message}],
                )
        if fieldtype != "link":
            return
        link, value = new_link_field(payload), payload.get("default")
    elif kind == "property_override" and payload.get("property") == "default":
        document = await _base_document(ctx, catalog, entity_key)
        found = next((item for item in document.fields if item.name == name), None)
        if found is None:
            return
        problem = default_problem(found.type, payload.get("value"), select_choices(found.options))
        if problem is not None:
            message = f"default of {name!r}: {problem}"
            raise errors.ValidationError(
                f"config apply ({kind} on {target!r}): {message}",
                field_errors=[{"field": "value", "message": message}],
            )
        if found.type != "link":
            return
        link, value = found, payload.get("value")
    else:
        return
    if value is None:
        return
    rows = await ctx.connection.fetch(
        "select payload from meta.customization where tenant_id = $1 and target = $2 and kind = $3",
        ctx.tenant_id,
        target,
        kind,
    )
    for row in rows:
        old = _coerce_json(row["payload"])
        if kind == "custom_field":
            same = old.get("name") == name and old.get("target") == payload.get("target")
            stored = old.get("default") if same else None
        else:
            same = old.get("field") == name and old.get("property") == "default"
            stored = old.get("value") if same else None
        if same and not changed_values({name: value}, {name: stored}):
            return
    document = await _base_document(ctx, catalog, entity_key)
    await check_links(
        ctx,
        document.model_copy(update={"fields": [link]}),
        {name: value},
        source=f"config apply ({kind} on {target!r})",
    )


async def _check_customization(ctx: ApplyContext, data: Mapping[str, Any]) -> None:
    """Refuse in the dry run what depends on what no earlier layer changes."""
    target, kind = str(data.get("target")), str(data.get("kind"))
    payload = data.get("payload")
    if kind not in ("custom_field", "property_override") or not isinstance(payload, Mapping):
        return
    catalog = await _load_catalog(ctx.connection, ctx.tenant_id)
    entity_key = _resolve_entity(target, catalog.entities)
    if entity_key is None:
        return  # apply skips an item whose entity is gone
    if kind == "custom_field" and (
        payload.get("type") in FILE_FIELD_TYPES or payload.get("name") in ROW_COLUMN_NAMES
    ):
        document = await _base_document(ctx, catalog, entity_key)
        _refuse_on_row(document, payload, source=f"config apply (custom_field on {target!r})")
    await _check_default(
        ctx, catalog, entity_key=entity_key, target=target, kind=kind, payload=payload
    )


async def _validate_customization(
    ctx: ApplyContext, catalog: _Catalog, *, target: str, kind: str, payload: Any
) -> str | None:
    """Run the kind's normal validators; returns an orphan reason when skipped.

    Every check mirrors the admin write path for the same kind
    (``apps/api/src/erp_api/customization.py`` for fields, layout and
    overrides, ``theme.py`` for themes, the permission ceiling in
    ``customizations.check_permission_ceiling``), so a hostile or invalid
    config cannot bypass validation, the permission ceiling or the
    theme/CSS rules. Returns ``None`` when the item applies, or the skip
    reason when the target is gone from this deployment.
    """
    from erp_core.metadata.customizations import (
        check_permission_ceiling,
        check_tightening,
        validate_customization_payload,
        validate_property_override_value,
    )

    source = f"config apply ({kind} on {target!r})"
    try:
        normalized = validate_customization_payload(kind, payload, source=source)
    except errors.ValidationError as exc:
        raise errors.ValidationError(str(exc), field_errors=exc.field_errors) from exc
    entity_key, orphan_reason = _liveness(catalog, kind=kind, target=target, payload=normalized)
    if orphan_reason is not None:
        return orphan_reason
    if entity_key is None:
        # Only entity-independent kinds reach here with no orphan reason
        # (``theme`` is tenant-scoped, never entity-bound); every other
        # kind reports a reason when its entity is gone.
        assert kind == "theme", f"config apply ({kind} on {target!r}) lost its entity"
    if kind == "custom_field":
        assert isinstance(normalized, Mapping)
        assert entity_key is not None  # entity-bound kinds always resolve above
        document = await _base_document(ctx, catalog, entity_key)
        names = {item.name for item in document.fields}
        if str(normalized["name"]) in names:
            raise errors.ValidationError(
                f"{source}: custom_field {normalized['name']!r} already exists on {entity_key!r}",
                field_errors=[{"field": "name", "message": "field already exists"}],
            )
        _refuse_on_row(document, normalized, source=source)
        await _check_default(
            ctx, catalog, entity_key=entity_key, target=target, kind=kind, payload=normalized
        )
    elif kind == "property_override":
        assert isinstance(normalized, Mapping)
        assert entity_key is not None  # entity-bound kinds always resolve above
        document = await _base_document(ctx, catalog, entity_key)
        prop = str(normalized["property"])
        value = normalized["value"]
        field_name = normalized.get("field")
        if field_name is None:
            return None  # entity label override; registry shape is the whole check
        base_field = next((item for item in document.fields if item.name == field_name), None)
        if base_field is None:
            raise errors.ValidationError(
                f"{source}: unknown field {field_name!r} on {entity_key!r}",
                field_errors=[{"field": "field", "message": "unknown field"}],
            )
        if base_field.storage == "custom" or base_field.module == "tenant":
            raise errors.ValidationError(
                f"{source}: field {field_name!r} is a custom field, not a module field",
                field_errors=[{"field": "field", "message": "custom fields cannot be overridden"}],
            )
        base_value = (
            (base_field.options or {}).get("max_length")
            if prop == "max_length"
            else getattr(base_field, prop, None)
        )
        try:
            validate_property_override_value(prop, value, source=source)
            check_tightening(prop, base_value, value, source=source)
        except errors.ValidationError as exc:
            raise errors.ValidationError(
                str(exc), field_errors=[{"field": "value", "message": str(exc)}]
            ) from exc
        except Exception as exc:
            raise _wrap_patch_error(exc, field_name="value") from exc
        await _check_default(
            ctx, catalog, entity_key=entity_key, target=target, kind=kind, payload=normalized
        )
    elif kind == "view_patch":
        from erp_core.metadata.patches import apply_view_patch

        raw_operations: Any = (
            normalized.get("operations") if isinstance(normalized, Mapping) else normalized
        )
        if not isinstance(raw_operations, list) or not all(
            isinstance(op, Mapping) for op in raw_operations
        ):
            raise errors.ValidationError(
                f"{source}: view_patch payload needs an 'operations' list",
                field_errors=[{"field": "operations", "message": "must be a non-empty list"}],
            )
        operations: list[dict[str, Any]] = [dict(op) for op in raw_operations]
        assert entity_key is not None  # entity-bound kinds always resolve above
        view = next(
            (
                item
                for item in (await _base_document(ctx, catalog, entity_key)).views.values()
                if item.key == target
            ),
            None,
        )
        if view is None:  # pragma: no cover - liveness already covers live views
            raise errors.ValidationError(
                f"{source}: unknown view {target!r} for {entity_key!r}",
                field_errors=[{"field": "target", "message": "unknown view"}],
            )
        try:
            apply_view_patch(
                {"key": view.key, "view_type": view.view_type, "layout": view.layout},
                operations,
                source=source,
            )
        except Exception as exc:
            raise _wrap_patch_error(exc, field_name="operations") from exc
    elif kind == "workflow":
        # Refused, not skipped: a file whose approvals cannot hold here must
        # not apply as if it had none (#424).
        await _check_workflow(ctx, catalog, entity_key=str(entity_key), payload=payload)
    elif kind == "naming_override":
        from erp_core.naming import validate_naming_rule

        if not isinstance(normalized, Mapping):
            raise errors.ValidationError(
                f"{source}: naming_override payload must be a mapping",
                field_errors=[{"field": "payload", "message": "must be a mapping"}],
            )
        try:
            naming_rule = validate_naming_rule(normalized, source=source)
        except errors.ValidationError as exc:
            raise errors.ValidationError(str(exc), field_errors=exc.field_errors) from exc
        assert entity_key is not None  # entity-bound kinds always resolve above
        field_names = {
            item.name for item in (await _base_document(ctx, catalog, entity_key)).fields
        }
        for name in naming_rule.pattern.field_names:
            if name not in field_names:
                raise errors.ValidationError(
                    f"{source}: unknown field {name!r} in naming series {naming_rule.series!r}",
                    field_errors=[{"field": "series", "message": f"unknown field {name!r}"}],
                )
    elif kind == "permission_rule":
        from erp_core.permissions import RIGHTS, _parse_tenant_permission_rule

        if not isinstance(normalized, Mapping):
            raise errors.ValidationError(
                f"{source}: permission_rule payload must be a mapping",
                field_errors=[{"field": "payload", "message": "must be a mapping"}],
            )
        try:
            perm_rule = _parse_tenant_permission_rule(normalized, source=source)
        except errors.ValidationError as exc:
            raise errors.ValidationError(str(exc), field_errors=exc.field_errors) from exc
        if target != perm_rule.entity_key:
            raise errors.ValidationError(
                f"{source}: permission_rule target {target!r} must equal its entity"
                f" {perm_rule.entity_key!r} or the rule never applies",
                field_errors=[{"field": "target", "message": "must equal the rule's entity"}],
            )
        column_for = {
            "read": "can_read",
            "write": "can_write",
            "create": "can_create",
            "delete": "can_delete",
            "submit": "can_submit",
            "cancel": "can_cancel",
            "amend": "can_amend",
            "email": "can_email",
            "export": "can_export",
            "print": "can_print",
            "share": "can_share",
            "set_user_permissions": "can_set_user_permissions",
        }
        row = await ctx.connection.fetchrow(
            "select "
            + ", ".join(f"{column} as {right}" for right, column in column_for.items())
            + " from meta.permission where entity_key = $1 and role = $2"
            " and permlevel = $3 and if_owner = $4 and is_active",
            perm_rule.entity_key,
            perm_rule.role,
            perm_rule.permlevel,
            perm_rule.if_owner,
        )
        granted = frozenset(right for right in RIGHTS if row is not None and bool(row[right]))
        check_permission_ceiling(
            granted,
            perm_rule.rights,
            entity_key=perm_rule.entity_key,
            role=perm_rule.role,
            source=source,
        )
    elif kind == "record_rule":
        from erp_core.permissions import _parse_tenant_record_rule

        if not isinstance(normalized, Mapping):
            raise errors.ValidationError(
                f"{source}: record_rule payload must be a mapping",
                field_errors=[{"field": "payload", "message": "must be a mapping"}],
            )
        try:
            record_rule = _parse_tenant_record_rule(normalized, source=source)
        except errors.ValidationError as exc:
            raise errors.ValidationError(str(exc), field_errors=exc.field_errors) from exc
        if target != record_rule.entity_key:
            raise errors.ValidationError(
                f"{source}: record_rule target {target!r} must equal its entity"
                f" {record_rule.entity_key!r} or the rule never applies",
                field_errors=[{"field": "target", "message": "must equal the rule's entity"}],
            )
    elif kind == "theme":
        from erp_core.metadata.theme import company_id_for_target, validate_theme_override

        company_id = company_id_for_target(target)
        if company_id is not None:
            # A company theme only applies where that company exists: a
            # config exported from a multi-company tenant skips its company
            # layers on import into a tenant without the company, instead of
            # leaving a dangling row no endpoint will ever serve.
            try:
                wanted = UUID(company_id)
            except ValueError:
                return f"company theme target {target!r} is not a company UUID"
            found = await ctx.connection.fetchval(
                "select 1 from core.company"
                " where tenant_id = $1 and id = $2 and deleted_at is null",
                ctx.tenant_id,
                wanted,
            )
            if found is None:
                return f"company {company_id!r} no longer exists"
        try:
            validate_theme_override(normalized)
        except errors.ValidationError as exc:
            raise errors.ValidationError(f"{source}: {exc}", field_errors=exc.field_errors) from exc
    return None


async def _custom_field_type_changed(
    ctx: ApplyContext, entity_key: str, *, old: Iterable[Any], new: Mapping[str, Any] | None = None
) -> bool:
    """Hold an apply to the rule for the values of a deleted or retyped custom field.

    ``old`` are the stored definitions it takes away, ``new`` the one it writes.
    Returns whether ``new`` brings back personal data (``check_new_field``).
    """
    from erp_core.metadata.custom_fields import check_new_field, field_deleted

    before = {
        (str(item.get("name")), str(item.get("type"))): item for item in map(_coerce_json, old)
    }
    after = set() if new is None else {(str(new["name"]), str(new["type"]))}
    for key in sorted(before.keys() - after):
        await field_deleted(
            ctx.connection,
            tenant_id=ctx.tenant_id,
            entity_key=entity_key,
            field=before[key],
            actor=ctx.actor,
        )
    personal = False
    for name, fieldtype in after - before.keys():
        personal = await check_new_field(
            ctx.connection,
            tenant_id=ctx.tenant_id,
            entity_key=entity_key,
            name=name,
            fieldtype=fieldtype,
        )
    return personal


def _still_personal(new: Mapping[str, Any], old: Mapping[str, Any]) -> dict[str, Any]:
    """The definition ``new``, with the flag of ``old`` if it does not say ``personal_data``.

    The flag protects people: it goes only when a file says ``false``.
    """
    kept = {"personal_data": old["personal_data"]} if "personal_data" in old else {}
    return {**kept, **new}


def _leave_open(desired: Mapping[str, Any], live: Mapping[str, Any]) -> Mapping[str, Any]:
    old, new = live.get("payload"), desired.get("payload")
    if desired.get("kind") != "custom_field" or not (
        isinstance(old, Mapping) and isinstance(new, Mapping)
    ):
        return desired
    return {**desired, "payload": _still_personal(new, old)}


async def _apply_customization(ctx: ApplyContext, data: Mapping[str, Any], action: str) -> str:
    from erp_core.metadata.custom_fields import one_field_per_name

    target = str(data["target"])
    kind = str(data["kind"])
    payload = data["payload"]
    catalog = await _load_catalog(ctx.connection, ctx.tenant_id)
    if action == "delete":
        # Delete by natural key: the row may have changed shape since
        # planning (same identifier, new payload), so payload equality
        # alone would miss it.
        rows = await ctx.connection.fetch(
            "select id, payload from meta.customization"
            " where tenant_id = $1 and target = $2 and kind = $3 order by id for update",
            ctx.tenant_id,
            target,
            kind,
        )
        candidates = [
            {"target": target, "kind": kind, "payload": _coerce_json(row["payload"])}
            for row in rows
        ]
        wanted = _customization_identifier({"target": target, "kind": kind, "payload": payload})
        assigned = identify("customizations", candidates)
        doomed = [
            row["id"]
            for index, row in enumerate(rows)
            if assigned[index] == wanted or _customization_identifier(candidates[index]) == wanted
        ]
        if doomed:
            await delete_where(
                ctx.connection, CUSTOMIZATION, {"id": In(doomed)}, tenant_id=ctx.tenant_id
            )
            if kind == "custom_field":
                await _custom_field_type_changed(
                    ctx, target, old=[row["payload"] for row in rows if row["id"] in doomed]
                )
        from erp_core.metadata.compiler import invalidate_cached_entity

        entity_key = _resolve_entity(target, catalog.entities)
        if entity_key is not None:
            invalidate_cached_entity(tenant_id=str(ctx.tenant_id), entity_key=entity_key)
        return "deleted"
    # Orphaned rows recorded at export revive when the target is live
    # again; otherwise they stay skipped, exactly like the compiler.
    skip_reason = await _validate_customization(
        ctx, catalog, target=target, kind=kind, payload=payload
    )
    if skip_reason is not None:
        return f"skipped: {skip_reason}"
    rows = await ctx.connection.fetch(
        "select id, payload, created_at from meta.customization"
        " where tenant_id = $1 and target = $2 and kind = $3 order by id for update",
        ctx.tenant_id,
        target,
        kind,
    )
    candidates = [
        {"target": target, "kind": kind, "payload": _coerce_json(row["payload"])} for row in rows
    ]
    wanted = _customization_identifier({"target": target, "kind": kind, "payload": payload})
    matched = [
        row
        for row, candidate_id in zip(rows, identify("customizations", candidates), strict=True)
        if candidate_id == wanted
    ]
    if not matched:
        # Dedup suffixes shift while a layer is half-applied; the natural
        # key always names the same rows, so fall back to it.
        matched = [
            row
            for row, candidate in zip(rows, candidates, strict=True)
            if _customization_identifier(candidate) == wanted
        ]
    if matched:
        await delete_where(
            ctx.connection,
            CUSTOMIZATION,
            {"id": In([row["id"] for row in matched])},
            tenant_id=ctx.tenant_id,
        )
    since: dict[str, Any] = {}
    if kind == "custom_field":
        personal = await _custom_field_type_changed(
            ctx, target, old=[row["payload"] for row in matched], new=payload
        )
        for row in matched:
            payload = _still_personal(payload, _coerce_json(row["payload"]))
        if personal:
            payload = _still_personal(payload, {"personal_data": True})
        # The same field stays as old as it is; its values in the history are its own.
        for row in matched:
            if _coerce_json(row["payload"]).get("type") == payload.get("type"):
                since["created_at"] = row["created_at"]
    with one_field_per_name(str(payload.get("name"))):
        await insert(
            ctx.connection,
            CUSTOMIZATION,
            {
                "target": target,
                "kind": kind,
                "payload": json.dumps(payload, sort_keys=True, default=str),
                "created_by": ctx.actor,
                **since,
            },
            tenant_id=ctx.tenant_id,
        )
    from erp_core.metadata.compiler import invalidate_cached_entity

    entity_key = _resolve_entity(target, catalog.entities)
    if entity_key is not None:
        invalidate_cached_entity(tenant_id=str(ctx.tenant_id), entity_key=entity_key)
    return "updated" if action == "update" else "created"


# ---------------------------------------------------------------------------
# Kind: roles (core.role definitions, never assignments).
# ---------------------------------------------------------------------------


def _check_role_name(name: Any) -> str:
    if not isinstance(name, str) or not (_ROLE_NAME_MIN <= len(name) <= _ROLE_NAME_MAX):
        raise errors.ValidationError(
            f"role name must be {_ROLE_NAME_MIN}..{_ROLE_NAME_MAX} characters, got {name!r}",
            field_errors=[{"field": "name", "message": "must be 1..100 characters"}],
        )
    return name


async def _export_roles(connection: EngineConnection, tenant_id: UUID) -> list[dict[str, Any]]:
    rows = await connection.fetch(
        "select name, description from core.role where tenant_id = $1 order by name", tenant_id
    )
    return [{"name": str(row["name"]), "description": row["description"]} for row in rows]


async def _apply_role(ctx: ApplyContext, data: Mapping[str, Any], action: str) -> str:
    name = _check_role_name(data.get("name"))
    description = data.get("description")
    if description is not None and not isinstance(description, str):
        raise errors.ValidationError(
            f"role {name!r} description must be a string or null",
            field_errors=[{"field": "description", "message": "must be a string or null"}],
        )
    if action == "delete":
        if name == "Administrator":
            raise errors.ValidationError(
                "the Administrator role cannot be removed while its tenant exists",
                field_errors=[{"field": "name", "message": "the Administrator role is protected"}],
            )
        deleted = await delete_where(ctx.connection, ROLE, {"name": name}, tenant_id=ctx.tenant_id)
        if not deleted:
            return "skipped: role already absent"
        return "deleted"
    existing = await ctx.connection.fetchval(
        "select id from core.role where tenant_id = $1 and name = $2", ctx.tenant_id, name
    )
    if existing is None:
        await insert(
            ctx.connection,
            ROLE,
            {"name": name, "description": description},
            tenant_id=ctx.tenant_id,
        )
        return "created"
    await update(
        ctx.connection, ROLE, existing, {"description": description}, tenant_id=ctx.tenant_id
    )
    return "updated"


# ---------------------------------------------------------------------------
# Kind: role profiles (bundles of roles, never user assignments).
# ---------------------------------------------------------------------------


async def _export_role_profiles(
    connection: EngineConnection, tenant_id: UUID
) -> list[dict[str, Any]]:
    rows = await connection.fetch(
        "select p.name as profile, p.description, r.name as role"
        " from core.role_profile p"
        " left join core.role_profile_role pr on pr.profile_id = p.id"
        " and pr.tenant_id = p.tenant_id"
        " left join core.role r on r.id = pr.role_id and r.tenant_id = p.tenant_id"
        " where p.tenant_id = $1 order by p.name, r.name",
        tenant_id,
    )
    profiles: dict[str, dict[str, Any]] = {}
    for row in rows:
        entry = profiles.setdefault(
            str(row["profile"]), {"name": str(row["profile"]), "description": row["description"]}
        )
        entry.setdefault("roles", [])
        if row["role"] is not None:
            entry["roles"].append(str(row["role"]))
    items = [
        {"name": name, "description": entry["description"], "roles": sorted(entry["roles"])}
        for name, entry in profiles.items()
    ]
    items.sort(key=lambda item: str(item["name"]))
    return items


def _fingerprint_profile(data: Mapping[str, Any]) -> str:
    return hash_canonical(
        {
            "name": data.get("name"),
            "description": data.get("description"),
            "roles": sorted(data.get("roles") or []),
            "blocked_modules": sorted(data.get("blocked_modules") or []),
        }
    )


async def _resolve_role_ids(ctx: ApplyContext, *, profile: str, roles: Any) -> list[UUID]:
    if not isinstance(roles, list) or not all(isinstance(item, str) for item in roles):
        raise errors.ValidationError(
            f"role profile {profile!r} roles must be a list of role names",
            field_errors=[{"field": "roles", "message": "must be a list of role names"}],
        )
    rows = await ctx.connection.fetch(
        "select id, name from core.role where tenant_id = $1 and name = any($2)",
        ctx.tenant_id,
        list(roles),
    )
    found = {str(row["name"]): UUID(str(row["id"])) for row in rows}
    missing = [name for name in roles if name not in found]
    if missing:
        raise errors.ValidationError(
            f"role profile {profile!r} bundles unknown roles: {', '.join(sorted(missing))}"
            " (import the roles kind first)",
            field_errors=[
                {"field": "roles", "message": f"unknown roles: {', '.join(sorted(missing))}"}
            ],
        )
    return [found[name] for name in roles]


async def _apply_role_profile(ctx: ApplyContext, data: Mapping[str, Any], action: str) -> str:
    name = _check_role_name(data.get("name"))
    description = data.get("description")
    if description is not None and not isinstance(description, str):
        raise errors.ValidationError(
            f"role profile {name!r} description must be a string or null",
            field_errors=[{"field": "description", "message": "must be a string or null"}],
        )
    # The administrator lock before any row lock, like the access routes: a
    # profile change can remove derived administrator grants.
    await lock_admin_roles(ctx.connection, ctx.tenant_id)
    if action == "delete":
        deleted = await delete_where(
            ctx.connection, ROLE_PROFILE, {"name": name}, tenant_id=ctx.tenant_id
        )
        if not deleted:
            return "skipped: profile already absent"
        return "deleted"
    role_ids = await _resolve_role_ids(ctx, profile=name, roles=data.get("roles", []))
    profile_id = await ctx.connection.fetchval(
        "select id from core.role_profile where tenant_id = $1 and name = $2", ctx.tenant_id, name
    )
    outcome = "created"
    if profile_id is None:
        row = await insert(
            ctx.connection,
            ROLE_PROFILE,
            {"name": name, "description": description},
            tenant_id=ctx.tenant_id,
        )
        profile_id = row["id"]
    else:
        await update(
            ctx.connection,
            ROLE_PROFILE,
            profile_id,
            {"description": description},
            tenant_id=ctx.tenant_id,
        )
        outcome = "updated"
    await set_profile_roles(ctx.connection, profile_id, role_ids, tenant_id=ctx.tenant_id)
    return outcome


# ---------------------------------------------------------------------------
# Kind: module profiles (blocked modules, never user assignments).
# ---------------------------------------------------------------------------


async def _export_module_profiles(
    connection: EngineConnection, tenant_id: UUID
) -> list[dict[str, Any]]:
    rows = await connection.fetch(
        "select name, description, blocked_modules from core.module_profile"
        " where tenant_id = $1 order by name",
        tenant_id,
    )
    return [
        {
            "name": str(row["name"]),
            "description": row["description"],
            "blocked_modules": sorted(str(item) for item in (row["blocked_modules"] or [])),
        }
        for row in rows
    ]


def _check_blocked_modules(profile: str, raw: Any) -> list[str]:
    if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
        raise errors.ValidationError(
            f"module profile {profile!r} blocked_modules must be a list of module names",
            field_errors=[{"field": "blocked_modules", "message": "must be a list of names"}],
        )
    for name in raw:
        if _MODULE_NAME.match(name) is None:
            raise errors.ValidationError(
                f"module profile {profile!r} blocks invalid module name {name!r}",
                field_errors=[{"field": "blocked_modules", "message": f"invalid name {name!r}"}],
            )
    return sorted(set(raw))


async def _apply_module_profile(ctx: ApplyContext, data: Mapping[str, Any], action: str) -> str:
    name = _check_role_name(data.get("name"))
    description = data.get("description")
    if description is not None and not isinstance(description, str):
        raise errors.ValidationError(
            f"module profile {name!r} description must be a string or null",
            field_errors=[{"field": "description", "message": "must be a string or null"}],
        )
    if action == "delete":
        deleted = await delete_where(
            ctx.connection, MODULE_PROFILE, {"name": name}, tenant_id=ctx.tenant_id
        )
        if not deleted:
            return "skipped: profile already absent"
        return "deleted"
    blocked = _check_blocked_modules(name, data.get("blocked_modules", []))
    profile_id = await ctx.connection.fetchval(
        "select id from core.module_profile where tenant_id = $1 and name = $2", ctx.tenant_id, name
    )
    if profile_id is None:
        await insert(
            ctx.connection,
            MODULE_PROFILE,
            {"name": name, "description": description, "blocked_modules": blocked},
            tenant_id=ctx.tenant_id,
        )
        return "created"
    await update(
        ctx.connection,
        MODULE_PROFILE,
        profile_id,
        {"description": description, "blocked_modules": blocked},
        tenant_id=ctx.tenant_id,
    )
    return "updated"


# ---------------------------------------------------------------------------
# Kind: settings (singleton entity documents).
# ---------------------------------------------------------------------------

#: Columns every entity table owns that never count as configuration:
#: identity, tenancy, lifecycle state and audit trail (§6.2). ``name`` is
#: excluded too: singleton names are deterministic (the fixed naming
#: series), so apply re-derives the name from the compiled naming rule
#: instead of copying it.
_SETTINGS_VOLATILE_COLUMNS: Final = frozenset(
    {
        "id",
        "tenant_id",
        "name",
        "docstatus",
        "workflow_state",
        "owner_id",
        "created_at",
        "created_by",
        "modified_at",
        "modified_by",
        "version",
        "deleted_at",
    }
)


def _split_table(table_name: str) -> tuple[str, str]:
    schema, dot, table = table_name.partition(".")
    if not dot or not schema or not table:
        raise errors.ValidationError(
            f"singleton entity table {table_name!r} must look like 'schema.table'",
            field_errors=[{"field": "table", "message": "must look like 'schema.table'"}],
        )
    if not re.match(r"^[a-z_][a-z0-9_]*$", schema) or not re.match(r"^[a-z_][a-z0-9_]*$", table):
        raise errors.ValidationError(
            f"singleton entity table {table_name!r} is not a plain schema.table name",
            field_errors=[{"field": "table", "message": "unsafe table name"}],
        )
    return schema, table


def _normalize_setting_value(value: Any) -> Any:
    """Make a stored column value YAML-safe (datetimes, decimals, UUIDs)."""
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, memoryview):
        return bytes(value).hex()
    if isinstance(value, dict):
        return {str(key): _normalize_setting_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_normalize_setting_value(item) for item in value]
    return value


async def _singleton_tables(connection: EngineConnection) -> list[dict[str, Any]]:
    rows = await connection.fetch(
        "select key, table_name from meta.entity where is_singleton and is_active order by key"
    )
    return [{"key": str(row["key"]), "table": str(row["table_name"])} for row in rows]


async def _deleted_custom_fields(
    connection: EngineConnection, tenant_id: UUID, entity_key: str
) -> set[str]:
    """The deleted custom fields whose values an entity's rows may still have.

    They are no settings: an export leaves them out, an apply leaves them alone.
    """
    rows = await connection.fetch(
        "select name from meta.deleted_custom_field where tenant_id = $1 and target = $2",
        tenant_id,
        entity_key,
    )
    return {str(row["name"]) for row in rows}


async def _export_settings(connection: EngineConnection, tenant_id: UUID) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for singleton in await _singleton_tables(connection):
        schema, table = _split_table(singleton["table"])
        columns = await connection.fetch(
            "select column_name, data_type from information_schema.columns"
            " where table_schema = $1 and table_name = $2",
            schema,
            table,
        )
        types = {str(row["column_name"]): str(row["data_type"]) for row in columns}
        if "tenant_id" not in types:
            continue
        quoted = ", ".join(f'"{name}"' for name in types)
        row = await connection.fetchrow(
            f'select {quoted} from "{schema}"."{table}" where tenant_id = $1', tenant_id
        )
        if row is None:
            continue  # lazily created on first read (§20): defaults need no export
        values = {}
        for name in types:
            if name in _SETTINGS_VOLATILE_COLUMNS:
                continue
            raw = row[name]
            # asyncpg returns JSONB as text without a codec: parse jsonb
            # columns back into mappings so exports round-trip as mappings.
            if types[name] == "jsonb" and isinstance(raw, str):
                try:
                    raw = json.loads(raw)
                except json.JSONDecodeError as exc:
                    raise errors.IntegrationError(
                        f"Stored settings column {name!r} is not valid JSON"
                    ) from exc
            values[name] = _normalize_setting_value(raw)
        if isinstance(values.get("custom"), Mapping):
            gone = await _deleted_custom_fields(connection, tenant_id, singleton["key"])
            values["custom"] = {k: v for k, v in values["custom"].items() if k not in gone}
        items.append({"entity": singleton["key"], "values": values})
    return items


def _check_setting_value(
    *, entity_key: str, field_name: str, compiled: Any, value: Any, source: str
) -> None:
    """Validate one settings value against its compiled field (write-model rules).

    Mirrors the scalar checks the settings endpoint derives its write model
    from (``erp_api.models.WriteSpec`` over the same compiled fields):
    unknown fields rejected, required fields non-null, scalars type-checked,
    select values inside their choices, links as UUIDs. Table, computed and
    read-only fields are server-managed and never part of an export.
    """
    if value is None:
        if compiled.required:
            raise errors.ValidationError(
                f"{source}: field {field_name!r} is required",
                field_errors=[{"field": field_name, "message": "required"}],
            )
        return
    field_type = compiled.type
    if field_type in (
        "data",
        "text",
        "small_text",
        "long_text",
        "code",
        "password",
        "select",
        "dynamic_link",
    ):
        if not isinstance(value, str):
            raise errors.ValidationError(
                f"{source}: field {field_name!r} must be a string",
                field_errors=[{"field": field_name, "message": "must be a string"}],
            )
        if field_type == "select":
            options = compiled.options or {}
            choices = options.get("choices", options.get("options"))
            if isinstance(choices, list) and choices and value not in choices:
                raise errors.ValidationError(
                    f"{source}: field {field_name!r} must be one of {choices!r}",
                    field_errors=[{"field": field_name, "message": "not an allowed choice"}],
                )
    elif field_type == "int":
        if not isinstance(value, int) or isinstance(value, bool):
            raise errors.ValidationError(
                f"{source}: field {field_name!r} must be an integer",
                field_errors=[{"field": field_name, "message": "must be an integer"}],
            )
    elif field_type in ("decimal", "currency", "float", "percent", "quantity"):
        if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
            raise errors.ValidationError(
                f"{source}: field {field_name!r} must be a number",
                field_errors=[{"field": field_name, "message": "must be a number"}],
            )
        try:
            Decimal(str(value))
        except Exception as exc:
            raise errors.ValidationError(
                f"{source}: field {field_name!r} is not a valid decimal: {value!r}",
                field_errors=[{"field": field_name, "message": "not a valid decimal"}],
            ) from exc
    elif field_type == "check":
        if type(value) is not bool:
            raise errors.ValidationError(
                f"{source}: field {field_name!r} must be true or false",
                field_errors=[{"field": field_name, "message": "must be true or false"}],
            )
    elif field_type in ("date", "datetime", "time"):
        if not isinstance(value, str):
            raise errors.ValidationError(
                f"{source}: field {field_name!r} must be an ISO date string",
                field_errors=[{"field": field_name, "message": "must be an ISO date string"}],
            )
        try:
            if field_type == "date":
                date.fromisoformat(value)
            elif field_type == "datetime":
                datetime.fromisoformat(value)
            else:
                time.fromisoformat(value)
        except ValueError as exc:
            raise errors.ValidationError(
                f"{source}: field {field_name!r} is not a valid {field_type}: {value!r}",
                field_errors=[{"field": field_name, "message": "invalid date/time"}],
            ) from exc
    elif field_type == "link":
        try:
            UUID(str(value))
        except ValueError as exc:
            raise errors.ValidationError(
                f"{source}: field {field_name!r} must be a document UUID",
                field_errors=[{"field": field_name, "message": "must be a UUID"}],
            ) from exc
    _ = entity_key  # the source already names the entity; kept for error symmetry


def _column_for_value(
    *, column_types: Mapping[str, str], column: str, value: Any, source: str
) -> Any:
    """Coerce an exported YAML scalar back to its Postgres column type."""
    dtype = column_types.get(column, "")
    if value is None:
        return None
    if dtype in ("integer", "smallint", "bigint"):
        if isinstance(value, bool) or not isinstance(value, int):
            raise errors.ValidationError(
                f"{source}: column {column!r} must be an integer",
                field_errors=[{"field": column, "message": "must be an integer"}],
            )
        return value
    if dtype == "boolean":
        if type(value) is not bool:
            raise errors.ValidationError(
                f"{source}: column {column!r} must be true or false",
                field_errors=[{"field": column, "message": "must be true or false"}],
            )
        return value
    if dtype in ("numeric", "double precision", "real"):
        try:
            return Decimal(str(value))
        except Exception as exc:
            raise errors.ValidationError(
                f"{source}: column {column!r} is not a number: {value!r}",
                field_errors=[{"field": column, "message": "not a number"}],
            ) from exc
    if dtype == "uuid":
        try:
            return UUID(str(value))
        except ValueError as exc:
            raise errors.ValidationError(
                f"{source}: column {column!r} must be a UUID",
                field_errors=[{"field": column, "message": "must be a UUID"}],
            ) from exc
    if dtype == "date":
        try:
            return date.fromisoformat(str(value))
        except ValueError as exc:
            raise errors.ValidationError(
                f"{source}: column {column!r} is not a valid date",
                field_errors=[{"field": column, "message": "invalid date"}],
            ) from exc
    if dtype in ("timestamp with time zone", "timestamp without time zone"):
        try:
            return datetime.fromisoformat(str(value))
        except ValueError as exc:
            raise errors.ValidationError(
                f"{source}: column {column!r} is not a valid timestamp",
                field_errors=[{"field": column, "message": "invalid timestamp"}],
            ) from exc
    if dtype == "time without time zone":
        try:
            return time.fromisoformat(str(value))
        except ValueError as exc:
            raise errors.ValidationError(
                f"{source}: column {column!r} is not a valid time",
                field_errors=[{"field": column, "message": "invalid time"}],
            ) from exc
    if dtype == "jsonb":
        return value if value is None else json.loads(json.dumps(value, default=str))
    if dtype == "ARRAY":
        if not isinstance(value, list):
            raise errors.ValidationError(
                f"{source}: column {column!r} must be a list",
                field_errors=[{"field": column, "message": "must be a list"}],
            )
        return list(value)
    if dtype.startswith(("timestamp", "time")):
        return str(value)
    if not isinstance(value, str):
        return json.loads(json.dumps(value, default=str))
    return value


def _flat_settings(values: Mapping[str, Any]) -> dict[str, Any]:
    """Settings values by field name: those under ``custom`` beside the others."""
    custom = values.get("custom")
    flat = {str(name): value for name, value in values.items() if str(name) != "custom"}
    if isinstance(custom, Mapping):
        flat |= {str(name): value for name, value in custom.items()}
    return flat


async def _check_setting_links(
    ctx: ApplyContext,
    document: CompiledEntity,
    *,
    table: str,
    values: Mapping[str, Any],
    source: str,
) -> None:
    """Hold the links that a settings item changes to the rule of a saved form."""
    schema, name = _split_table(table)
    row = await ctx.connection.fetchrow(
        f'select * from "{schema}"."{name}" where tenant_id = $1', ctx.tenant_id
    )
    stored = dict(row) if row is not None else {}
    stored_custom = _coerce_json(stored.pop("custom", None)) or {}
    stored |= stored_custom
    sent = _flat_settings(values)
    if isinstance(values.get("custom"), Mapping):
        # An apply writes ``custom`` as a whole: what the file leaves out is emptied.
        sent = dict.fromkeys(stored_custom) | sent
    changed = changed_values(sent, stored)
    if changed:
        await check_links(ctx, document, changed, source=source, existing=stored)


async def _check_settings(ctx: ApplyContext, data: Mapping[str, Any]) -> None:
    """Refuse in the dry run a link that the apply would refuse.

    A custom field that the same file adds is not there yet, but it is there when
    the settings are applied, so it is taken from the file.
    """
    entity_key, values = data.get("entity"), data.get("values")
    if not isinstance(entity_key, str) or not isinstance(values, Mapping):
        return  # apply says what is wrong with the item
    row = await ctx.connection.fetchrow(
        "select table_name, is_singleton from meta.entity where key = $1 and is_active",
        entity_key,
    )
    if row is None or not row["is_singleton"]:
        return
    document, _etag = await get_compiled_entity(
        EngineTransaction(ctx.connection), tenant_id=ctx.tenant_id, entity_key=entity_key
    )
    known = {item.name for item in document.fields}
    added = [
        new_link_field(item["payload"])
        for item in ctx.file.get("customizations", ())
        if item.get("kind") == "custom_field"
        and item.get("target") == entity_key
        and isinstance(item.get("payload"), Mapping)
        and item["payload"].get("type") in ("link", "dynamic_link")
        and item["payload"].get("name") not in known
    ]
    await _check_setting_links(
        ctx,
        document.model_copy(update={"fields": [*document.fields, *added]}),
        table=str(row["table_name"]),
        values=values,
        source=f"config apply (settings {entity_key!r})",
    )


async def _apply_settings(ctx: ApplyContext, data: Mapping[str, Any], action: str) -> str:
    if action == "delete":
        # Singleton documents are never deleted: a prune that names one is
        # a no-op for this item, not a layer failure.
        return "skipped: settings documents are never pruned"
    entity_key = data.get("entity")
    values = data.get("values")
    if not isinstance(entity_key, str) or not entity_key:
        raise errors.ValidationError(
            "settings item needs a non-empty 'entity'",
            field_errors=[{"field": "entity", "message": "must be a non-empty string"}],
        )
    if not isinstance(values, Mapping) or not values:
        raise errors.ValidationError(
            f"settings {entity_key!r} needs a non-empty 'values' mapping",
            field_errors=[{"field": "values", "message": "must be a non-empty mapping"}],
        )
    source = f"config apply (settings {entity_key!r})"
    row = await ctx.connection.fetchrow(
        "select key, table_name from meta.entity where key = $1 and is_active", entity_key
    )
    if row is None or not bool(
        await ctx.connection.fetchval(
            "select is_singleton from meta.entity where key = $1", entity_key
        )
    ):
        raise errors.ValidationError(
            f"{source}: {entity_key!r} is not an active singleton entity in the target",
            field_errors=[{"field": "entity", "message": "not a singleton entity"}],
        )
    schema, table = _split_table(str(row["table_name"]))
    document, _etag = await get_compiled_entity(
        EngineTransaction(ctx.connection), tenant_id=ctx.tenant_id, entity_key=entity_key
    )
    naming = document.naming if isinstance(document.naming, dict) else {}
    series = naming.get("series")
    document_name = (
        str(series) if isinstance(series, str) and series.strip() else entity_key.replace(".", "-")
    )
    by_name = {item.name: item for item in document.fields}
    for name, value in values.items():
        compiled = by_name.get(str(name))
        if str(name) == "custom":
            if not isinstance(value, Mapping):
                raise errors.ValidationError(
                    f"{source}: 'custom' must be a mapping",
                    field_errors=[{"field": "custom", "message": "must be a mapping"}],
                )
            for custom_name, custom_value in value.items():
                custom_field = by_name.get(str(custom_name))
                if custom_field is None or custom_field.storage != "custom":
                    raise errors.ValidationError(
                        f"{source}: unknown custom field {custom_name!r}",
                        field_errors=[{"field": str(custom_name), "message": "unknown field"}],
                    )
                _check_setting_value(
                    entity_key=entity_key,
                    field_name=str(custom_name),
                    compiled=custom_field,
                    value=custom_value,
                    source=source,
                )
            continue
        if compiled is None:
            raise errors.ValidationError(
                f"{source}: unknown field {name!r}",
                field_errors=[{"field": str(name), "message": "unknown field"}],
            )
        if (
            compiled.type in ("table", "computed")
            or compiled.read_only
            or compiled.storage not in ("column", "custom")
        ):
            raise errors.ValidationError(
                f"{source}: field {name!r} is server-managed and cannot be set",
                field_errors=[{"field": str(name), "message": "server-managed field"}],
            )
        if compiled.storage == "custom":
            raise errors.ValidationError(
                f"{source}: custom field {name!r} belongs inside the 'custom' mapping",
                field_errors=[{"field": str(name), "message": "belongs in 'custom'"}],
            )
        _check_setting_value(
            entity_key=entity_key,
            field_name=str(name),
            compiled=compiled,
            value=value,
            source=source,
        )
    await _check_setting_links(
        ctx, document, table=str(row["table_name"]), values=values, source=source
    )
    columns = await ctx.connection.fetch(
        "select column_name, data_type from information_schema.columns"
        " where table_schema = $1 and table_name = $2",
        schema,
        table,
    )
    column_types = {str(item["column_name"]): str(item["data_type"]) for item in columns}
    assignments: dict[str, Any] = {}
    for name, value in values.items():
        if str(name) == "custom":
            stored = await ctx.connection.fetchval(
                f'select custom from "{schema}"."{table}" where tenant_id = $1', ctx.tenant_id
            )
            gone = await _deleted_custom_fields(ctx.connection, ctx.tenant_id, entity_key)
            kept = {k: v for k, v in (_coerce_json(stored) or {}).items() if k in gone}
            assignments["custom"] = json.dumps({**kept, **value}, sort_keys=True, default=str)
            continue
        if str(name) not in column_types or str(name) in _SETTINGS_VOLATILE_COLUMNS:
            raise errors.ValidationError(
                f"{source}: field {name!r} has no writable column in the target",
                field_errors=[{"field": str(name), "message": "no writable column"}],
            )
        assignments[str(name)] = _column_for_value(
            column_types=column_types, column=str(name), value=value, source=source
        )
    assignments["name"] = document_name
    names = sorted(assignments)
    singleton = Table(
        f"{schema}.{table}",
        columns=(*names, "created_by", "modified_at", "version"),
        tenant_column="tenant_id",
        register=False,
    )
    try:
        await upsert(
            ctx.connection,
            singleton,
            {**{name: assignments[name] for name in names}, "created_by": ctx.actor},
            conflict=["tenant_id"],
            update={
                **dict.fromkeys(names, Excluded()),
                "modified_at": NOW,
                "version": Increment(1),
            },
            tenant_id=ctx.tenant_id,
        )
    except Exception as exc:
        message = str(exc)
        if "no unique or exclusion constraint" in message or "there is no unique" in message:
            raise errors.ValidationError(
                f"{source}: the target table enforces no singleton contract"
                " (it has no unique index on the tenant; its entity needs 'singleton: true')",
                field_errors=[{"field": "entity", "message": "target is not a real singleton"}],
            ) from exc
        raise
    return "updated" if action == "update" else "created"


# ---------------------------------------------------------------------------
# Kind: modules (per-tenant enablement flags).
# ---------------------------------------------------------------------------


async def _export_modules(connection: EngineConnection, tenant_id: UUID) -> list[dict[str, Any]]:
    rows = await connection.fetch(
        "select module from meta.tenant_module"
        " where tenant_id = $1 and state = 'enabled' order by module",
        tenant_id,
    )
    return [{"module": str(row["module"])} for row in rows]


async def _apply_module(ctx: ApplyContext, data: Mapping[str, Any], action: str) -> str:
    from erp_core.modules.activation import DisablePlan, EnablePlan
    from erp_core.modules.errors import ModuleActivationError
    from erp_core.modules.lifecycle import apply_disable_plan, apply_enable_plan

    name = data.get("module")
    if not isinstance(name, str) or _MODULE_NAME.match(name) is None:
        raise errors.ValidationError(
            f"invalid module name: {name!r}",
            field_errors=[{"field": "module", "message": "invalid module name"}],
        )
    if action == "delete":
        if name == "core":
            return "skipped: core is always enabled and cannot be disabled"
        current = await ctx.connection.fetchval(
            "select state from meta.tenant_module where tenant_id = $1 and module = $2",
            ctx.tenant_id,
            name,
        )
        if current != "enabled":
            return "skipped: module already disabled"
        try:
            await apply_disable_plan(
                ctx.connection,
                tenant_id=ctx.tenant_id,
                plan=DisablePlan(target=name, to_disable=(name,), unaffected=()),
            )
        except ModuleActivationError as exc:
            raise errors.ValidationError(str(exc)) from exc
        return "disabled"
    installed = await ctx.connection.fetchval(
        "select state from meta.installed_module where name = $1", name
    )
    if installed != "installed":
        raise errors.ValidationError(
            f"module {name!r} is not installed in the target"
            " (install it before enabling it for a tenant)",
            field_errors=[{"field": "module", "message": "module is not installed"}],
        )
    modules = dict(ctx.modules) if ctx.modules is not None else {}
    from erp_core.modules.registration import Module as _Module

    typed_modules: dict[str, _Module] = {k: v for k, v in modules.items() if isinstance(v, _Module)}
    try:
        outcome = await apply_enable_plan(
            ctx.connection,
            tenant_id=ctx.tenant_id,
            plan=EnablePlan(to_enable=(name,), already_enabled=()),
            modules=typed_modules,
        )
    except ModuleActivationError as exc:
        raise errors.ValidationError(str(exc)) from exc
    if not outcome.installed_first_time:
        return "skipped: module already enabled"
    return "updated" if action == "update" else "created"


# ---------------------------------------------------------------------------
# Kernel registration.
# ---------------------------------------------------------------------------


def _fingerprint_data(data: Mapping[str, Any]) -> str:
    return hash_canonical(dict(data))


#: The six kernel-owned kinds, in apply order (see ``_KERNEL_KIND_NAMES``).
#: A module contributes further kinds through
#: :attr:`Module.config_kinds
#: <erp_core.modules.registration.Module.config_kinds>`; the engine
#: iterates kernel kinds first, contributions after, sorted by name.
KERNEL_KINDS: Final[tuple[ConfigKind, ...]] = (
    ConfigKind(
        name="modules",
        file="modules.yaml",
        export=_export_modules,
        identifier=lambda data: str(data.get("module")),
        fingerprint=lambda data: hash_canonical({"module": data.get("module")}),
        apply_item=_apply_module,
    ),
    ConfigKind(
        name="roles",
        file="roles.yaml",
        export=_export_roles,
        identifier=lambda data: str(data.get("name")),
        fingerprint=lambda data: hash_canonical(
            {"name": data.get("name"), "description": data.get("description")}
        ),
        apply_item=_apply_role,
    ),
    ConfigKind(
        name="role_profiles",
        file="role_profiles.yaml",
        export=_export_role_profiles,
        identifier=lambda data: str(data.get("name")),
        fingerprint=_fingerprint_profile,
        apply_item=_apply_role_profile,
    ),
    ConfigKind(
        name="module_profiles",
        file="module_profiles.yaml",
        export=_export_module_profiles,
        identifier=lambda data: str(data.get("name")),
        fingerprint=_fingerprint_profile,
        apply_item=_apply_module_profile,
    ),
    ConfigKind(
        name="customizations",
        file="customizations.yaml",
        export=_export_customizations,
        identifier=_customization_identifier,
        fingerprint=_fingerprint_customization,
        apply_item=_apply_customization,
        leave_open=_leave_open,
        check_item=_check_customization,
    ),
    ConfigKind(
        name="settings",
        file="settings.yaml",
        export=_export_settings,
        identifier=lambda data: str(data.get("entity")),
        fingerprint=lambda data: hash_canonical(
            {"entity": data.get("entity"), "values": data.get("values")}
        ),
        apply_item=_apply_settings,
        check_item=_check_settings,
    ),
)


def register_kernel_kinds() -> None:
    """Register the six kernel-owned kinds (idempotent, module ``"core"``).

    Runs at import of :mod:`erp_core.config_kinds` so the kernel kinds
    exist in every process — including builds without the optional
    ``config_as_code`` module, where they simply stay unused.
    """
    for kind in KERNEL_KINDS:
        register_config_kind(kind, module="core")
