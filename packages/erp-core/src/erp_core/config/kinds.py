"""Configuration kinds: what an export carries and how each layer applies.

Kinds that exist today (issue #106, dispatch scope):

| kind              | source rows                              | stable identifier              |
| ----------------- | ---------------------------------------- | ------------------------------ |
| ``modules``       | ``meta.tenant_module`` enabled flags     | module name                    |
| ``roles``         | ``core.role`` definitions                | role name                      |
| ``role_profiles`` | ``core.role_profile`` + member roles     | profile name                   |
| ``module_profiles``| ``core.module_profile``                 | profile name                   |
| ``customizations``| ``meta.customization`` (every kind)      | target + kind + natural key    |
| ``settings``      | singleton entity documents               | entity key                     |
| ``webhooks``      | ``webhooks.webhook_subscription`` (no secret) | subscription name |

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
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.config.canonical import hash_canonical
from erp_core.config.model import ApplyContext, ConfigKind
from erp_core.db import EngineConnection, EngineTransaction
from erp_core.metadata.compiler import CompiledEntity, get_compiled_entity

__all__ = [
    "KIND_ORDER",
    "KIND_REGISTRY",
    "SECRET_REF_PREFIX",
    "ConfigKind",
    "identify",
    "resolve_secret",
]

#: Apply order: modules first (enablement reshapes compilation), roles
#: before the profiles that bundle them, customizations before settings
#: (custom fields shape the settings model), webhooks last (independent).
KIND_ORDER: Final = (
    "modules",
    "roles",
    "role_profiles",
    "module_profiles",
    "customizations",
    "settings",
    "webhooks",
)

#: Secret reference prefix. A webhook item carries e.g.
#: ``secret_ref: "env:WEBHOOK_SECRET_ORDERS_HOOK"``: the name of an
#: environment variable on the **target** that holds the signing secret.
#: The value is resolved at plan time (missing or empty fails the plan)
#: and never appears in any export, plan, report, log or error message.
SECRET_REF_PREFIX: Final = "env:"

_ENV_VAR: Final = re.compile(r"^[A-Z_][A-Z0-9_]*$")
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


def _check_secret_ref_format(ref: Any) -> str:
    """Validate the reference syntax (``env:VAR_NAME``); returns the variable."""
    if not isinstance(ref, str) or not ref.startswith(SECRET_REF_PREFIX):
        raise errors.ValidationError(
            f"webhook secret_ref must look like 'env:VAR_NAME', got {ref!r}",
            field_errors=[{"field": "secret_ref", "message": "expected 'env:VAR_NAME'"}],
        )
    variable = ref[len(SECRET_REF_PREFIX) :]
    if _ENV_VAR.match(variable) is None:
        raise errors.ValidationError(
            f"webhook secret_ref names an invalid variable {variable!r}",
            field_errors=[{"field": "secret_ref", "message": "must be a valid variable name"}],
        )
    return variable


def resolve_secret(ref: str, explicit: Mapping[str, str] | None) -> str | None:
    """Resolve a secret reference without ever logging the value.

    Explicit values (the CLI ``--secret`` map, the API caller) win over
    the process environment. Returns ``None`` when the variable is
    missing or empty — the planner turns that into a blocking error, so
    apply never runs with an unresolvable reference.
    """
    variable = _check_secret_ref_format(ref)
    if explicit is not None and variable in explicit and explicit[variable]:
        return explicit[variable]
    value = os.environ.get(variable)
    return value if value else None


def _secret_env_name(subscription_name: str) -> str:
    """Deterministic variable name a webhook export points at."""
    slug = re.sub(r"[^A-Z0-9]+", "_", subscription_name.upper()).strip("_")
    return f"WEBHOOK_SECRET_{slug}" if slug else "WEBHOOK_SECRET_DEFAULT"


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


def identify(kind_name: str, items: list[dict[str, Any]]) -> list[str]:
    """Assign identifiers to ``items``, disambiguating collisions.

    Two rows may share the natural key (e.g. two ``view_patch`` rows on
    one view written by hand SQL). The base identifier wins for the first
    row in canonical order; the rest gain a fingerprint suffix. The input
    order must be deterministic (export sorts first) so both sides of a
    plan assign the same suffixes.
    """
    kind = KIND_REGISTRY[kind_name]
    base_ids = [kind.identifier(item) for item in items]
    counts: dict[str, int] = {}
    assigned: list[str] = []
    for item, base in zip(items, base_ids, strict=True):
        seen = counts.get(base, 0)
        counts[base] = seen + 1
        if seen == 0:
            assigned.append(base)
        else:
            assigned.append(f"{base}#{kind.fingerprint(item)[:8]}")
    return assigned


# ---------------------------------------------------------------------------
# Catalog helper: liveness checks and validation bases for apply.
# ---------------------------------------------------------------------------


@dataclass
class _Catalog:
    """Live deployment state an apply validates against (one query batch)."""

    entities: set[str] = field(default_factory=set)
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
    catalog = _Catalog()
    for row in await connection.fetch("select key from meta.entity where is_active"):
        catalog.entities.add(str(row["key"]))
    for row in await connection.fetch(
        "select entity_key, fieldname from meta.field where is_active"
    ):
        catalog.fields_by_entity.setdefault(str(row["entity_key"]), set()).add(
            str(row["fieldname"])
        )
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
            "report": "can_report",
            "import": "can_import",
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
        from erp_core.metadata.theme import validate_theme_override

        try:
            validate_theme_override(normalized)
        except errors.ValidationError as exc:
            raise errors.ValidationError(f"{source}: {exc}", field_errors=exc.field_errors) from exc
    return None


async def _apply_customization(ctx: ApplyContext, data: Mapping[str, Any], action: str) -> str:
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
            " where tenant_id = $1 and target = $2 and kind = $3",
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
        for index, row in enumerate(rows):
            if assigned[index] == wanted or _customization_identifier(candidates[index]) == wanted:
                await ctx.connection.execute(
                    "delete from meta.customization where id = $1", row["id"]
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
        "select id, payload from meta.customization"
        " where tenant_id = $1 and target = $2 and kind = $3",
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
    for row in matched:
        await ctx.connection.execute("delete from meta.customization where id = $1", row["id"])
    await ctx.connection.execute(
        "insert into meta.customization (tenant_id, target, kind, payload, created_by)"
        " values ($1, $2, $3, $4::jsonb, $5)",
        ctx.tenant_id,
        target,
        kind,
        json.dumps(payload, sort_keys=True, default=str),
        ctx.actor,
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
        deleted = await ctx.connection.execute(
            "delete from core.role where tenant_id = $1 and name = $2", ctx.tenant_id, name
        )
        if deleted.split()[-1] == "0":
            return "skipped: role already absent"
        return "deleted"
    existing = await ctx.connection.fetchval(
        "select id from core.role where tenant_id = $1 and name = $2", ctx.tenant_id, name
    )
    if existing is None:
        await ctx.connection.execute(
            "insert into core.role (tenant_id, name, description) values ($1, $2, $3)",
            ctx.tenant_id,
            name,
            description,
        )
        return "created"
    await ctx.connection.execute(
        "update core.role set description = $1 where id = $2", description, existing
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
        " left join core.role r on r.id = pr.role_id"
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
    if action == "delete":
        deleted = await ctx.connection.execute(
            "delete from core.role_profile where tenant_id = $1 and name = $2", ctx.tenant_id, name
        )
        if deleted.split()[-1] == "0":
            return "skipped: profile already absent"
        return "deleted"
    role_ids = await _resolve_role_ids(ctx, profile=name, roles=data.get("roles", []))
    profile_id = await ctx.connection.fetchval(
        "select id from core.role_profile where tenant_id = $1 and name = $2", ctx.tenant_id, name
    )
    outcome = "created"
    if profile_id is None:
        row = await ctx.connection.fetchrow(
            "insert into core.role_profile (tenant_id, name, description)"
            " values ($1, $2, $3) returning id",
            ctx.tenant_id,
            name,
            description,
        )
        assert row is not None
        profile_id = row["id"]
    else:
        await ctx.connection.execute(
            "update core.role_profile set description = $1 where id = $2", description, profile_id
        )
        await ctx.connection.execute(
            "delete from core.role_profile_role where tenant_id = $1 and profile_id = $2",
            ctx.tenant_id,
            profile_id,
        )
        outcome = "updated"
    for role_id in role_ids:
        await ctx.connection.execute(
            "insert into core.role_profile_role (tenant_id, profile_id, role_id)"
            " values ($1, $2, $3) on conflict do nothing",
            ctx.tenant_id,
            profile_id,
            role_id,
        )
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
        deleted = await ctx.connection.execute(
            "delete from core.module_profile where tenant_id = $1 and name = $2",
            ctx.tenant_id,
            name,
        )
        if deleted.split()[-1] == "0":
            return "skipped: profile already absent"
        return "deleted"
    blocked = _check_blocked_modules(name, data.get("blocked_modules", []))
    profile_id = await ctx.connection.fetchval(
        "select id from core.module_profile where tenant_id = $1 and name = $2", ctx.tenant_id, name
    )
    if profile_id is None:
        await ctx.connection.execute(
            "insert into core.module_profile (tenant_id, name, description, blocked_modules)"
            " values ($1, $2, $3, $4)",
            ctx.tenant_id,
            name,
            description,
            blocked,
        )
        return "created"
    await ctx.connection.execute(
        "update core.module_profile set description = $1, blocked_modules = $2 where id = $3",
        description,
        blocked,
        profile_id,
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
    if dtype.startswith("timestamp") or dtype.startswith("time"):
        return str(value)
    if not isinstance(value, str):
        return json.loads(json.dumps(value, default=str))
    return value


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
            assignments["custom"] = json.dumps(dict(value), sort_keys=True, default=str)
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
    columns_sql = ", ".join(f'"{name}"' for name in names)
    placeholders = ", ".join(f"${index}" for index in range(2, 2 + len(names)))
    updates_sql = ", ".join(f'"{name}" = excluded."{name}"' for name in names)
    try:
        await ctx.connection.execute(
            f'insert into "{schema}"."{table}" (tenant_id, {columns_sql}, created_by)'
            f" values ($1, {placeholders}, ${2 + len(names)})"
            " on conflict (tenant_id) do update set "
            + updates_sql
            + ", modified_at = now(), version = "
            + f'"{table}".version + 1',
            ctx.tenant_id,
            *[assignments[name] for name in names],
            ctx.actor,
        )
    except Exception as exc:
        message = str(exc)
        if "no unique or exclusion constraint" in message or "there is no unique" in message:
            raise errors.ValidationError(
                f"{source}: the target table enforces no singleton contract"
                " (core.make_singleton was never called for it)",
                field_errors=[{"field": "entity", "message": "target is not a real singleton"}],
            ) from exc
        raise
    return "updated" if action == "update" else "created"


# ---------------------------------------------------------------------------
# Kind: webhooks (subscriptions without secrets; secrets by reference).
# ---------------------------------------------------------------------------
#
# The subscriptions themselves moved to the optional `webhooks` module
# (issue #222): the tables below live in schema `webhooks`. This kind
# stays kernel-owned config plumbing until ticket #224 extracts
# config-as-code — it degrades when the module is absent (export is
# empty, apply fails with an install hint) and it never imports the
# module: validation here is syntactic (shape, not DNS), the full SSRF
# check runs on the module's API write path and again at delivery time,
# and secrets are encrypted with the engine-held key read straight from
# the environment (canonical crypto lives in the module).

_WEBHOOKS_NOT_INSTALLED = (
    "install the optional 'webhooks' module first"
    " (`erp modules install webhooks` and enable it for the tenant)"
)


async def _export_webhooks(connection: EngineConnection, tenant_id: UUID) -> list[dict[str, Any]]:
    installed = await connection.fetchval("select to_regclass('webhooks.webhook_subscription')")
    if installed is None:
        return []
    rows = await connection.fetch(
        "select name, title, target_url, event_types, active"
        " from webhooks.webhook_subscription where tenant_id = $1 order by name",
        tenant_id,
    )
    return [
        {
            "name": str(row["name"]),
            "title": str(row["title"]),
            "target_url": str(row["target_url"]),
            "event_types": sorted(str(item) for item in (row["event_types"] or [])),
            "active": bool(row["active"]),
            "secret_ref": f"{SECRET_REF_PREFIX}{_secret_env_name(str(row['name']))}",
        }
        for row in rows
    ]


def _fingerprint_webhook(data: Mapping[str, Any]) -> str:
    return hash_canonical(
        {
            "name": data.get("name"),
            "title": data.get("title"),
            "target_url": data.get("target_url"),
            "event_types": sorted(data.get("event_types") or []),
            "active": data.get("active"),
        }
    )


#: Syntactic shape of a subscribable event type (mirrors the module's
#: canonical catalog in `erp_webhooks.catalog`: ``*`` or ``{entity}.{kind}``).
_WEBHOOK_EVENT_TYPE_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_]*\.[A-Za-z][\w.]*$")

#: Upper bound on subscribed event types per subscription (mirrors the
#: module's SSRF guard; the canonical value lives in the module).
_WEBHOOK_MAX_EVENT_TYPES = 50

#: Refuse syntactically absurd URLs before anything else (mirrors the
#: module's SSRF guard).
_WEBHOOK_MAX_URL_LENGTH = 2048


def _validate_webhook_target_url(target_url: str) -> None:
    """Syntactic URL check for config-applied subscriptions (no DNS, no network).

    The module owns the full SSRF validation (resolved-IP range block): it
    runs on the module's API write path and again at delivery time, so an
    unsafe URL stored through config-as-code is still never called. This
    check only rejects malformed URLs early (wrong scheme, credentials,
    absurd length) without importing the module.
    """
    from urllib.parse import urlsplit

    if not target_url or len(target_url) > _WEBHOOK_MAX_URL_LENGTH:
        raise errors.ValidationError(
            f"Invalid target_url: URL must be 1..{_WEBHOOK_MAX_URL_LENGTH} characters",
            field_errors=[{"field": "target_url", "message": "must be a valid URL"}],
        )
    try:
        parts = urlsplit(target_url)
    except ValueError as exc:
        raise errors.ValidationError(
            f"Invalid target_url: {exc}",
            field_errors=[{"field": "target_url", "message": str(exc)}],
        ) from exc
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise errors.ValidationError(
            "Invalid target_url: must be an absolute http(s) URL",
            field_errors=[{"field": "target_url", "message": "must be an absolute http(s) URL"}],
        )
    if parts.username is not None or parts.password is not None:
        raise errors.ValidationError(
            "Invalid target_url: credentials in the URL are never allowed",
            field_errors=[{"field": "target_url", "message": "credentials are never allowed"}],
        )


def _validate_webhook_event_types(event_types: object) -> list[str]:
    """Shape check mirroring the module's canonical catalog (no network)."""
    if not isinstance(event_types, list):
        raise errors.ValidationError(
            "Invalid event_types: must be a list of event type names",
            field_errors=[{"field": "event_types", "message": "must be a list"}],
        )
    if not event_types:
        raise errors.ValidationError(
            "Invalid event_types: must name at least one event type",
            field_errors=[{"field": "event_types", "message": "must not be empty"}],
        )
    if len(event_types) > _WEBHOOK_MAX_EVENT_TYPES:
        raise errors.ValidationError(
            f"Invalid event_types: holds at most {_WEBHOOK_MAX_EVENT_TYPES} entries",
            field_errors=[{"field": "event_types", "message": "too many entries"}],
        )
    normalized: list[str] = []
    for entry in event_types:
        if (
            not isinstance(entry, str)
            or not entry
            or (entry != "*" and _WEBHOOK_EVENT_TYPE_PATTERN.match(entry) is None)
        ):
            raise errors.ValidationError(
                f"Invalid event_types: {entry!r} must be '*' or '{{entity}}.{{kind}}' shaped",
                field_errors=[{"field": "event_types", "message": "must be event type names"}],
            )
        normalized.append(entry)
    if len(set(normalized)) != len(normalized):
        raise errors.ValidationError(
            "Invalid event_types: must not repeat entries",
            field_errors=[{"field": "event_types", "message": "must not repeat entries"}],
        )
    return normalized


