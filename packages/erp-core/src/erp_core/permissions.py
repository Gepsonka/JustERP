"""Engine permission enforcement (``ARCHITECTURE.md`` §15.2-15.4, issue #26).

Four layers, enforced by the engine on every read and write:

1. **Role permissions** (``meta.permission``): can this role
   read/create/write/delete/submit/cancel/export/print this entity?
   Grants union across the caller's roles; ``if_owner`` restricts a grant
   to documents the caller owns; anything not granted is denied.
2. **Field permissions** (``meta.field.permlevel`` + permission rows):
   a field at permlevel N needs the right at level N, and permlevel 0
   must be granted for higher levels to apply at all.
3. **Record rules** (``meta.record_rule`` + tenant ``record_rule``
   customizations): filter-DSL rows ANDed into every query, with
   ``$user.id`` / ``$user.tenant_id`` / ``$user.roles`` resolved per
   request. A row hidden by a record rule reads as 404, never 403.
4. **Tenant isolation**: the tenant-scoped engine connection (§6.4), unchanged here.

Tenant ``permission_rule`` customizations may only **tighten** module
grants (§8): the effective rights are the intersection of the module
grant and the tenant rule, so a tenant can remove or narrow rights but
never exceed what the module granted. Tenant ``record_rule``
customizations only narrow further because every rule is ANDed.

Platform admins get no implicit tenant data access: every check below
reads role grants only, so a platform admin without a tenant role is
denied like anyone else.

**Service accounts** (ADR 0014) have no roles. A :class:`PermissionStore` made
for one (:meth:`PermissionStore.for_context`) answers the same questions from
its scopes and limits, bounded by what the people who answer for it may do
themselves. So the callers of the store need no code of their own for accounts,
and a store that does not know about the account grants it nothing.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.custom_entities.applied import CustomEntity, applied_entities, parents_of
from erp_core.custom_entities.names import BUILDER, NAMESPACE
from erp_core.db import EngineConnection
from erp_core.deps import CurrentContext, RequestContext, TransactionContext
from erp_core.service_accounts import AccountAccess, Guarantor, Scope

__all__ = [
    "ADMIN_ROLES",
    "RIGHTS",
    "DocumentShareRow",
    "PermissionBundle",
    "PermissionRow",
    "RecordRule",
    "TenantPermissionRule",
    "TenantRecordRule",
    "UserPermissionRow",
    "apply_tenant_permission_rules",
    "can",
    "fillable_fields",
    "forbidden",
    "forbidden_document",
    "granted_permlevels",
    "permitted_values",
    "readable_fields",
    "record_filter",
    "require_permission",
    "resolve_user_variables",
    "share_allows",
    "share_grants",
    "user_permission_defaults",
    "user_permission_filter",
    "writable_fields",
]

#: The roles that administer a tenant: access, accounts and companies.
ADMIN_ROLES: Final = frozenset({"Tenant Admin", "Administrator", "System Manager"})

#: Rights the engine checks, in canonical order (§15.2, issue #92).
RIGHTS: Final = (
    "read",
    "write",
    "create",
    "delete",
    "submit",
    "cancel",
    "amend",
    "email",
    "export",
    "print",
    "share",
    "set_user_permissions",
)

#: Plus what only a scope of a service account names: people build reports with
#: their right to read (ADR 0014).
_VALID_RIGHTS: Final = frozenset({*RIGHTS, "report"})

#: Row rights (single-document reads/writes) that record rules filter. The
#: other rights follow: whoever exports or deletes a record reads it first.
ROW_RIGHTS: Final = frozenset({"read", "write"})

_USER_VARIABLES: Final = frozenset({"$user.id", "$user.tenant_id", "$user.roles"})


@dataclass(frozen=True, slots=True)
class PermissionRow:
    """One module grant: rights on an entity at one permlevel for one role."""

    entity_key: str
    role: str
    permlevel: int
    rights: frozenset[str]
    if_owner: bool = False


@dataclass(frozen=True, slots=True)
class RecordRule:
    """One row filter: ANDed into every query for the roles and rights."""

    entity_key: str
    roles: tuple[str, ...]
    apply_to: frozenset[str]
    filter: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class TenantPermissionRule:
    """A tenant ``permission_rule`` customization payload (full rights)."""

    entity_key: str
    role: str
    permlevel: int
    rights: frozenset[str]
    if_owner: bool = False


@dataclass(frozen=True, slots=True)
class TenantRecordRule:
    """A tenant ``record_rule`` customization payload (narrows further)."""

    entity_key: str
    roles: tuple[str, ...]
    apply_to: frozenset[str]
    filter: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class UserPermissionRow:
    """One link-value restriction for one user (``core.user_permission``).

    ``entity_key`` is the restricted linked entity, ``value`` one allowed
    document id of it. ``entities`` names the queried entities the
    restriction applies to and is empty exactly when ``apply_to_all``.

    Rows of one ``layer`` list alternatives. A service account has several
    layers, its own limits and the restrictions of the people who answer for
    it, and a record must fit every layer that restricts its type.
    """

    entity_key: str
    value: str
    apply_to_all: bool = True
    entities: tuple[str, ...] = ()
    is_default: bool = False
    layer: int = 0

    def applies_to(self, entity_key: str) -> bool:
        """Whether the restriction counts for documents of ``entity_key``."""
        return self.apply_to_all or entity_key in self.entities


@dataclass(frozen=True, slots=True)
class DocumentShareRow:
    """One document shared with one user (``core.doc_share``).

    ``document_id`` names the shared document of ``entity_key``. Read is
    implied; the flags carry the extra rights. Everyone-shares (a null
    recipient) load alongside user-specific ones.
    """

    entity_key: str
    document_id: str
    can_write: bool = False
    can_submit: bool = False
    can_share: bool = False


@dataclass(frozen=True, slots=True)
class PermissionBundle:
    """Everything the engine needs to judge one entity for one tenant.

    ``permissions`` already folds tenant ``permission_rule``
    customizations in (tighten-only intersection); ``record_rules`` holds
    module rows plus tenant ``record_rule`` customizations (all ANDed).
    A child type (``is_child``) also names its ``parents``: the entities
    with a ``table`` field for it, whose documents decide who sees its rows.

    ``people_only``: no scope opens the entity, because its records configure the
    system (settings, webhooks, templates) or belong to one person.

    ``for_account``: the grants are those of one service account. They belong
    to a caller without roles, so nobody else is judged by them.
    """

    entity_key: str
    permissions: tuple[PermissionRow, ...] = ()
    record_rules: tuple[RecordRule, ...] = ()
    is_child: bool = False
    parents: tuple[str, ...] = ()
    module: str | None = None
    people_only: bool = False
    for_account: bool = False

    def for_roles(self, roles: Sequence[str]) -> tuple[PermissionRow, ...]:
        """Grants on this entity for any of ``roles`` (union semantics)."""
        if self.for_account:
            return () if roles else self.permissions
        wanted = set(roles)
        return tuple(row for row in self.permissions if row.role in wanted)


def forbidden(entity_key: str, right: str) -> errors.PermissionDenied:
    """Build the 403 for a denied action (names entity and right only)."""
    return errors.PermissionDenied(
        f"Requires {right!r} on {entity_key}",
        code="forbidden",
        params={"entity": entity_key, "right": right},
    )


def forbidden_document(entity_key: str, right: str) -> errors.PermissionDenied:
    """:func:`forbidden` for one document the caller can read.

    They may well hold the right on others of its type, so it must not say
    that they lack it there.
    """
    return errors.PermissionDenied(
        f"Requires {right!r} on this document ({entity_key})",
        code="forbidden_document",
        params={"entity": entity_key, "right": right},
    )


def _matching(
    bundle: PermissionBundle, *, entity_key: str, roles: Sequence[str], right: str
) -> list[PermissionRow]:
    if right not in _VALID_RIGHTS:
        raise ValueError(f"unknown right {right!r}; expected one of {sorted(_VALID_RIGHTS)}")
    return [
        row
        for row in bundle.for_roles(roles)
        if row.entity_key == entity_key and right in row.rights
    ]


def can(
    bundle: PermissionBundle,
    *,
    roles: Sequence[str],
    user_id: str,
    entity_key: str,
    right: str,
    doc: Mapping[str, Any] | None = None,
    for_create: bool = False,
) -> bool:
    """Judge one action: role-union grants, ``if_owner``, default deny.

    ``doc`` carries the stored document (``owner_id``) for single-row
    ``read``/``write`` checks: an ``if_owner``-only grant applies when the
    caller owns the row. ``for_create`` ignores ``if_owner`` because the
    caller becomes the owner. Anything without a matching grant is denied.
    """
    grants = _matching(bundle, entity_key=entity_key, roles=roles, right=right)
    if not grants:
        return False
    if any(not row.if_owner for row in grants):
        return True
    if for_create:
        return True
    if doc is None:
        return False
    owner = doc.get("owner_id")
    return owner is not None and str(owner) == str(user_id)


def granted_permlevels(
    bundle: PermissionBundle, *, roles: Sequence[str], entity_key: str, right: str
) -> set[int]:
    """Permlevels where ``roles`` hold ``right`` on ``entity_key``."""
    return {
        row.permlevel for row in _matching(bundle, entity_key=entity_key, roles=roles, right=right)
    }


def _fields_at_levels(
    fields: Sequence[tuple[str, int]], levels: set[int], *, right: str
) -> list[str]:
    if right not in _VALID_RIGHTS:
        raise ValueError(f"unknown right {right!r}; expected one of {sorted(_VALID_RIGHTS)}")
    # Permlevel 0 is the master switch: without it no higher level applies.
    if 0 not in levels:
        return []
    return [name for name, permlevel in fields if permlevel in levels]


def readable_fields(
    bundle: PermissionBundle,
    *,
    roles: Sequence[str],
    entity_key: str,
    fields: Sequence[tuple[str, int]],
) -> list[str]:
    """Field names the caller may read (permlevel-gated, level-0 switch)."""
    return _fields_at_levels(
        fields,
        granted_permlevels(bundle, roles=roles, entity_key=entity_key, right="read"),
        right="read",
    )


def writable_fields(
    bundle: PermissionBundle,
    *,
    roles: Sequence[str],
    entity_key: str,
    fields: Sequence[tuple[str, int]],
) -> list[str]:
    """Field names the caller may write (permlevel-gated, level-0 switch)."""
    return _fields_at_levels(
        fields,
        granted_permlevels(bundle, roles=roles, entity_key=entity_key, right="write"),
        right="write",
    )


def fillable_fields(
    bundle: PermissionBundle,
    *,
    roles: Sequence[str],
    entity_key: str,
    fields: Sequence[tuple[str, int]],
) -> list[str]:
    """Field names the caller may set on a new document.

    A role needs ``write`` on the level of the field. For a service account the
    ``create`` action covers the fields the new document is filled with.
    """
    right = "create" if bundle.for_account else "write"
    return _fields_at_levels(
        fields,
        granted_permlevels(bundle, roles=roles, entity_key=entity_key, right=right),
        right=right,
    )


def resolve_user_variables(node: Any, *, user_id: str, tenant_id: str, roles: Sequence[str]) -> Any:
    """Substitute ``$user.*`` variables in a record-rule filter (pure).

    Only exact-string matches are replaced, so ``"$user.id"`` resolves but
    ``"owner: $user.id"`` stays literal. Unknown ``$user.*`` names fail
    closed: a mistyped rule denies instead of silently matching nothing.
    """

    def _resolve(value: Any) -> Any:
        if isinstance(value, str):
            if value == "$user.id":
                return user_id
            if value == "$user.tenant_id":
                return tenant_id
            if value == "$user.roles":
                return list(roles)
            if value.startswith("$user."):
                raise errors.ValidationError(
                    f"Unknown user variable {value!r}; expected one of"
                    " '$user.id', '$user.tenant_id', '$user.roles'",
                    field_errors=[{"field": "filter", "message": f"unknown variable {value!r}"}],
                )
            return value
        if isinstance(value, Mapping):
            return {key: _resolve(item) for key, item in value.items()}
        if isinstance(value, list):
            return [_resolve(item) for item in value]
        if isinstance(value, tuple):
            return [_resolve(item) for item in value]
        return value

    return _resolve(node)


def record_filter(
    bundle: PermissionBundle,
    *,
    roles: Sequence[str],
    user_id: str,
    tenant_id: str,
    entity_key: str,
    right: str,
) -> dict[str, Any] | None:
    """Build the filter-DSL node to AND into every query (or None).

    Combines module and tenant record rules for ``roles``/``right`` with
    resolved ``$user.*`` variables. When every grant for the right is
    ``if_owner``, an ``owner_id`` clause is added so lists and reads only
    see owned rows (hidden rows read as 404, never 403).
    """
    if right not in ROW_RIGHTS:
        return None
    wanted = set(roles)
    clauses: list[Any] = []
    for rule in bundle.record_rules:
        if rule.entity_key != entity_key or right not in rule.apply_to:
            continue
        if rule.roles and wanted.isdisjoint(rule.roles):
            continue
        clauses.append(
            resolve_user_variables(rule.filter, user_id=user_id, tenant_id=tenant_id, roles=roles)
        )
    grants = _matching(bundle, entity_key=entity_key, roles=roles, right=right)
    if grants and all(row.if_owner for row in grants):
        clauses.append({"field": "owner_id", "op": "=", "value": user_id})
    if not clauses:
        return None
    if len(clauses) == 1:
        single = clauses[0]
        return dict(single) if isinstance(single, Mapping) else {"and": [single]}
    return {"and": list(clauses)}


#: Stands for "none of them" in an ``in`` filter: no document has this id.
_NO_RECORD: Final = "00000000-0000-0000-0000-000000000000"


def permitted_values(
    rows: Sequence[UserPermissionRow], *, target: str, entity_key: str
) -> frozenset[str] | None:
    """The records of ``target`` that documents of ``entity_key`` may name.

    ``None`` without a restriction. Empty when the layers of a service account
    have no record in common: then no document fits.
    """
    layers: dict[int, set[str]] = {}
    for row in rows:
        if row.entity_key == target and row.applies_to(entity_key):
            layers.setdefault(row.layer, set()).add(row.value)
    return frozenset.intersection(*map(frozenset, layers.values())) if layers else None


def user_permission_filter(
    rows: Sequence[UserPermissionRow],
    *,
    entity_key: str,
    link_fields: Sequence[tuple[str, str, bool]],
    right: str,
) -> dict[str, Any] | None:
    """Build the User Permission clause for one queried entity (or None).

    ``link_fields`` is ``(fieldname, target entity key, ignore flag)`` for
    the queried entity's static ``link`` fields. A restriction on entity
    ``T`` compiles to ``field IN (allowed values)`` on every non-ignored
    link field targeting ``T``, so restricted rows disappear from lists,
    reads, link search, aggregates and exports alike. The restricted entity
    itself is filtered the same way (``id IN ...``), so link-search
    dropdowns and direct reads of ``T`` only show allowed records.
    ``apply_to_all`` rows apply to every entity linking to ``T``; scoped
    rows only when ``entity_key`` is one of their ``entities``. With no
    applicable rows the user is unrestricted and the result is None. Only
    ``read`` and ``write`` compile to row filters; creates validate link
    values directly at the write path.
    """
    if right not in ROW_RIGHTS:
        return None
    clauses: list[Any] = []
    for fieldname, target, ignore in link_fields:
        if ignore:
            continue
        values = permitted_values(rows, target=target, entity_key=entity_key)
        if values is None:
            continue
        clauses.append({"field": fieldname, "op": "in", "value": sorted(values or {_NO_RECORD})})
    own_values = permitted_values(rows, target=entity_key, entity_key=entity_key)
    if own_values is not None:
        clauses.append({"field": "id", "op": "in", "value": sorted(own_values or {_NO_RECORD})})
    if not clauses:
        return None
    if len(clauses) == 1:
        return dict(clauses[0])
    return {"and": list(clauses)}


def user_permission_defaults(
    rows: Sequence[UserPermissionRow],
) -> dict[str, str]:
    """Default link values for new documents, keyed by restricted entity.

    The ``is_default`` value wins per entity; without one the first listed
    value applies, so a restricted create form never opens blank.
    """
    defaults: dict[str, str] = {}
    fallback: dict[str, str] = {}
    for row in rows:
        allowed = permitted_values(rows, target=row.entity_key, entity_key=row.entity_key)
        if allowed is not None and row.value not in allowed:
            continue  # Another layer rules this record out.
        fallback.setdefault(row.entity_key, row.value)
        if row.is_default:
            defaults[row.entity_key] = row.value
    for entity_key, value in fallback.items():
        defaults.setdefault(entity_key, value)
    return defaults


def apply_tenant_permission_rules(
    module_rows: Sequence[PermissionRow],
    tenant_rules: Sequence[TenantPermissionRule],
) -> list[PermissionRow]:
    """Fold tenant ``permission_rule`` customizations in (tighten-only).

    A tenant rule with the same (entity, role, permlevel, ``if_owner``)
    intersects the module grant: rights the module never granted stay
    denied no matter what the tenant declares. Tenant rules without a
    matching module grant add nothing. Multiple tenant rules for one key
    intersect one after another.
    """
    effective: dict[tuple[str, str, int, bool], frozenset[str]] = {}
    for row in module_rows:
        key = (row.entity_key, row.role, row.permlevel, row.if_owner)
        effective[key] = effective.get(key, frozenset()) | row.rights
    for rule in tenant_rules:
        key = (rule.entity_key, rule.role, rule.permlevel, rule.if_owner)
        if key not in effective:
            continue
        effective[key] = effective[key] & rule.rights
    return [
        PermissionRow(
            entity_key=entity_key, role=role, permlevel=permlevel, rights=rights, if_owner=if_owner
        )
        for (entity_key, role, permlevel, if_owner), rights in effective.items()
    ]


def _parse_tenant_permission_rule(
    payload: Mapping[str, Any], *, source: str
) -> TenantPermissionRule:
    """Validate one tenant ``permission_rule`` payload (full rights form)."""
    if not isinstance(payload, Mapping):
        raise errors.ValidationError(
            f"{source}: permission_rule payload must be a mapping",
            field_errors=[{"field": "payload", "message": "must be a mapping"}],
        )
    entity = payload.get("entity")
    role = payload.get("role")
    if not isinstance(entity, str) or not entity:
        raise errors.ValidationError(
            f"{source}: permission_rule needs a non-empty 'entity'",
            field_errors=[{"field": "entity", "message": "must be a non-empty string"}],
        )
    if not isinstance(role, str) or not role:
        raise errors.ValidationError(
            f"{source}: permission_rule needs a non-empty 'role'",
            field_errors=[{"field": "role", "message": "must be a non-empty string"}],
        )
    missing = [right for right in RIGHTS if right not in payload]
    if missing:
        raise errors.ValidationError(
            f"{source}: permission_rule for {entity!r}/{role!r} misses rights: "
            + ", ".join(sorted(missing)),
            field_errors=[
                {"field": right, "message": "tenant permission_rule needs every right"}
                for right in missing
            ],
        )
    rights: set[str] = set()
    for right in RIGHTS:
        value = payload[right]
        if type(value) is not bool:
            raise errors.ValidationError(
                f"{source}: permission_rule {right!r} must be true or false",
                field_errors=[{"field": right, "message": "must be true or false"}],
            )
        if value:
            rights.add(right)
    permlevel = payload.get("permlevel", 0)
    if isinstance(permlevel, bool) or not isinstance(permlevel, int) or permlevel < 0:
        raise errors.ValidationError(
            f"{source}: permission_rule permlevel must be an integer >= 0",
            field_errors=[{"field": "permlevel", "message": "must be an integer >= 0"}],
        )
    if_owner = payload.get("if_owner", False)
    if type(if_owner) is not bool:
        raise errors.ValidationError(
            f"{source}: permission_rule if_owner must be true or false",
            field_errors=[{"field": "if_owner", "message": "must be true or false"}],
        )
    return TenantPermissionRule(
        entity_key=entity,
        role=role,
        permlevel=permlevel,
        rights=frozenset(rights),
        if_owner=if_owner,
    )


def _parse_tenant_record_rule(payload: Mapping[str, Any], *, source: str) -> TenantRecordRule:
    """Validate one tenant ``record_rule`` payload (narrows module rules)."""
    if not isinstance(payload, Mapping):
        raise errors.ValidationError(
            f"{source}: record_rule payload must be a mapping",
            field_errors=[{"field": "payload", "message": "must be a mapping"}],
        )
    entity = payload.get("entity")
    if not isinstance(entity, str) or not entity:
        raise errors.ValidationError(
            f"{source}: record_rule needs a non-empty 'entity'",
            field_errors=[{"field": "entity", "message": "must be a non-empty string"}],
        )
    roles = payload.get("roles", [])
    if not isinstance(roles, list) or not all(isinstance(item, str) for item in roles):
        raise errors.ValidationError(
            f"{source}: record_rule roles must be a list of strings",
            field_errors=[{"field": "roles", "message": "must be a list of strings"}],
        )
    apply_to = payload.get("apply_to", ["read", "write"])
    if (
        not isinstance(apply_to, list)
        or not apply_to
        or not all(isinstance(item, str) and item in ROW_RIGHTS for item in apply_to)
    ):
        # Anything else would be stored and never applied.
        raise errors.ValidationError(
            f"{source}: record_rule apply_to must list rights from {sorted(ROW_RIGHTS)}",
            field_errors=[{"field": "apply_to", "message": "must be 'read' and/or 'write'"}],
        )
    rule_filter = payload.get("filter")
    if not isinstance(rule_filter, Mapping) or not rule_filter:
        raise errors.ValidationError(
            f"{source}: record_rule needs a non-empty 'filter' mapping",
            field_errors=[{"field": "filter", "message": "must be a non-empty mapping"}],
        )
    return TenantRecordRule(
        entity_key=entity,
        roles=tuple(roles),
        apply_to=frozenset(apply_to),
        filter=rule_filter,
    )


async def _made_access(
    connection: EngineConnection, entity: CustomEntity
) -> tuple[Mapping[str, Any], list[PermissionRow]]:
    """What :data:`_ENTITY_ACCESS_SQL` and ``meta.permission`` say of an entity made in the app.

    Rows have no roles of their own: whoever may do something with a document
    may do it with its rows.
    """
    owners: dict[str, CustomEntity] = {entity.key: entity}
    if entity.is_child:
        parents = await parents_of(connection, tenant_id=entity.tenant_id, child=entity.key)
        owners = {parent.key: parent for parent in parents.values()}
    access = {
        "is_child": entity.is_child,
        "module": NAMESPACE,
        "people_only": bool(entity.definition.get("people_only", False)),
        "rules": [],
        "parents": sorted(owners) if entity.is_child else [],
    }
    return access, [
        replace(row, entity_key=entity.key)
        for owner in owners.values()
        for row in _granted(owner, levels={0, *(int(f.get("permlevel", 0)) for f in entity.fields)})
    ]


def _builder_access(rules: Sequence[Any]) -> tuple[Mapping[str, Any], list[PermissionRow]]:
    """Who may make entities in the app: administrators, and the roles the company names.

    There is no entity behind it. ``read`` shows the definitions, ``write`` also
    makes, changes and applies them.
    """
    access = {
        "is_child": False,
        "module": NAMESPACE,
        "people_only": False,
        "rules": [],
        "parents": [],
    }
    named = [
        _parse_tenant_permission_rule(_coerce_json(rule["payload"]), source=f"rule {rule['id']}")
        for rule in rules
        if rule["kind"] == "permission_rule"
    ]
    everything = frozenset({"read", "write"})
    return access, [
        *(PermissionRow(BUILDER, role, 0, everything) for role in sorted(ADMIN_ROLES)),
        *(PermissionRow(BUILDER, rule.role, 0, rule.rights & everything) for rule in named),
    ]


async def made_entity_grants(
    connection: EngineConnection, *, tenant_id: UUID, entity_key: str
) -> list[PermissionRow]:
    """What the definition of an entity made in the app grants; nothing for a shipped one."""
    entity = (await applied_entities(connection, tenant_id=tenant_id, keys=[entity_key])).get(
        entity_key
    )
    return (await _made_access(connection, entity))[1] if entity is not None else []


def _granted(entity: CustomEntity, *, levels: Collection[int]) -> list[PermissionRow]:
    """The roles of an entity made in the app.

    Administrators have it without being named: they decide who else does.
    """
    named = {str(row["role"]) for row in entity.permissions}
    administrators = [
        PermissionRow(entity.key, role, level, frozenset(RIGHTS))
        for role in sorted(ADMIN_ROLES - named)
        for level in sorted(levels)
    ]
    return administrators + [
        PermissionRow(
            entity_key=entity.key,
            role=str(row["role"]),
            permlevel=int(row.get("permlevel", 0)),
            rights=frozenset(row["rights"]),
            if_owner=bool(row.get("if_owner", False)),
        )
        for row in entity.permissions
    ]


def _bundle_from_rows(
    entity_key: str,
    module_rows: Sequence[PermissionRow],
    entity: Any,
    customizations: Sequence[Any],
) -> PermissionBundle:
    """The bundle of one entity from its rows; ``entity`` is ``None`` for an unknown one."""
    tenant_permission_rules: list[TenantPermissionRule] = []
    tenant_record_rules: list[TenantRecordRule] = []
    for item in customizations:
        source = f"tenant customization {item['id']}"
        payload = _coerce_json(item["payload"])
        if item["kind"] == "permission_rule":
            tenant_permission_rules.append(_parse_tenant_permission_rule(payload, source=source))
        else:
            tenant_record_rules.append(_parse_tenant_record_rule(payload, source=source))
    module_rules = [
        RecordRule(
            entity_key=entity_key,
            roles=tuple(str(item) for item in (rule["roles"] or [])),
            apply_to=frozenset(str(item) for item in (rule["apply_to"] or [])),
            filter=rule["filter"],
        )
        for rule in (_coerce_json(entity["rules"]) if entity is not None else [])
    ]
    tenant_rules = [
        RecordRule(
            entity_key=rule.entity_key,
            roles=rule.roles,
            apply_to=rule.apply_to,
            filter=rule.filter,
        )
        for rule in tenant_record_rules
    ]
    return PermissionBundle(
        entity_key=entity_key,
        is_child=entity is not None and bool(entity["is_child"]),
        parents=tuple(entity["parents"] or ()) if entity is not None else (),
        module=str(entity["module"]) if entity is not None else None,
        people_only=bool(entity["people_only"]) if entity is not None else False,
        permissions=tuple(apply_tenant_permission_rules(module_rows, tenant_permission_rules)),
        record_rules=(*module_rules, *tenant_rules),
    )


@dataclass
class PermissionStore:
    """Per-request loader: module rows plus this tenant's customizations.

    Instances are cheap and hold a per-request cache keyed by
    ``(tenant_id, entity_key)``: create one per request (or per
    dependency call) and reuse it for every entity that request touches.

    ``account`` makes it the store of a service account: see the module
    documentation. Use :meth:`for_context` to get the right one for a request.
    """

    account: AccountAccess | None = None
    _cache: dict[tuple[str, str], PermissionBundle] = field(default_factory=dict)
    _user_permissions: dict[tuple[str, str], tuple[UserPermissionRow, ...]] = field(
        default_factory=dict
    )
    _blocked_modules: dict[tuple[str, str], frozenset[str]] = field(default_factory=dict)
    _document_shares: dict[tuple[str, str, str], tuple[DocumentShareRow, ...]] = field(
        default_factory=dict
    )
    #: Answers the engine derived from the rows above, kept for the request
    #: under a key of its own (what a user reaches of a child type's parents).
    derived: dict[tuple[object, ...], Any] = field(default_factory=dict)
    _role_bundles: dict[tuple[str, str], PermissionBundle] = field(default_factory=dict)

    @classmethod
    def for_context(cls, ctx: RequestContext) -> PermissionStore:
        """The store that answers for the caller of a request, person or account."""
        return cls(account=ctx.account)

    def answering_for(self, account: AccountAccess) -> PermissionStore:
        """The store of ``account``, with what this one has read about roles and people.

        For questions about many accounts at once: the grants of a record type
        and the modules blocked for a person are then read once for all of them.
        """
        return PermissionStore(
            account=account,
            _role_bundles=self._role_bundles,
            _blocked_modules=self._blocked_modules,
        )

    def _is_account(self, user_id: UUID) -> bool:
        return self.account is not None and self.account.user_id == user_id

    async def for_entity(
        self, connection: EngineConnection, *, tenant_id: UUID, entity_key: str
    ) -> PermissionBundle:
        """Load (and cache) the effective bundle for one tenant and entity."""
        cache_key = (str(tenant_id), entity_key)
        cached = self._cache.get(cache_key)
        if cached is not None:
            return cached
        bundle = await self._role_bundle(connection, tenant_id=tenant_id, entity_key=entity_key)
        if self.account is not None:
            bundle = await self._account_bundle(
                connection, self.account, tenant_id=tenant_id, bundle=bundle
            )
        self._cache[cache_key] = bundle
        return bundle

    async def _account_bundle(
        self,
        connection: EngineConnection,
        account: AccountAccess,
        *,
        tenant_id: UUID,
        bundle: PermissionBundle,
    ) -> PermissionBundle:
        """What the scopes of ``account`` open on one entity, in place of role grants."""
        scopes = await self._scopes_on(connection, account, tenant_id=tenant_id, bundle=bundle)
        blocked = await self.for_blocked_modules(
            connection, tenant_id=tenant_id, user_id=account.user_id
        )
        granted: tuple[PermissionRow, ...] = ()
        if scopes and account.guarantors and bundle.module not in blocked:
            granted = tuple(_scope_grants(bundle, scopes, account.guarantors))
        return replace(
            bundle,
            permissions=granted,
            record_rules=tuple(_guarantor_rules(bundle, account.guarantors)),
            for_account=True,
        )

    async def _scopes_on(
        self,
        connection: EngineConnection,
        account: AccountAccess,
        *,
        tenant_id: UUID,
        bundle: PermissionBundle,
        path: tuple[str, ...] = (),
    ) -> list[Scope]:
        """The scopes that count for an entity: rows have those of their documents."""
        if not bundle.is_child:
            scope = account.scope_for(bundle.entity_key)
            return [] if scope is None or bundle.people_only else [scope]
        path = (*path, bundle.entity_key)
        found: list[Scope] = []
        for parent_key in bundle.parents:
            if parent_key in path:
                continue
            parent = await self._role_bundle(connection, tenant_id=tenant_id, entity_key=parent_key)
            found += await self._scopes_on(
                connection, account, tenant_id=tenant_id, bundle=parent, path=path
            )
        return found

    async def _role_bundle(
        self, connection: EngineConnection, *, tenant_id: UUID, entity_key: str
    ) -> PermissionBundle:
        """The grants of every role on one entity, tenant rules folded in."""
        await self.read_ahead(connection, tenant_id=tenant_id, entity_keys=[entity_key])
        return self._role_bundles[str(tenant_id), entity_key]

    async def read_ahead(
        self, connection: EngineConnection, *, tenant_id: UUID, entity_keys: Collection[str]
    ) -> None:
        """Read the grants on many entities with the queries of one.

        For a caller that asks :meth:`for_entity` about a long list next.
        """
        tenant = str(tenant_id)
        wanted = [key for key in entity_keys if (tenant, key) not in self._role_bundles]
        if not wanted:
            return
        module_rows: dict[str, list[PermissionRow]] = {key: [] for key in wanted}
        for record in await connection.fetch(
            "SELECT entity_key, role, permlevel, if_owner,"
            " can_read, can_write, can_create, can_delete,"
            " can_submit, can_cancel, can_amend, can_email,"
            " can_export, can_print,"
            " can_share, can_set_user_permissions"
            " FROM meta.permission WHERE entity_key = ANY($1::text[]) AND is_active",
            wanted,
        ):
            module_rows[record["entity_key"]].append(
                PermissionRow(
                    entity_key=str(record["entity_key"]),
                    role=str(record["role"]),
                    permlevel=int(record["permlevel"]),
                    rights=frozenset(
                        right for right, column in _RIGHT_COLUMNS if bool(record[column])
                    ),
                    if_owner=bool(record["if_owner"]),
                )
            )
        entities = {
            record["key"]: record
            for record in await connection.fetch(_ENTITY_ACCESS_SQL, wanted, tenant_id)
        }
        made = await applied_entities(connection, tenant_id=tenant_id, keys=wanted)
        for key, entity in made.items():
            entities[key], module_rows[key] = await _made_access(connection, entity)
        customizations: dict[str, list[Any]] = {key: [] for key in wanted}
        for item in await connection.fetch(
            "SELECT id, target, kind, payload FROM meta.customization"
            " WHERE tenant_id = $1 AND target = ANY($2::text[])"
            " AND kind IN ('permission_rule', 'record_rule')",
            tenant_id,
            wanted,
        ):
            customizations[item["target"]].append(item)
        if BUILDER in wanted:
            entities[BUILDER], module_rows[BUILDER] = _builder_access(customizations[BUILDER])
        for key in wanted:
            self._role_bundles[tenant, key] = _bundle_from_rows(
                key, module_rows[key], entities.get(key), customizations[key]
            )

    async def for_user_permissions(
        self, connection: EngineConnection, *, tenant_id: UUID, user_id: UUID
    ) -> tuple[UserPermissionRow, ...]:
        """Load (and cache) one user's link-value restrictions (issue #92).

        For a service account: its limits, and the restrictions of each person
        who answers for it as further layers.
        """
        cache_key = (f"user-permissions:{tenant_id}", str(user_id))
        cached = self._user_permissions.get(cache_key)
        if cached is not None:
            return cached
        if self.account is not None and self._is_account(user_id):
            limits = [
                UserPermissionRow(entity_key=limit.entity, value=value)
                for limit in self.account.limits
                for value in limit.values
            ]
            for layer, guarantor in enumerate(self.account.guarantors, start=1):
                limits += [
                    replace(row, layer=layer)
                    for row in await self.for_user_permissions(
                        connection, tenant_id=tenant_id, user_id=guarantor.user_id
                    )
                ]
            self._user_permissions[cache_key] = tuple(limits)
            return tuple(limits)
        rows = tuple(
            UserPermissionRow(
                entity_key=str(record["entity_key"]),
                value=str(record["value"]),
                apply_to_all=bool(record["apply_to_all"]),
                entities=tuple(str(item) for item in (record["entities"] or [])),
                is_default=bool(record["is_default"]),
            )
            for record in await connection.fetch(
                "SELECT entity_key, value, apply_to_all, entities, is_default"
                " FROM core.user_permission WHERE tenant_id = $1 AND user_id = $2",
                tenant_id,
                user_id,
            )
        )
        self._user_permissions[cache_key] = rows
        return rows

    async def for_blocked_modules(
        self, connection: EngineConnection, *, tenant_id: UUID, user_id: UUID
    ) -> frozenset[str]:
        """Load (and cache) the module names blocked for one user (issue #92).

        For a service account: those blocked for anybody who answers for it.
        """
        if self.account is not None and self._is_account(user_id):
            # Not cached: other stores share the cache, and may ask about this
            # account with other people behind it (:meth:`answering_for`).
            return frozenset[str]().union(
                *[
                    await self.for_blocked_modules(
                        connection, tenant_id=tenant_id, user_id=guarantor.user_id
                    )
                    for guarantor in self.account.guarantors
                ]
            )
        cache_key = (f"blocked-modules:{tenant_id}", str(user_id))
        cached = self._blocked_modules.get(cache_key)
        if cached is not None:
            return cached
        blocked = frozenset(
            str(item)
            for record in await connection.fetch(
                "SELECT mp.blocked_modules FROM core.module_profile mp"
                " JOIN core.user_module_profile ump"
                " ON ump.tenant_id = mp.tenant_id AND ump.profile_id = mp.id"
                " WHERE ump.tenant_id = $1 AND ump.user_id = $2",
                tenant_id,
                user_id,
            )
            for item in (record["blocked_modules"] or [])
        )
        self._blocked_modules[cache_key] = blocked
        return blocked

    async def for_document_shares(
        self, connection: EngineConnection, *, tenant_id: UUID, user_id: UUID, entity_key: str
    ) -> tuple[DocumentShareRow, ...]:
        """Load (and cache) one user's shares of one entity (issue #92).

        Shares are made for people. A service account has none, not even those
        with everybody: they would open documents without any scope.
        """
        if self._is_account(user_id):
            return ()
        cache_key = (f"shares:{tenant_id}", str(user_id), entity_key)
        cached = self._document_shares.get(cache_key)
        if cached is not None:
            return cached
        rows = tuple(
            DocumentShareRow(
                entity_key=entity_key,
                document_id=str(record["document_id"]),
                can_write=bool(record["can_write"]),
                can_submit=bool(record["can_submit"]),
                can_share=bool(record["can_share"]),
            )
            for record in await connection.fetch(
                "SELECT document_id, can_write, can_submit, can_share"
                " FROM core.doc_share WHERE tenant_id = $1 AND entity_key = $2"
                " AND (shared_with_user_id = $3 OR shared_with_user_id IS NULL)",
                tenant_id,
                entity_key,
                user_id,
            )
        )
        self._document_shares[cache_key] = rows
        return rows


def _scope_grants(
    bundle: PermissionBundle, scopes: Sequence[Scope], guarantors: Sequence[Guarantor]
) -> list[PermissionRow]:
    """The grants that ``scopes`` give, as far as every guarantor holds them.

    Rows of a child type can belong to several scopes: then a level counts only
    when each of them opens it. Their fields are filled in with the document, so
    ``create`` there includes ``write``.

    Creating and amending are decided at level 0 for the whole document. A
    higher level only says which fields they fill in, so it opens neither where
    level 0 doesn't.
    """
    actions = frozenset[str]().union(*(scope.actions for scope in scopes))
    if bundle.is_child and "create" in actions:
        actions |= {"write"}
    levels = frozenset.intersection(*(scope.field_levels for scope in scopes))
    grants: list[PermissionRow] = []
    for level in sorted({0} | levels):
        held = [_held_at(bundle, guarantor.roles, level) for guarantor in guarantors]
        everywhere = actions & frozenset.intersection(*(full for full, _ in held))
        somewhere = actions & frozenset.intersection(*(full | own for full, own in held))
        if level and not bundle.is_child and not any("create" in row.rights for row in grants):
            everywhere -= {"create", "amend"}
            somewhere -= {"create", "amend"}
        grants += [
            PermissionRow(bundle.entity_key, _ACCOUNT_GRANT, level, rights, if_owner=if_owner)
            for rights, if_owner in ((everywhere, False), (somewhere - everywhere, True))
            if rights
        ]
    return grants


#: Stands where a role would in the grants of a service account.
_ACCOUNT_GRANT: Final = "service account"


def _held_at(
    bundle: PermissionBundle, roles: Sequence[str], level: int
) -> tuple[frozenset[str], frozenset[str]]:
    """What ``roles`` may do at a level: on every document, and on owned ones.

    Said in the actions of a scope, which differ from the rights of a role:

    - filling in a new document takes ``write`` at the level of the field, be it
      only on owned documents, so ``create`` counts together with it. Higher
      levels and rows are filled in with their document: there ``write`` alone
      is enough;
    - whoever may create may amend, and whoever may read may build reports.
    """
    everywhere: set[str] = set()
    owned: set[str] = set()
    for row in bundle.for_roles(roles):
        if row.permlevel == level:
            (owned if row.if_owner else everywhere).update(row.rights)
    fills_in = "write" in everywhere | owned
    if fills_in and (level > 0 or bundle.is_child):
        everywhere.add("create")
    for rights in (everywhere, owned):
        if not fills_in:
            rights.discard("create")
        if "create" in rights:
            rights.add("amend")
        if "read" in rights:
            rights.add("report")
    return frozenset(everywhere), frozenset(owned)


def _guarantor_rules(bundle: PermissionBundle, guarantors: Sequence[Guarantor]) -> list[RecordRule]:
    """The record rules that bind the people behind an account, for the account.

    ``$user.roles`` becomes their roles. ``$user.id`` stays, so "own" means what
    belongs to the account.
    """
    rules: list[RecordRule] = []
    for guarantor in guarantors:
        for rule in bundle.record_rules:
            if rule.roles and set(guarantor.roles).isdisjoint(rule.roles):
                continue
            bound = replace(rule, roles=(), filter=_with_roles(rule.filter, guarantor.roles))
            if bound not in rules:
                rules.append(bound)
    return rules


def _with_roles(node: Any, roles: Sequence[str]) -> Any:
    """``node`` with every ``$user.roles`` replaced by ``roles``."""
    if node == "$user.roles":
        return list(roles)
    if isinstance(node, Mapping):
        return {key: _with_roles(value, roles) for key, value in node.items()}
    if isinstance(node, (list, tuple)):
        return [_with_roles(item, roles) for item in node]
    return node


#: Whether a ``meta.entity`` row ``e`` is closed to every scope (ADR 0014).
PEOPLE_ONLY_SQL: Final = (
    "(e.is_singleton OR coalesce((e.definition ->> 'people_only')::boolean, false))"
)

#: An entity's module record rules, whether it is a child type, and which
#: entities may hold its rows: a ``table`` field in their definition, a module
#: patch or a tenant custom field. Those are candidates only: the compiled
#: parent decides (it applies the layers).
_ENTITY_ACCESS_SQL: Final = f"""
SELECT e.key, e.is_child, e.module, {PEOPLE_ONLY_SQL} AS people_only,
       coalesce((SELECT jsonb_agg(jsonb_build_object(
                    'roles', r.roles, 'apply_to', r.apply_to, 'filter', r.filter))
                   FROM meta.record_rule r
                  WHERE r.entity_key = e.key AND r.is_active), '[]'::jsonb) AS rules,
       CASE WHEN e.is_child THEN ARRAY(
           SELECT p.key FROM meta.entity p
            WHERE p.is_active AND (
               p.definition @? wanted.definition
               OR EXISTS (SELECT 1 FROM meta.patch m
                           WHERE m.target = p.key AND m.is_active AND m.payload @? wanted.patch)
               OR EXISTS (SELECT 1 FROM meta.customization c
                           WHERE c.tenant_id = $2 AND c.kind = 'custom_field'
                             AND (c.target = p.key OR starts_with(c.target, p.key || '.'))
                             AND c.payload ->> 'type' = 'table'
                             AND c.payload ->> 'target' = e.key))
            ORDER BY p.key) END AS parents
  FROM meta.entity e
 CROSS JOIN LATERAL (SELECT
    format('$.fields[*] ? (@.type == "table" && @.target == %s)', to_json(e.key))::jsonpath
        AS definition,
    format('$.add_fields[*] ? (@.type == "table" && @.target == %s)', to_json(e.key))::jsonpath
        AS patch) wanted
 WHERE e.key = ANY($1::text[])
"""  # noqa: S608 a constant condition

_RIGHT_COLUMNS: Final = (
    ("read", "can_read"),
    ("write", "can_write"),
    ("create", "can_create"),
    ("delete", "can_delete"),
    ("submit", "can_submit"),
    ("cancel", "can_cancel"),
    ("amend", "can_amend"),
    ("email", "can_email"),
    ("export", "can_export"),
    ("print", "can_print"),
    ("share", "can_share"),
    ("set_user_permissions", "can_set_user_permissions"),
)


def _coerce_json(value: Any) -> Any:
    if isinstance(value, str):
        import json

        try:
            return json.loads(value)
        except json.JSONDecodeError as exc:
            raise errors.ValidationError(
                "Stored permission data is not valid JSON",
                field_errors=[{"field": "payload", "message": "stored data is corrupt"}],
            ) from exc
    return value if value is not None else {}


_SHARE_RIGHT_COLUMNS: Final = {
    "write": "can_write",
    "submit": "can_submit",
    "share": "can_share",
}


def share_grants(row: DocumentShareRow, right: str) -> bool:
    """Whether one share carries ``right`` (read is implied by any share)."""
    if right == "read":
        return True
    column = _SHARE_RIGHT_COLUMNS.get(right)
    return column is not None and bool(getattr(row, column))


async def share_allows(
    store: PermissionStore,
    connection: EngineConnection,
    *,
    tenant_id: UUID,
    user_id: UUID,
    entity_key: str,
    right: str,
    document_id: UUID | str | None = None,
) -> bool:
    """True when a document share grants ``right`` outside the caller's roles.

    Read is implied by any share row; the other shareable rights map to
    their flag columns. With ``document_id`` the check is per-document;
    without it, any share of the entity with the right opens the gate
    (the query layer still narrows rows to the shared documents).
    """
    if right != "read" and right not in _SHARE_RIGHT_COLUMNS:
        return False
    rows = await store.for_document_shares(
        connection, tenant_id=tenant_id, user_id=user_id, entity_key=entity_key
    )
    wanted_document = None if document_id is None else str(document_id)
    for row in rows:
        if wanted_document is not None and row.document_id != wanted_document:
            continue
        if share_grants(row, right):
            return True
    return False


async def require_module_allowed(
    tx: TransactionContext,
    store: PermissionStore,
    *,
    tenant_id: UUID,
    user_id: UUID,
    entity_key: str,
) -> None:
    """Raise 403 when the caller's module profile blocks the entity's module.

    The blocked set loads once per request; compiled metadata loads only
    when the set is non-empty, so unrestricted tenants pay nothing.
    """
    blocked = await store.for_blocked_modules(tx.connection, tenant_id=tenant_id, user_id=user_id)
    if not blocked:
        return
    from erp_core.metadata.compiler import get_compiled_entity

    compiled, _ = await get_compiled_entity(tx, tenant_id=tenant_id, entity_key=entity_key)
    if compiled.module in blocked:
        raise forbidden(entity_key, "access")


def require_permission(entity_key: str, right: str) -> Callable[..., Awaitable[CurrentContext]]:
    """Build a FastAPI dependency enforcing ``right`` on ``entity_key``.

    Loads the request's permission bundle and raises 403 (naming only the
    entity and the right) when none of the caller's roles grants the
    right. Row visibility (record rules, ``if_owner``) is enforced by the
    query layer, which reads hidden rows as 404. Platform admins get no
    implicit access: the check reads role grants only.
    """
    if right not in _VALID_RIGHTS:
        raise ValueError(f"unknown right {right!r}; expected one of {sorted(_VALID_RIGHTS)}")

    async def _dependency(ctx: CurrentContext, tx: TransactionContext) -> CurrentContext:
        from uuid import UUID as _UUID

        store = PermissionStore.for_context(ctx)
        await require_module_allowed(
            tx,
            store,
            tenant_id=_UUID(ctx.tenant_id),
            user_id=_UUID(ctx.user_id),
            entity_key=entity_key,
        )
        bundle = await store.for_entity(
            tx.connection, tenant_id=_UUID(ctx.tenant_id), entity_key=entity_key
        )
        if not can(
            bundle,
            roles=ctx.roles,
            user_id=ctx.user_id,
            entity_key=entity_key,
            right=right,
            for_create=(right == "create"),
        ):
            raise forbidden(entity_key, right)
        return ctx

    return _dependency
