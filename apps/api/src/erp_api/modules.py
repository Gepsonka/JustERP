"""Module catalog and per-tenant activation (``ARCHITECTURE.md`` §9).

``GET /api/v1/modules`` is the catalog the Apps admin UI (#84) is built
on: every module in the distribution with its manifest fields (``application``,
``category``, ``summary``, ``icon``), its database state from
``meta.installed_module``, its tenant state from ``meta.tenant_module``,
and the enabled dependents that block disabling it. ``POST
.../enable`` / ``.../disable`` preview (``preview: true``) and apply the
same dependency closure, auto-install bridge, and cascade plans the CLI
uses (``erp_core.modules.activation``), so the UI and the CLI cannot
diverge.

Auth: reading the catalog needs any authenticated tenant member;
enabling or disabling needs the ``Tenant Admin`` role (same gate as the
customization endpoints). Install/upgrade/uninstall are platform-admin
operations served by the background-job endpoints in ``platform.py``
(``POST /api/v1/platform/modules/...``); the catalog marks modules
that are not installed so tenant admins are never offered to enable
them, and platform operators get Install/Upgrade/Uninstall actions
with the same dependency-impact previews.

Manifests are read fresh on every request (no cache): the catalog is an
admin screen, not a hot path, and tests point ``JUSTERP_MODULES_DIR`` at
throwaway manifests without fighting a cold ``lru_cache``.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Annotated, Final
from uuid import UUID

from erp_core import errors
from erp_core.deps import CurrentContext, TransactionContext
from erp_core.modules.activation import plan_disable, plan_enable
from erp_core.modules.errors import ModuleActivationError
from erp_core.modules.features import build_degradation, invalidate_feature_cache
from erp_core.modules.manifest import ModuleManifest, load_manifest
from erp_core.modules.registration import Module
from erp_core.permissions import PermissionStore, forbidden
from erp_core.registries import EngineRegistries, get_engine_registries
from fastapi import Depends
from fastapi.routing import APIRouter
from pydantic import BaseModel, Field

from erp_api.ratelimit import require_rate_limit

router = APIRouter(
    prefix="/api/v1/modules", tags=["modules"], dependencies=[Depends(require_rate_limit)]
)

_ADMIN_ROLE: Final = "Tenant Admin"


class UnmetUseOut(BaseModel):
    """One ``uses`` entry with no provider in the build (read-only, §9.12).

    The Apps catalog renders this as "works without X, feature Y off":
    ``fallback`` says what the missing feature degrades to and
    ``providers`` names the modules to add for full functionality.
    """

    feature: str = Field(min_length=1)
    fallback: str = Field(min_length=1)
    providers: list[str] = Field(default_factory=list)


class FeatureUseOut(BaseModel):
    """One declared feature dependency with its fallback contract."""

    feature: str = Field(min_length=1)
    fallback: str = Field(min_length=1)
    reason: str | None = None


class ModuleSummaryOut(BaseModel):
    """One catalog row: manifest display fields plus both states."""

    name: str = Field(min_length=1)
    title: str = Field(min_length=1)
    application: bool = False
    category: str | None = None
    summary: str | None = None
    icon: str | None = None
    installed: bool = False
    enabled: bool = False
    dependents: list[str] = Field(default_factory=list)
    unmet_uses: list[UnmetUseOut] = Field(default_factory=list)


class ProvidedEntityOut(BaseModel):
    """One entity a module provides: its key plus the display label."""

    key: str = Field(min_length=1)
    label: str = Field(min_length=1)


class ModuleDetailOut(ModuleSummaryOut):
    """Catalog row plus the full manifest for the detail drawer."""

    description: str | None = None
    author: str | None = None
    website: str | None = None
    version: str = Field(min_length=1)
    depends: list[str] = Field(default_factory=list)
    auto_install: bool | list[str] = False
    demo: list[str] = Field(default_factory=list)
    provides_entities: list[ProvidedEntityOut] = Field(default_factory=list)
    provides_roles: list[str] = Field(default_factory=list)
    provides_features: list[str] = Field(default_factory=list)
    uses: list[FeatureUseOut] = Field(default_factory=list)


class EnableRequest(BaseModel):
    """``preview=true`` returns the plan without writing anything."""

    preview: bool = False


class EnableResultOut(BaseModel):
    """Dependency-ordered enable plan, applied unless previewed."""

    requested: str = Field(min_length=1)
    to_enable: list[str] = Field(default_factory=list)
    already_enabled: list[str] = Field(default_factory=list)
    applied: bool = False


class DisableRequest(BaseModel):
    """``preview=true`` shows the cascade; ``force=true`` applies it."""

    preview: bool = False
    force: bool = False


class DisableResultOut(BaseModel):
    """Cascade plan: the target plus every dependent disabled with it."""

    target: str = Field(min_length=1)
    to_disable: list[str] = Field(default_factory=list)
    unaffected: list[str] = Field(default_factory=list)
    applied: bool = False


def _modules_dir() -> Path | None:
    """Locate the ``modules/`` checkout (same search as navigation)."""
    override = os.environ.get("JUSTERP_MODULES_DIR")
    if override:
        candidate = Path(override)
        return candidate if candidate.is_dir() else None
    image_dir = Path("/app/modules")
    if image_dir.is_dir():
        return image_dir
    # ``erp_api/modules.py`` -> src -> api -> apps -> repo root.
    repo_dir = Path(__file__).resolve().parents[4] / "modules"
    return repo_dir if repo_dir.is_dir() else None


def _load_manifests() -> dict[str, ModuleManifest]:
    """Every manifest in the distribution, keyed by module name.

    The kernel (``core``) is never listed (§9.11): a stray ``modules/core``
    directory is ignored.
    """
    from erp_core.kernel import KERNEL_NAME

    directory = _modules_dir()
    if directory is None:
        return {}
    manifests: dict[str, ModuleManifest] = {}
    for candidate in sorted(directory.glob("*/module.yaml")):
        try:
            manifest = load_manifest(candidate)
        except Exception:  # noqa: S112 one unreadable item is skipped; the rest still load
            continue
        if manifest.name == KERNEL_NAME:
            continue
        manifests[manifest.name] = manifest
    return manifests


def _refuse_colliding_prefix(manifests: dict[str, ModuleManifest], name: str) -> None:
    """Refuse a module whose ``api_prefix`` would collide once installed (409).

    Checked before any plan is computed or applied, so the refusal changes
    nothing (issue #221, ``ARCHITECTURE.md`` §9.11). Modules without a
    stable prefix always pass.
    """
    from erp_core.modules.api_prefixes import ApiPrefixCollisionError, check_module_prefix

    from erp_api.module_routers import kernel_app_route_paths

    try:
        check_module_prefix(name, manifests, kernel_app_route_paths())
    except ApiPrefixCollisionError as exc:
        raise errors.ConflictError(str(exc)) from exc


async def _tenant_enabled(tx: TransactionContext, tenant_id: UUID) -> set[str]:
    from erp_core.kernel import KERNEL_NAME

    rows = await tx.connection.fetch(
        "SELECT module FROM meta.tenant_module WHERE tenant_id = $1 AND state = 'enabled'",
        tenant_id,
    )
    return {str(row["module"]) for row in rows} - {KERNEL_NAME}


async def _installed(tx: TransactionContext) -> dict[str, str]:
    rows = await tx.connection.fetch("SELECT name, state FROM meta.installed_module")
    return {str(row["name"]): str(row["state"]) for row in rows}


def _dependents(name: str, enabled: set[str], manifests: dict[str, ModuleManifest]) -> list[str]:
    """Enabled modules that would break if ``name`` were disabled."""
    try:
        plan = plan_disable(name, enabled, manifests)
    except ModuleActivationError:
        return sorted(enabled - {name})
    return sorted(set(plan.to_disable) - {name})


def _degradation_for(
    manifests: dict[str, ModuleManifest],
) -> dict[str, list[UnmetUseOut]]:
    """Static degradation per module (duplicate providers degrade to empty)."""
    try:
        entries = build_degradation(manifests)
    except Exception:
        return {}
    grouped: dict[str, list[UnmetUseOut]] = {}
    for entry in entries:
        grouped.setdefault(entry.module, []).append(
            UnmetUseOut(
                feature=entry.feature,
                fallback=entry.fallback,
                providers=list(entry.providers),
            )
        )
    return grouped


def _summarize(
    name: str,
    manifest: ModuleManifest,
    *,
    installed: dict[str, str],
    enabled: set[str],
    manifests: dict[str, ModuleManifest],
    degradation: dict[str, list[UnmetUseOut]] | None = None,
) -> ModuleSummaryOut:
    return ModuleSummaryOut(
        name=name,
        title=manifest.title or name,
        application=manifest.application,
        category=manifest.category,
        summary=manifest.summary,
        icon=manifest.icon,
        installed=installed.get(name) == "installed",
        enabled=name in enabled,
        dependents=_dependents(name, enabled, manifests) if name in enabled else [],
        unmet_uses=list((degradation or {}).get(name, [])),
    )


def _require_admin(ctx: CurrentContext, name: str, right: str) -> None:
    if _ADMIN_ROLE not in ctx.roles:
        raise forbidden(f"module:{name}", right)


def _load_module_instances() -> dict[str, Module]:
    """Installed ``Module`` objects for ``on_install`` hooks (tests override)."""
    try:
        from erp_core.modules.discovery import discover_modules

        return dict(discover_modules())
    except Exception:
        return {}


async def _provides(
    name: str,
    manifest: ModuleManifest,
    *,
    tx: TransactionContext,
    tenant_id: UUID,
    roles: tuple[str, ...],
) -> tuple[list[ProvidedEntityOut], list[str]]:
    """Entities and roles a module provides, scoped to what the caller may see.

    Entities union the manifest's ``provides.entities`` (the only source
    for modules that are not installed) with the module's rows in
    ``meta.entity`` (the installed truth, carrying display labels), then
    keep only what the caller could already see through navigation: the
    same ``read``-grant check ``build_navigation`` applies, so a plain
    member never learns entity labels they may not read. Roles have no
    per-module installed state (``core.role`` is per tenant), so they
    come from the manifest alone; they are assignment labels, not data.
    """
    rows = await tx.connection.fetch(
        "SELECT key, label FROM meta.entity WHERE module = $1 AND is_active AND NOT is_child",
        name,
    )
    labels = {str(row["key"]): str(row["label"]) for row in rows}
    candidates = list(dict.fromkeys([*manifest.provides_entities, *labels]))
    store = PermissionStore()
    role_set = set(roles)
    entities: list[ProvidedEntityOut] = []
    for key in candidates:
        bundle = await store.for_entity(tx.connection, tenant_id=tenant_id, entity_key=key)
        if not any(row.role in role_set and "read" in row.rights for row in bundle.permissions):
            continue
        entities.append(ProvidedEntityOut(key=key, label=labels.get(key, key)))
    return entities, list(manifest.provides_roles)


@router.get("", response_model=list[ModuleSummaryOut])
async def list_modules(ctx: CurrentContext, tx: TransactionContext) -> list[ModuleSummaryOut]:
    """Catalog every module in the distribution with both states (§9.2)."""
    manifests = _load_manifests()
    tenant_id = UUID(ctx.tenant_id)
    installed = await _installed(tx)
    enabled = await _tenant_enabled(tx, tenant_id)
    degradation = _degradation_for(manifests)
    return [
        _summarize(
            name,
            manifest,
            installed=installed,
            enabled=enabled,
            manifests=manifests,
            degradation=degradation,
        )
        for name, manifest in sorted(manifests.items())
    ]


@router.get("/{name}", response_model=ModuleDetailOut)
async def module_detail(name: str, ctx: CurrentContext, tx: TransactionContext) -> ModuleDetailOut:
    """Full manifest plus states for one module (404 when not distributed)."""
    manifests = _load_manifests()
    manifest = manifests.get(name)
    if manifest is None:
        raise errors.NotFound(f"Unknown module: {name!r}")
    tenant_id = UUID(ctx.tenant_id)
    installed = await _installed(tx)
    enabled = await _tenant_enabled(tx, tenant_id)
    summary = _summarize(
        name,
        manifest,
        installed=installed,
        enabled=enabled,
        manifests=manifests,
        degradation=_degradation_for(manifests),
    )
    entities, roles = await _provides(
        name, manifest, tx=tx, tenant_id=tenant_id, roles=tuple(ctx.roles)
    )
    return ModuleDetailOut(
        **summary.model_dump(),
        description=manifest.description,
        author=manifest.author,
        website=manifest.website,
        version=str(manifest.version),
        depends=list(manifest.depends),
        auto_install=list(manifest.auto_install)
        if isinstance(manifest.auto_install, tuple)
        else manifest.auto_install,
        demo=list(manifest.demo),
        provides_entities=entities,
        provides_roles=roles,
        provides_features=list(manifest.provides_features),
        uses=[
            FeatureUseOut(feature=use.feature, fallback=use.fallback, reason=use.reason)
            for use in manifest.uses
        ],
    )


@router.post("/{name}/enable", response_model=EnableResultOut)
async def enable_module(
    name: str,
    body: EnableRequest,
    ctx: CurrentContext,
    tx: TransactionContext,
    # Install hooks write and ask other modules' services: these must be
    # registered, even on the first request of a process (#443).
    _registries: Annotated[EngineRegistries, Depends(get_engine_registries)],
) -> EnableResultOut:
    """Enable a module, resolving and enabling missing dependencies first.

    Enabling ``inventory`` while ``sales`` is already enabled also enables
    the ``sales_inventory`` bridge. Only modules installed in the database
    can be enabled; ``preview=true`` returns the ordered plan unchanged.
    """
    from erp_core.kernel import KERNEL_NAME

    if name == KERNEL_NAME:
        raise errors.ValidationError(
            "module 'core': core is the kernel and is always present"
            " (§9.11, issue #218); it needs no enablement."
        )
    _require_admin(ctx, name, "write")
    manifests = _load_manifests()
    if name not in manifests:
        raise errors.NotFound(f"Unknown module: {name!r}")
    tenant_id = UUID(ctx.tenant_id)
    enabled = await _tenant_enabled(tx, tenant_id)
    try:
        plan = plan_enable({name}, enabled, manifests)
    except ModuleActivationError as exc:
        raise errors.ValidationError(str(exc)) from exc
    # A colliding stable prefix can never boot: refuse everything the plan
    # would enable before applying anything, so refusal changes nothing
    # (issue #221). Preview mode is refused the same way (it must stay
    # applicable to be meaningful).
    for candidate in plan.to_enable:
        _refuse_colliding_prefix(manifests, candidate)
    if not body.preview and plan.to_enable:
        installed = await _installed(tx)
        missing = [item for item in plan.to_enable if installed.get(item) != "installed"]
        if missing:
            raise errors.ValidationError(
                f"module(s) not installed (run `erp modules install` first): {', '.join(missing)}"
            )
        from erp_core.modules.lifecycle import apply_enable_plan

        try:
            await apply_enable_plan(
                tx.connection,
                tenant_id=tenant_id,
                plan=plan,
                modules=_load_module_instances(),
            )
        except ModuleActivationError as exc:
            raise errors.ValidationError(str(exc)) from exc
        # Enablement feeds feature availability (§9.12): refresh the cache.
        invalidate_feature_cache(str(tenant_id))
    return EnableResultOut(
        requested=name,
        to_enable=list(plan.to_enable),
        already_enabled=list(plan.already_enabled),
        applied=not body.preview,
    )


@router.post("/{name}/disable", response_model=DisableResultOut)
async def disable_module(
    name: str, body: DisableRequest, ctx: CurrentContext, tx: TransactionContext
) -> DisableResultOut:
    """Disable a module, keeping its data so it can be re-enabled.

    Disabling previews every enabled module that would also be disabled
    (dependents plus ``auto_install`` bridges whose triggers break) and
    needs ``force=true`` to proceed while others are affected.
    """
    from erp_core.kernel import KERNEL_NAME

    if name == KERNEL_NAME:
        raise errors.ValidationError(
            "module 'core': core is the kernel and is always present"
            " (§9.11, issue #218); it cannot be disabled."
        )
    _require_admin(ctx, name, "write")
    manifests = _load_manifests()
    if name not in manifests:
        raise errors.NotFound(f"Unknown module: {name!r}")
    tenant_id = UUID(ctx.tenant_id)
    enabled = await _tenant_enabled(tx, tenant_id)
    if name not in enabled:
        return DisableResultOut(target=name, unaffected=sorted(enabled), applied=True)
    try:
        plan = plan_disable(name, enabled, manifests)
    except ModuleActivationError as exc:
        raise errors.ValidationError(str(exc)) from exc
    if body.preview:
        return DisableResultOut(
            target=name,
            to_disable=list(plan.to_disable),
            unaffected=list(plan.unaffected),
            applied=False,
        )
    extra = [item for item in plan.to_disable if item != name]
    if extra and not body.force:
        conflict = errors.ConflictError(
            f"refusing to disable {name!r} while {', '.join(extra)} need it;"
            " re-run with force=true to disable them too (data is kept)"
        )
        conflict.details["target"] = name
        conflict.details["to_disable"] = list(plan.to_disable)
        conflict.details["unaffected"] = list(plan.unaffected)
        raise conflict
    from erp_core.modules.lifecycle import apply_disable_plan

    await apply_disable_plan(tx.connection, tenant_id=tenant_id, plan=plan)
    # Enablement feeds feature availability (§9.12): refresh the cache.
    invalidate_feature_cache(str(tenant_id))
    return DisableResultOut(
        target=name,
        to_disable=list(plan.to_disable),
        unaffected=list(plan.unaffected),
        applied=True,
    )