def _encrypt_webhook_secret(plaintext: str) -> str:
    """Encrypt a subscription secret with the engine-held key (config apply).

    Same wire format as the module's canonical ``erp_webhooks.secrets``
    (Fernet over ``JUSTERP_WEBHOOK_SECRET_KEY``): the module decrypts
    these rows at delivery time. Kept here so config-as-code never
    imports the optional module.
    """
    from cryptography.fernet import Fernet

    raw = os.environ.get("JUSTERP_WEBHOOK_SECRET_KEY")
    if not raw:
        raise RuntimeError(
            "JUSTERP_WEBHOOK_SECRET_KEY is not set: refusing to handle "
            "subscription secrets without the engine-held key."
        )
    try:
        token: bytes = Fernet(raw.encode("ascii")).encrypt(plaintext.encode("utf-8"))
    except (ValueError, TypeError) as exc:
        raise RuntimeError(
            "JUSTERP_WEBHOOK_SECRET_KEY is not a valid Fernet key "
            "(generate one with `python -c 'from cryptography.fernet import "
            "Fernet; print(Fernet.generate_key().decode())'`)."
        ) from exc
    return token.decode("ascii")


def _validate_webhook_data(data: Mapping[str, Any]) -> dict[str, Any]:
    """Shape checks mirroring the subscription endpoints (no network, no secrets)."""

    name = data.get("name")
    if not isinstance(name, str) or not name or len(name) > 200:
        raise errors.ValidationError(
            f"webhook name must be 1..200 characters, got {name!r}",
            field_errors=[{"field": "name", "message": "must be 1..200 characters"}],
        )
    title = data.get("title")
    if not isinstance(title, str) or not title.strip() or len(title) > 200:
        raise errors.ValidationError(
            f"webhook {name!r} title must be 1..200 characters",
            field_errors=[{"field": "title", "message": "must be 1..200 characters"}],
        )
    if not isinstance(data.get("target_url"), str):
        raise errors.ValidationError(
            f"webhook {name!r} target_url must be a string",
            field_errors=[{"field": "target_url", "message": "must be a string"}],
        )
    if type(data.get("active")) is not bool:
        raise errors.ValidationError(
            f"webhook {name!r} active must be true or false",
            field_errors=[{"field": "active", "message": "must be true or false"}],
        )
    try:
        _validate_webhook_target_url(str(data.get("target_url")))
        event_types = _validate_webhook_event_types(data.get("event_types"))
    except errors.ValidationError as exc:
        raise errors.ValidationError(str(exc), field_errors=exc.field_errors) from exc
    return {
        "name": name,
        "title": title.strip(),
        "target_url": str(data.get("target_url")),
        "event_types": sorted(str(item) for item in event_types),
        "active": bool(data.get("active")),
    }


