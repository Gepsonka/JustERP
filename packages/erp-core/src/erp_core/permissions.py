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
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.db import EngineConnection
from erp_core.deps import CurrentContext, TransactionContext

__all__ = [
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
    "forbidden",
    "forbidden_document",
    "granted_permlevels",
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
    "report",
    "import",
    "export",
    "print",
    "share",
    "set_user_permissions",
)

_VALID_RIGHTS: Final = frozenset(RIGHTS)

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
    """

    entity_key: str
    value: str
    apply_to_all: bool = True
    entities: tuple[str, ...] = ()
    is_default: bool = False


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
    """

    entity_key: str
    permissions: tuple[PermissionRow, ...] = ()
    record_rules: tuple[RecordRule, ...] = ()
    is_child: bool = False
    parents: tuple[str, ...] = ()

    def for_roles(self, roles: Sequence[str]) -> tuple[PermissionRow, ...]:
        """Grants on this entity for any of ``roles`` (union semantics)."""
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
    rows: Sequence[PermissionRow], *, entity_key: str, roles: Sequence[str], right: str
) -> list[PermissionRow]:
    if right not in _VALID_RIGHTS:
        raise ValueError(f"unknown right {right!r}; expected one of {sorted(_VALID_RIGHTS)}")
    wanted = set(roles)
    return [
        row
        for row in rows
        if row.entity_key == entity_key and row.role in wanted and right in row.rights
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
    grants = _matching(bundle.permissions, entity_key=entity_key, roles=roles, right=right)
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
        row.permlevel
        for row in _matching(bundle.permissions, entity_key=entity_key, roles=roles, right=right)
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
    grants = _matching(bundle.permissions, entity_key=entity_key, roles=roles, right=right)
    if grants and all(row.if_owner for row in grants):
        clauses.append({"field": "owner_id", "op": "=", "value": user_id})
    if not clauses:
        return None
    if len(clauses) == 1:
        single = clauses[0]
        return dict(single) if isinstance(single, Mapping) else {"and": [single]}
    return {"and": list(clauses)}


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
        values = [
            row.value
            for row in rows
            if row.entity_key == target and (row.apply_to_all or entity_key in row.entities)
        ]
        if not values:
            continue
        clauses.append({"field": fieldname, "op": "in", "value": sorted(set(values))})
    own_values = [
        row.value
        for row in rows
        if row.entity_key == entity_key and (row.apply_to_all or entity_key in row.entities)
    ]
    if own_values:
        clauses.append({"field": "id", "op": "in", "value": sorted(set(own_values))})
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


@dataclass
class PermissionStore:
    """Per-request loader: module rows plus this tenant's customizations.

    Instances are cheap and hold a per-request cache keyed by
    ``(tenant_id, entity_key)``: create one per request (or per
    dependency call) and reuse it for every entity that request touches.
    """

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

    async def for_entity(
        self, connection: EngineConnection, *, tenant_id: UUID, entity_key: str
    ) -> PermissionBundle:
        """Load (and cache) the effective bundle for one tenant and entity."""
        cache_key = (str(tenant_id), entity_key)
        cached = self._cache.get(cache_key)
        if cached is not None:
            return cached
        module_rows = [
            PermissionRow(
                entity_key=str(record["entity_key"]),
                role=str(record["role"]),
                permlevel=int(record["permlevel"]),
                rights=frozenset(right for right, column in _RIGHT_COLUMNS if bool(record[column])),
                if_owner=bool(record["if_owner"]),
            )
            for record in await connection.fetch(
                "SELECT entity_key, role, permlevel, if_owner,"
                " can_read, can_write, can_create, can_delete,"
                " can_submit, can_cancel, can_amend, can_email,"
                " can_report, can_import, can_export, can_print,"
                " can_share, can_set_user_permissions"
                " FROM meta.permission WHERE entity_key = $1 AND is_active",
                entity_key,
            )
        ]
        entity = await connection.fetchrow(_ENTITY_ACCESS_SQL, entity_key, tenant_id)
        module_rules = [
            RecordRule(
                entity_key=entity_key,
                roles=tuple(str(item) for item in (rule["roles"] or [])),
                apply_to=frozenset(str(item) for item in (rule["apply_to"] or [])),
                filter=rule["filter"],
            )
            for rule in (_coerce_json(entity["rules"]) if entity is not None else [])
        ]
        customizations = await connection.fetch(
            "SELECT id, target, kind, payload FROM meta.customization"
            " WHERE tenant_id = $1 AND target = $2"
            " AND kind IN ('permission_rule', 'record_rule')",
            tenant_id,
            entity_key,
        )
        tenant_permission_rules: list[TenantPermissionRule] = []
        tenant_record_rules: list[TenantRecordRule] = []
        for item in customizations:
            source = f"tenant customization {item['id']}"
            payload = _coerce_json(item["payload"])
            if item["kind"] == "permission_rule":
                tenant_permission_rules.append(
                    _parse_tenant_permission_rule(payload, source=source)
                )
            else:
                tenant_record_rules.append(_parse_tenant_record_rule(payload, source=source))
        bundle = PermissionBundle(
            entity_key=entity_key,
            is_child=entity is not None and bool(entity["is_child"]),
            parents=tuple(entity["parents"] or ()) if entity is not None else (),
            permissions=tuple(apply_tenant_permission_rules(module_rows, tenant_permission_rules)),
            record_rules=(
                *module_rules,
                *(
                    RecordRule(
                        entity_key=rule.entity_key,
                        roles=rule.roles,
                        apply_to=rule.apply_to,
                        filter=rule.filter,
                    )
                    for rule in tenant_record_rules
                ),
            ),
        )
        self._cache[cache_key] = bundle
        return bundle

    async def for_user_permissions(
        self, connection: EngineConnection, *, tenant_id: UUID, user_id: UUID
    ) -> tuple[UserPermissionRow, ...]:
        """Load (and cache) one user's link-value restrictions (issue #92)."""
        cache_key = (f"user-permissions:{tenant_id}", str(user_id))
        cached = self._user_permissions.get(cache_key)
        if cached is not None:
            return cached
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
        """Load (and cache) the module names blocked for one user (issue #92)."""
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
        """Load (and cache) one user's shares of one entity (issue #92)."""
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


#: An entity's module record rules, whether it is a child type, and which
#: entities may hold its rows: a ``table`` field in their definition, a module
#: patch or a tenant custom field. Those are candidates only: the compiled
#: parent decides (it applies the layers).
_ENTITY_ACCESS_SQL: Final = """
SELECT e.is_child,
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
 WHERE e.key = $1
"""

_RIGHT_COLUMNS: Final = (
    ("read", "can_read"),
    ("write", "can_write"),
    ("create", "can_create"),
    ("delete", "can_delete"),
    ("submit", "can_submit"),
    ("cancel", "can_cancel"),
    ("amend", "can_amend"),
    ("email", "can_email"),
    ("report", "can_report"),
    ("import", "can_import"),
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

        store = PermissionStore()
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
