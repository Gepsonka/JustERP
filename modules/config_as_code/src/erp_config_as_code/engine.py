"""Export, plan and apply for tenant configuration (issue #106).

Three entry points, all taking an engine connection plus an
explicit ``tenant_id`` (every query filters by tenant, and the connection
is wrapped in a :class:`~erp_core.data.TenantConnection` so the tenant
guard checks every statement):

* :func:`export_tenant` — read the whole configuration plus the
  per-entity compiled-metadata hashes into a :class:`TenantConfig`.
* :func:`plan_for_apply` — dry run: diff a desired state against the
  target, with conflict detection (a per-item fingerprint stored at
  export is compared against the target's current value; a drifted target
  reports ``conflict`` instead of overwriting unless forced).
* :func:`apply_plan` — run the plan, one transaction per kind: a failure
  rolls back its own layer and stops, reporting what was applied.

Re-applying an export is a no-op: identifiers are natural keys and
fingerprints are content hashes, so an unchanged target plans zero
actions. The library is backend-agnostic by construction (it only needs
a connection); an API-backed backend can replace the direct one without
changing the plan format.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from erp_core import errors, sdk
from erp_core.config_kinds import (
    ApplyContext,
    ConfigKind,
    hash_canonical,
    identify,
    iter_config_kinds,
    registered_config_kinds,
    resolve_secret,
)
from erp_core.data.connection import TenantConnection
from erp_core.db import EngineConnection, EngineTransaction
from erp_core.errors import ValidationError
from erp_core.metadata.compiler import get_compiled_entity
from erp_core.sdk import EngineHandle, ensure_catalog_hooks

from erp_config_as_code.model import (
    FORMAT_VERSION,
    ApplyReport,
    ConfigAction,
    ConfigItem,
    ConfigPlan,
    ConfigPlanAction,
    TenantConfig,
)

__all__ = [
    "ApplyReport",
    "ConfigAction",
    "ConfigItem",
    "ConfigKind",
    "ConfigPlan",
    "ConfigPlanAction",
    "TenantConfig",
    "apply_plan",
    "compute_metadata_hashes",
    "export_tenant",
    "parse_desired",
    "plan_for_apply",
]


def _scope(connection: EngineConnection, tenant_id: UUID) -> EngineConnection:
    """The connection scoped to ``tenant_id`` (every statement names the tenant)."""
    return TenantConnection(connection, tenant_id)


def _ordered_kinds() -> tuple[tuple[str, ConfigKind], ...]:
    """Every known kind in engine order (kernel first, contributions after).

    Contributed kinds (a module's ``config_kinds``) resolve from the
    installed entry points on first read, so the CLI — which never runs
    module registration — sees the same kind set as the API (which
    registers at startup; same-object re-registration is a no-op).
    """
    return iter_config_kinds()


async def compute_metadata_hashes(
    connection: EngineConnection, *, tenant_id: UUID
) -> dict[str, str]:
    """Hash the canonical compiled document of every active entity.

    Uses the same canonicalization as ``tools/ci/upgrade_snapshot.py``
    (via :mod:`erp_core.config_kinds.canonical`), so the acceptance check —
    "applying to an empty tenant reproduces the same compiled metadata" —
    compares exactly what the upgrade gate compares.
    """
    rows = await connection.fetch("select key from meta.entity where is_active order by key")
    hashes: dict[str, str] = {}
    for row in rows:
        entity_key = str(row["key"])
        try:
            document, _etag = await get_compiled_entity(
                EngineTransaction(connection), tenant_id=tenant_id, entity_key=entity_key
            )
        except errors.NotFound:
            continue
        hashes[entity_key] = hash_canonical(document.model_dump())
    return hashes


def _combined_hash(hashes: Mapping[str, str]) -> str:
    return hash_canonical({key: hashes[key] for key in sorted(hashes)})


async def export_tenant(connection: EngineConnection, *, tenant_id: UUID) -> TenantConfig:
    """Export one tenant's whole configuration (reads only, never secrets)."""
    async with connection.transaction():
        connection = _scope(connection, tenant_id)
        slug = await connection.fetchval("select slug from core.tenant where id = $1", tenant_id)
        kinds: dict[str, tuple[ConfigItem, ...]] = {}
        for kind_name, kind in _ordered_kinds():
            items = await kind.export(connection, tenant_id)
            identifiers = identify(kind_name, items)
            kinds[kind_name] = tuple(
                ConfigItem(
                    identifier=identifier,
                    fingerprint=kind.fingerprint(item),
                    data=dict(item),
                )
                for identifier, item in zip(identifiers, items, strict=True)
            )
        metadata_hash = await compute_metadata_hashes(connection, tenant_id=tenant_id)
    return TenantConfig(
        format_version=1,
        tenant_slug=str(slug) if slug is not None else None,
        exported_at=datetime.now(UTC).isoformat(),
        metadata_hash=dict(metadata_hash),
        combined_hash=_combined_hash(metadata_hash),
        kinds=kinds,
    )


def parse_desired(document: Mapping[str, Any]) -> TenantConfig:
    """Validate an uploaded/plain desired state into a :class:`TenantConfig`.

    Raises :class:`erp_core.errors.ValidationError` for hostile input
    (wrong version, unknown kinds, malformed items). Stored fingerprints
    become the conflict-detection base; items without one update without
    conflicts. Identifiers are recomputed from the data, so hand-written
    documents need no identifiers — only the data each kind documents.
    """
    if not isinstance(document, Mapping):
        raise errors.ValidationError(
            "config document must be a mapping",
            field_errors=[{"field": "$", "message": "must be a mapping"}],
        )
    version = document.get("format_version")
    if version != FORMAT_VERSION:
        raise errors.ValidationError(
            f"unsupported config format_version {version!r}; expected {FORMAT_VERSION}",
            field_errors=[{"field": "format_version", "message": "unsupported version"}],
        )
    raw_kinds = document.get("kinds")
    if not isinstance(raw_kinds, Mapping):
        raise errors.ValidationError(
            "config document needs a 'kinds' mapping",
            field_errors=[{"field": "kinds", "message": "must be a mapping"}],
        )
    kinds: dict[str, tuple[ConfigItem, ...]] = {}
    known = registered_config_kinds()
    for kind_name, raw_items in raw_kinds.items():
        kind = known.get(str(kind_name))
        if kind is None:
            raise errors.ValidationError(
                f"unknown config kind {kind_name!r}; expected one of {sorted(known)}",
                field_errors=[{"field": f"kinds.{kind_name}", "message": "unknown kind"}],
            )
        if not isinstance(raw_items, list):
            raise errors.ValidationError(
                f"config kind {kind_name!r} must hold a list of items",
                field_errors=[{"field": f"kinds.{kind_name}", "message": "must be a list"}],
            )
        normalized: list[dict[str, Any]] = []
        bases: list[str | None] = []
        for index, raw in enumerate(raw_items):
            if not isinstance(raw, Mapping):
                raise errors.ValidationError(
                    f"config kind {kind_name!r} item {index} must be a mapping",
                    field_errors=[
                        {"field": f"kinds.{kind_name}[{index}]", "message": "must be a mapping"}
                    ],
                )
            # File items wrap the data with identifier/fingerprint; inline
            # items are bare data mappings (no kind uses a top-level
            # "data" key, so the wrapped shape is unambiguous).
            if "data" in raw:
                if not isinstance(raw["data"], Mapping):
                    raise errors.ValidationError(
                        f"config kind {kind_name!r} item {index} 'data' must be a mapping",
                        field_errors=[
                            {
                                "field": f"kinds.{kind_name}[{index}].data",
                                "message": "must be a mapping",
                            }
                        ],
                    )
                data = dict(raw["data"])
            else:
                data = {
                    key: value
                    for key, value in raw.items()
                    if key not in ("identifier", "fingerprint")
                }
            stored_fp = raw.get("fingerprint")
            if stored_fp is not None and not isinstance(stored_fp, str):
                raise errors.ValidationError(
                    f"config kind {kind_name!r} item {index} fingerprint must be a string",
                    field_errors=[
                        {
                            "field": f"kinds.{kind_name}[{index}].fingerprint",
                            "message": "must be a string",
                        }
                    ],
                )
            normalized.append(data)
            bases.append(stored_fp)
        identifiers = identify(kind_name, normalized)
        kinds[kind_name] = tuple(
            ConfigItem(identifier=identifier, fingerprint=base, data=item)
            for identifier, base, item in zip(identifiers, bases, normalized, strict=True)
        )
    metadata_hash = document.get("metadata_hash") or {}
    if not isinstance(metadata_hash, Mapping):
        raise errors.ValidationError(
            "config metadata_hash must be a mapping",
            field_errors=[{"field": "metadata_hash", "message": "must be a mapping"}],
        )
    slug = document.get("tenant")
    return TenantConfig(
        format_version=FORMAT_VERSION,
        tenant_slug=str(slug) if isinstance(slug, str) else None,
        exported_at=str(document.get("exported_at"))
        if isinstance(document.get("exported_at"), str)
        else None,
        metadata_hash={str(key): str(value) for key, value in metadata_hash.items()},
        combined_hash=str(document.get("combined_hash"))
        if isinstance(document.get("combined_hash"), str)
        else None,
        kinds=kinds,
    )


async def _export_current(
    connection: EngineConnection, *, tenant_id: UUID
) -> dict[str, tuple[ConfigItem, ...]]:
    """Current target state in plan shape (identifiers recomputed, base = live)."""
    current: dict[str, tuple[ConfigItem, ...]] = {}
    for kind_name, kind in _ordered_kinds():
        items = await kind.export(connection, tenant_id)
        identifiers = identify(kind_name, items)
        current[kind_name] = tuple(
            ConfigItem(
                identifier=identifier,
                fingerprint=kind.fingerprint(item),
                data=dict(item),
            )
            for identifier, item in zip(identifiers, items, strict=True)
        )
    return current


def _webhook_secret_status(
    kind: ConfigKind,
    *,
    action: str,
    data: Mapping[str, Any],
    secrets: Mapping[str, str] | None,
) -> tuple[str | None, bool, str | None]:
    """Check a webhook item's secret reference without exposing the value.

    Returns ``(ref, ok, error)``: creates and updates need a resolvable
    reference (deletes and no-ops never touch secrets).
    """
    if kind.name != "webhooks" or action not in ("create", "update"):
        return None, True, None
    ref = data.get("secret_ref")
    if ref is None:
        return None, False, f"webhook item {data.get('name')!r} has no 'secret_ref'"
    try:
        resolved = resolve_secret(str(ref), secrets)
    except errors.ValidationError as exc:
        return str(ref), False, str(exc)
    if resolved is None:
        return (
            str(ref),
            False,
            (
                f"webhook {data.get('name')!r} secret reference {ref!r} cannot be resolved"
                " in the target (set the variable or pass an explicit secret)"
            ),
        )
    return str(ref), True, None


def _file_data(desired: TenantConfig) -> dict[str, tuple[Mapping[str, Any], ...]]:
    """The items of a file, by kind, as the kinds read them."""
    return {name: tuple(item.data for item in items) for name, items in desired.kinds.items()}


async def plan_for_apply(
    connection: EngineConnection,
    *,
    tenant_id: UUID,
    desired: TenantConfig,
    force: bool = False,
    secrets: Mapping[str, str] | None = None,
    prune: bool = False,
    caller: EngineHandle | None = None,
) -> ConfigPlan:
    """Dry run: diff ``desired`` against the target tenant (never writes).

    Conflict detection compares the per-item fingerprint stored in the
    export (the base) against the target's current value: a target that
    drifted since the export reports ``conflict`` instead of overwriting,
    unless ``force`` is set. Deletes only apply when ``prune`` is set;
    otherwise they are reported with ``will_apply=False``. ``caller`` is who
    asks, for what only their rights decide; ``None`` on the command line.
    """
    async with connection.transaction():
        connection = _scope(connection, tenant_id)
        current = await _export_current(connection, tenant_id=tenant_id)
    actions: list[ConfigPlanAction] = []
    errors: list[str] = []
    file = _file_data(desired)
    for kind_name, kind in _ordered_kinds():
        live = {item.identifier: item for item in current.get(kind_name, ())}
        wanted = desired.kinds.get(kind_name, ())
        for item in wanted:
            live_item = live.get(item.identifier)
            wanted_data: Mapping[str, Any] = item.data
            if live_item is not None and kind.leave_open is not None:
                wanted_data = kind.leave_open(item.data, live_item.data)
            desired_fp = kind.fingerprint(wanted_data)
            base_fp = item.fingerprint
            if live_item is None:
                step: ConfigAction = "create"
                detail = "absent in target"
                will_apply = True
            elif live_item.fingerprint == desired_fp:
                step = "noop"
                detail = "identical"
                will_apply = False
            elif base_fp is not None and live_item.fingerprint != base_fp and not force:
                step = "conflict"
                detail = (
                    "target changed since the export recorded it;"
                    " re-export, merge, or re-apply with force"
                )
                will_apply = False
            else:
                step = "update"
                detail = (
                    "target unchanged since export; applying reviewed change"
                    if base_fp is not None and live_item.fingerprint == base_fp
                    else "differs in target"
                )
                will_apply = True
            ref, secret_ok, secret_error = _webhook_secret_status(
                kind, action=step, data=item.data, secrets=secrets
            )
            if secret_error is not None:
                errors.append(secret_error)
                will_apply = False
            if will_apply and kind.check_item is not None:
                try:
                    async with connection.transaction():
                        await kind.check_item(
                            ApplyContext(
                                connection=_scope(connection, tenant_id),
                                tenant_id=tenant_id,
                                caller=caller,
                                file=file,
                            ),
                            item.data,
                        )
                except ValidationError as exc:
                    errors.append(f"{kind_name}: {exc}")
                    will_apply = False
            actions.append(
                ConfigPlanAction(
                    kind=kind_name,
                    identifier=item.identifier,
                    action=step,
                    detail=detail,
                    current_fingerprint=live_item.fingerprint if live_item else None,
                    desired_fingerprint=desired_fp,
                    base_fingerprint=base_fp,
                    secret_ref=ref,
                    secret_ok=secret_ok,
                    will_apply=will_apply,
                )
            )
        for identifier, live_item in sorted(live.items()):
            if identifier not in {item.identifier for item in wanted}:
                delete_step: ConfigAction = "delete"
                actions.append(
                    ConfigPlanAction(
                        kind=kind_name,
                        identifier=identifier,
                        action=delete_step,
                        detail="present in target, absent in desired"
                        + ("" if prune else " (needs prune)"),
                        current_fingerprint=live_item.fingerprint,
                        desired_fingerprint=None,
                        base_fingerprint=None,
                        will_apply=prune,
                    )
                )
    return ConfigPlan(
        tenant_id=tenant_id, actions=tuple(actions), desired=desired, errors=tuple(errors)
    )


async def apply_plan(
    connection: EngineConnection,
    *,
    tenant_id: UUID,
    plan: ConfigPlan,
    secrets: Mapping[str, str] | None = None,
    prune: bool = False,
    actor: UUID | None = None,
    modules: Mapping[str, Any] | None = None,
    caller: EngineHandle | None = None,
) -> ApplyReport:
    """Run a plan: one transaction per kind, stopping after the first failure.

    Only actions with ``will_apply`` run (plus deletes when ``prune``);
    ``noop`` and unforced ``conflict`` actions never write. Every change
    flows through the kind's normal validators and the kernel audit hooks on
    the underlying tables, so applies are audited exactly like admin writes.
    """
    if plan.errors:
        return ApplyReport(ok=False, errors=plan.errors)
    pending_conflicts = [
        f"{action.kind}:{action.identifier}"
        for action in plan.actions
        if action.action == "conflict"
    ]
    if pending_conflicts:
        return ApplyReport(
            ok=False,
            errors=tuple(
                f"conflict on {name}: target changed since export (re-export or force)"
                for name in pending_conflicts
            ),
        )
    # Kinds write entity tables, from the CLI too: the kernel's catalog
    # hooks (document rules) must be in place first.
    await ensure_catalog_hooks(connection)
    ctx = ApplyContext(
        connection=connection,
        tenant_id=tenant_id,
        secrets=secrets or {},
        actor=actor,
        modules=modules,
        caller=caller,
        file=_file_data(plan.desired),
    )
    applied: dict[str, list[str]] = {}
    skipped: list[str] = []
    by_kind: dict[str, list[ConfigPlanAction]] = {}
    for action in plan.actions:
        by_kind.setdefault(action.kind, []).append(action)
    ordered = _ordered_kinds()
    desired_by_id: dict[str, dict[str, ConfigItem]] = {
        kind_name: {item.identifier: item for item in plan.desired.kinds.get(kind_name, ())}
        for kind_name, _kind in ordered
    }
    for kind_name, kind in ordered:
        todo = [
            action
            for action in by_kind.get(kind_name, [])
            if action.will_apply or (action.action == "delete" and prune)
        ]
        if not todo:
            continue
        try:
            async with sdk.publishing_transaction(connection):
                connection = _scope(connection, tenant_id)
                for action in todo:
                    if action.action == "delete":
                        current = await kind.export(connection, tenant_id)
                        identifiers = identify(kind_name, current)
                        if action.identifier not in identifiers:
                            skipped.append(f"{kind_name}:{action.identifier} (already absent)")
                            continue
                        data: Mapping[str, Any] = dict(
                            current[identifiers.index(action.identifier)]
                        )
                    else:
                        data = desired_by_id[kind_name][action.identifier].data
                    outcome = await kind.apply_item(ctx, data, action.action)
                    if outcome.startswith("skipped:"):
                        skipped.append(f"{kind_name}:{action.identifier} ({outcome})")
                    else:
                        applied.setdefault(kind_name, []).append(f"{action.identifier} ({outcome})")
        except errors.ValidationError as exc:
            return ApplyReport(
                ok=False,
                applied={name: tuple(names) for name, names in applied.items()},
                skipped=tuple(skipped),
                errors=(f"{kind_name}: {exc}",),
                failed_kind=kind_name,
            )
    return ApplyReport(
        ok=True,
        applied={name: tuple(names) for name, names in applied.items()},
        skipped=tuple(skipped),
    )