async def _apply_webhook(ctx: ApplyContext, data: Mapping[str, Any], action: str) -> str:
    validated = _validate_webhook_data(data)
    name = validated["name"]
    installed = await ctx.connection.fetchval("select to_regclass('webhooks.webhook_subscription')")
    if installed is None:
        raise errors.ValidationError(
            f"webhook {name!r} cannot be applied: {_WEBHOOKS_NOT_INSTALLED}",
            field_errors=[{"field": "name", "message": "webhooks module is not installed"}],
        )
    if action == "delete":
        deleted = await ctx.connection.execute(
            "delete from webhooks.webhook_subscription where tenant_id = $1 and name = $2",
            ctx.tenant_id,
            name,
        )
        if deleted.split()[-1] == "0":
            return "skipped: subscription already absent"
        return "deleted"
    ref = data.get("secret_ref")
    if ref is None:
        raise errors.ValidationError(
            f"webhook {name!r} needs a 'secret_ref' (e.g. 'env:WEBHOOK_SECRET_X');"
            " secrets are never stored in the export",
            field_errors=[{"field": "secret_ref", "message": "a secret reference is required"}],
        )
    row = await ctx.connection.fetchrow(
        "select id from webhooks.webhook_subscription where tenant_id = $1 and name = $2",
        ctx.tenant_id,
        name,
    )
    if row is None:
        # Creates always provision from the target's store: a subscription
        # without a secret cannot sign, so a create without a resolvable
        # reference fails instead of leaving a dead subscription.
        plaintext = resolve_secret(str(ref), ctx.secrets)
        if plaintext is None:
            raise errors.ValidationError(
                f"webhook {name!r} secret reference {ref!r} cannot be resolved"
                " in the target (set the variable or pass an explicit secret)",
                field_errors=[{"field": "secret_ref", "message": "cannot be resolved"}],
            )
        created = await ctx.connection.fetchrow(
            "insert into webhooks.webhook_subscription"
            " (tenant_id, name, title, target_url, event_types, active, created_by)"
            " values ($1, $2, $3, $4, $5, $6, $7) returning id",
            ctx.tenant_id,
            name,
            validated["title"],
            validated["target_url"],
            validated["event_types"],
            validated["active"],
            ctx.actor,
        )
        assert created is not None
        await ctx.connection.execute(
            "insert into webhooks.webhook_secret (subscription_id, tenant_id, secret_cipher)"
            " values ($1, $2, $3) on conflict (subscription_id) do update"
            " set secret_cipher = excluded.secret_cipher, tenant_id = excluded.tenant_id,"
            " rotated_at = now()",
            created["id"],
            ctx.tenant_id,
            _encrypt_webhook_secret(plaintext),
        )
        return "created"
    await ctx.connection.execute(
        "update webhooks.webhook_subscription set title = $1, target_url = $2,"
        " event_types = $3, active = $4, modified_at = now(), version = version + 1"
        " where id = $5",
        validated["title"],
        validated["target_url"],
        validated["event_types"],
        validated["active"],
        row["id"],
    )
    has_secret = await ctx.connection.fetchval(
        "select exists (select 1 from webhooks.webhook_secret where subscription_id = $1)",
        row["id"],
    )
    if not bool(has_secret):
        # Adopt the target store's secret for subscriptions that never had
        # one; an existing secret is never overwritten by an apply.
        plaintext = resolve_secret(str(ref), ctx.secrets)
        if plaintext is None:
            raise errors.ValidationError(
                f"webhook {name!r} has no secret and {ref!r} cannot be resolved",
                field_errors=[{"field": "secret_ref", "message": "cannot be resolved"}],
            )
        await ctx.connection.execute(
            "insert into webhooks.webhook_secret (subscription_id, tenant_id, secret_cipher)"
            " values ($1, $2, $3) on conflict (subscription_id) do update"
            " set secret_cipher = excluded.secret_cipher, tenant_id = excluded.tenant_id,"
            " rotated_at = now()",
            row["id"],
            ctx.tenant_id,
            _encrypt_webhook_secret(plaintext),
        )
        return "updated (secret adopted)"
    return "updated (secret kept)"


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
# Registry.
# ---------------------------------------------------------------------------


def _fingerprint_data(data: Mapping[str, Any]) -> str:
    return hash_canonical(dict(data))


KIND_REGISTRY: Final[dict[str, ConfigKind]] = {
    "modules": ConfigKind(
        name="modules",
        file="modules.yaml",
        export=_export_modules,
        identifier=lambda data: str(data.get("module")),
        fingerprint=lambda data: hash_canonical({"module": data.get("module")}),
        apply_item=_apply_module,
    ),
    "roles": ConfigKind(
        name="roles",
        file="roles.yaml",
        export=_export_roles,
        identifier=lambda data: str(data.get("name")),
        fingerprint=lambda data: hash_canonical(
            {"name": data.get("name"), "description": data.get("description")}
        ),
        apply_item=_apply_role,
    ),
    "role_profiles": ConfigKind(
        name="role_profiles",
        file="role_profiles.yaml",
        export=_export_role_profiles,
        identifier=lambda data: str(data.get("name")),
        fingerprint=_fingerprint_profile,
        apply_item=_apply_role_profile,
    ),
    "module_profiles": ConfigKind(
        name="module_profiles",
        file="module_profiles.yaml",
        export=_export_module_profiles,
        identifier=lambda data: str(data.get("name")),
        fingerprint=_fingerprint_profile,
        apply_item=_apply_module_profile,
    ),
    "customizations": ConfigKind(
        name="customizations",
        file="customizations.yaml",
        export=_export_customizations,
        identifier=_customization_identifier,
        fingerprint=_fingerprint_customization,
        apply_item=_apply_customization,
    ),
    "settings": ConfigKind(
        name="settings",
        file="settings.yaml",
        export=_export_settings,
        identifier=lambda data: str(data.get("entity")),
        fingerprint=lambda data: hash_canonical(
            {"entity": data.get("entity"), "values": data.get("values")}
        ),
        apply_item=_apply_settings,
    ),
    "webhooks": ConfigKind(
        name="webhooks",
        file="webhooks.yaml",
        export=_export_webhooks,
        identifier=lambda data: str(data.get("name")),
        fingerprint=_fingerprint_webhook,
        apply_item=_apply_webhook,
    ),
}
