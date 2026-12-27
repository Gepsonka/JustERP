"""Tenant navigation menu (``ARCHITECTURE.md`` §12).

``GET /api/v1/meta/navigation`` serves the menu the web shell renders:
one flat entry per visible entity (plus static path entries modules
declare), grouped by the shell into sections. The shape matches what
``packages/engine-web`` parses (``navigationEntrySchema``): ``section``,
``label``, ``path`` (``/app/<entity>`` for entities, ``/app/settings/<entity>``
for singleton settings entities) and an optional Lucide ``icon`` name.
``None`` icons are omitted from the JSON entirely because the frontend
schema allows ``undefined`` but not ``null``. Singleton settings entries
carry ``"singleton": true`` and never also appear as a regular
``/app/<entity>`` row: the shell renders them in its Settings area instead
of under the app's regular navigation.

Sources, in order: the module manifests (``modules/*/module.yaml``,
shipped inside the API image at ``/app/modules``) declare the curated
entries; readable entities without a manifest entry are appended
automatically so new modules work before their manifest grows a
``navigation:`` list. Tenant customizations carry no navigation kind
(``meta.customization`` check constraint), so there is nothing tenant
specific to merge beyond permissions.

Permission aware: entity entries need the ``read`` grant (checked like
``meta.py``, owner-blind), path entries are static module declarations
shown to whoever may have the module (or holds one of the entry's
``roles``). A path entry that also names an ``entity`` is the module's own
page for it: it needs the same grant, and the entity gets no automatic row
that would open the generic list beside that page. A module blocked by the
caller's module profile contributes nothing. Child entities never appear
(there is no ``internal`` flag on ``meta.entity`` yet, so ``is_child`` is the
only exclusion), everything runs inside the request transaction so the engine
scopes it to the caller tenant. The ``ETag`` hashes the metadata version plus
the rendered content, so a permission or module change invalidates caches;
``enabled_modules`` lists the modules the tenant enabled and the caller's
profile does not block, with or without a menu entry: the shell mounts exactly
their frontends, and a module may only add buttons or pages to another's.
"""

from __future__ import annotations

import hashlib
import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Any
from uuid import UUID

from erp_core.custom_entities.applied import applied_entities
from erp_core.custom_entities.names import NAMESPACE
from erp_core.deps import CurrentContext, TransactionContext, allow_service_accounts
from erp_core.i18n import kernel_translate, translate
from erp_core.i18n.metadata_labels import label_catalogs, resolve_label
from erp_core.modules.manifest import ModuleManifest, NavigationEntry, load_manifest
from erp_core.permissions import PermissionBundle, PermissionStore
from fastapi import Depends, Request
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRouter
from pydantic import BaseModel, Field

from erp_api.i18n import resolve_request_language
from erp_api.ratelimit import require_rate_limit

router = APIRouter(prefix="/api/v1/meta", tags=["meta"], dependencies=[Depends(require_rate_limit)])


class NavigationEntryOut(BaseModel):
    """One menu row the shell renders (matches engine-web's schema).

    Singleton settings entities (issue #180) set ``singleton`` to ``True``
    and link straight to their form at ``/app/settings/<entity>``; the
    field stays ``None`` (and serializes away via ``exclude_none``) for
    every other row so older readers see an unchanged shape.
    """

    section: str = Field(min_length=1)
    label: str = Field(min_length=1)
    path: str = Field(min_length=1)
    icon: str | None = None
    singleton: bool | None = None


class NavigationResponse(BaseModel):
    """The menu plus the enabled module names."""

    navigation: list[NavigationEntryOut]
    enabled_modules: list[str] = Field(default_factory=list)


def _modules_dir() -> Path | None:
    """Locate the ``modules/`` checkout (image, env override, or repo root)."""
    override = os.environ.get("JUSTERP_MODULES_DIR")
    if override:
        candidate = Path(override)
        return candidate if candidate.is_dir() else None
    image_dir = Path("/app/modules")
    if image_dir.is_dir():
        return image_dir
    # ``erp_api/navigation.py`` -> src -> api -> apps -> repo root.
    repo_dir = Path(__file__).resolve().parents[4] / "modules"
    return repo_dir if repo_dir.is_dir() else None


@lru_cache(maxsize=1)
def _cached_modules_dir() -> str | None:
    found = _modules_dir()
    return str(found) if found is not None else None


@lru_cache(maxsize=64)
def _cached_manifest(directory: str, name: str) -> ModuleManifest | None:
    """Load one module manifest; ``None`` when the module ships none."""
    candidate = Path(directory) / name / "module.yaml"
    if not candidate.is_file():
        return None
    try:
        return load_manifest(candidate)
    except Exception:
        return None


def _manifest_for(name: str) -> ModuleManifest | None:
    directory = _cached_modules_dir()
    if directory is None:
        return None
    return _cached_manifest(directory, name)


async def enabled_modules_for(tx: TransactionContext, tenant_id: UUID) -> list[str]:
    """Modules enabled for the tenant: exactly its ``enabled`` rows, nothing else.

    No row means no optional module (strict: a tenant never gets a module it
    did not enable, so a fresh tenant sees only the kernel). The kernel
    (``core``) is never listed (§9.11): legacy ``core`` rows are filtered
    out. Kernel entities render regardless (see :func:`build_navigation`).
    """
    from erp_core.kernel import KERNEL_NAME

    from erp_api.tenant_scope import enabled_modules

    return sorted(await enabled_modules(tx, tenant_id) - {KERNEL_NAME})


def _nav_slug(path: str) -> str:
    """Stable catalog-path slug for a navigation path (``/app/x/y`` -> ``x.y``)."""
    cleaned = path.strip("/").lower()
    cleaned = cleaned.removeprefix("app/")
    return cleaned.replace("-", "_").replace(" ", "_").replace("/", ".")


def _nav_label(
    language: str,
    module: str,
    fallback: str,
    *,
    entity_key: str | None = None,
    path: str | None = None,
) -> str:
    """Localized menu label: entity metadata path or ``<module>.nav.<slug>``."""
    from erp_core.kernel import KERNEL_NAME

    if entity_key:
        return resolve_label(
            f"{entity_key}.label",
            fallback,
            language=language,
            catalogs=label_catalogs(entity_key, language),
        )
    if path:
        namespace = module or KERNEL_NAME
        key = f"{namespace}.nav.{_nav_slug(path)}"
        if namespace == KERNEL_NAME:
            return kernel_translate(key, language=language, default=fallback)
        return translate(key, language=language, default=fallback)
    return fallback


#: The menu section of entities made in the app.
_OWN_SECTION = "Own records"


def _nav_section(language: str, module: str, section: str) -> str:
    """Section label from the owning module catalog, then the kernel catalog."""
    from erp_core.kernel import KERNEL_NAME

    slug = _nav_slug(section)
    if module and module != KERNEL_NAME:
        module_key = f"{module}.nav.section.{slug}"
        localized = translate(module_key, language=language, default="")
        if localized:
            return localized
    return kernel_translate(f"nav.section.{slug}", language=language, default=section)


def _module_title(module: str) -> str:
    if module == NAMESPACE:
        return _OWN_SECTION
    manifest = _manifest_for(module)
    return manifest.title if manifest is not None and manifest.title else module


def module_label(language: str, module: str) -> str:
    """What a module is called: its ``<module>.title``, or the menu section named after it."""
    from erp_core.kernel import KERNEL_NAME

    if module == KERNEL_NAME:
        return _nav_section(language, KERNEL_NAME, "Core")
    title = translate(f"{module}.title", language=language, default="")
    return title or _nav_section(language, module, _module_title(module))


async def build_navigation(
    tx: TransactionContext,
    *,
    tenant_id: UUID,
    roles: tuple[str, ...],
    user_id: UUID,
    store: PermissionStore,
    language: str = "en",
) -> NavigationResponse:
    """Assemble the tenant- and role-scoped menu (no HTTP concerns).

    Labels come from metadata label catalogs (entity paths) and the
    ``<module>.nav.<slug>`` catalog keys (path entries); sections from
    ``nav.section.<slug>`` in the kernel catalog. Tenant string overrides
    do not cover navigation yet; the source text remains the default, so a
    missing translation never hides a menu entry.

    A service account gets the record types its scopes read, which is how a
    program finds out what it can use, and none of the pages made for people.
    """
    from erp_core.kernel import KERNEL_NAME
    from erp_core.kernel.navigation import KERNEL_NAVIGATION

    enabled = await enabled_modules_for(tx, tenant_id)
    entity_rows = await tx.connection.fetch(
        "SELECT key, module, label, is_singleton FROM meta.entity WHERE is_active AND NOT is_child"
    )
    by_key: dict[str, Any] = {str(row["key"]): row for row in entity_rows}
    made = await applied_entities(tx.connection, tenant_id=tenant_id)
    by_key |= {key: entity.listed for key, entity in made.items() if not entity.is_child}

    blocked = await store.for_blocked_modules(tx.connection, tenant_id=tenant_id, user_id=user_id)
    bundles: dict[str, PermissionBundle] = {}
    for key in by_key:
        bundles[key] = await store.for_entity(tx.connection, tenant_id=tenant_id, entity_key=key)
    role_set = set(roles)
    # What this caller may have at all: the menu and the shell's modules.
    allowed = [module for module in enabled if module not in blocked]

    def readable(entity_key: str) -> bool:
        # A module profile blocks its modules whatever the roles allow (#92).
        if by_key[entity_key]["module"] in blocked:
            return False
        return any("read" in row.rights for row in bundles[entity_key].for_roles(roles))

    def is_singleton(entity_key: str) -> bool:
        """True when the entity is a singleton settings entity (#37)."""
        return bool(by_key[entity_key]["is_singleton"])

    def entity_entry(
        *, section: str, label: str, entity_key: str, icon: str | None
    ) -> NavigationEntryOut:
        """One entity row: singletons link to their settings form (#180)."""
        if is_singleton(entity_key):
            return NavigationEntryOut(
                section=section,
                label=label,
                path=f"/app/settings/{entity_key}",
                icon=icon,
                singleton=True,
            )
        return NavigationEntryOut(
            section=section,
            label=label,
            path=f"/app/{entity_key}",
            icon=icon,
        )

    staged: list[tuple[str, NavigationEntryOut]] = []
    listed: set[str] = set()

    def declared_entry(
        module: str, entry: NavigationEntry, section: str
    ) -> NavigationEntryOut | None:
        """A curated entry, or ``None`` when the caller may not see it."""
        if entry.path is not None and store.account is not None:
            return None
        if entry.roles and role_set.isdisjoint(entry.roles):
            return None
        section = _nav_section(language, module, section)
        if entry.entity is not None:
            row = by_key.get(entry.entity)
            if row is None or str(row["module"]) != module or not readable(entry.entity):
                return None
            listed.add(entry.entity)
            if entry.path is None:
                return entity_entry(
                    section=section,
                    label=_nav_label(language, module, entry.label, entity_key=entry.entity),
                    entity_key=entry.entity,
                    icon=entry.icon,
                )
        if entry.path is None:  # The manifest parser asks for one of the two.
            return None
        return NavigationEntryOut(
            section=section,
            label=_nav_label(language, module, entry.label, path=entry.path),
            path=entry.path,
            icon=entry.icon,
        )

    # The kernel first (§9.11): curated entries, then automatic rows for
    # kernel entities without a curated entry. Kernel entities need no
    # enablement; they render for every tenant with a read grant.
    kernel_by_entity = {entry.entity: entry for entry in KERNEL_NAVIGATION if entry.entity}
    for entry in KERNEL_NAVIGATION:
        declared = declared_entry(KERNEL_NAME, entry, entry.section or "Core")
        if declared is not None:
            staged.append((KERNEL_NAME, declared))
    kernel_auto = sorted(
        (key for key, row in by_key.items() if str(row["module"]) == KERNEL_NAME),
        key=lambda key: str(by_key[key]["label"]),
    )
    for key in kernel_auto:
        if key in listed or not readable(key):
            continue
        kernel_entry = kernel_by_entity.get(key)
        staged.append(
            (
                KERNEL_NAME,
                entity_entry(
                    section=_nav_section(
                        language,
                        KERNEL_NAME,
                        kernel_entry.section if kernel_entry and kernel_entry.section else "Core",
                    ),
                    label=_nav_label(
                        language,
                        KERNEL_NAME,
                        kernel_entry.label if kernel_entry else str(by_key[key]["label"]),
                        entity_key=key,
                    ),
                    entity_key=key,
                    icon=(kernel_entry.icon if kernel_entry else None),
                ),
            )
        )
        listed.add(key)

    # Entities made in the app stand like those of a module of the company's own.
    own = [NAMESPACE] if made and NAMESPACE not in blocked else []
    for module in [*allowed, *own]:
        manifest = _manifest_for(module) if module != NAMESPACE else None
        title = _module_title(module)
        for entry in manifest.navigation if manifest is not None else ():
            declared = declared_entry(module, entry, entry.section or title)
            if declared is not None:
                staged.append((module, declared))
        # Entities without a manifest entry get an automatic row so new
        # modules appear before their manifest grows a navigation list.
        auto = sorted(
            (key for key, row in by_key.items() if str(row["module"]) == module),
            key=lambda key: str(by_key[key]["label"]),
        )
        for key in auto:
            if key in listed or not readable(key):
                continue
            staged.append(
                (
                    module,
                    entity_entry(
                        section=_nav_section(language, module, title),
                        label=_nav_label(
                            language,
                            module,
                            str(by_key[key]["label"]),
                            entity_key=key,
                        ),
                        entity_key=key,
                        icon=None,
                    ),
                )
            )

    # Runtime frontend bundles (issue #67, §17.5 Phase 2): path entries a
    # runtime module declares in its `bundle.json` navigation. Only for
    # modules enabled for the tenant and installed in the database; like
    # manifest path entries they carry no entity permission of their own.
    bundle_rows = await tx.connection.fetch(
        "select b.module, b.navigation from meta.frontend_bundle b "
        "join meta.installed_module i on i.name = b.module and i.state = 'installed' "
        "where b.module = any($1)",
        allowed,
    )
    for row in bundle_rows:
        module = str(row["module"])
        raw_navigation = row["navigation"]
        navigation_value: object = raw_navigation
        if isinstance(raw_navigation, str):
            try:
                navigation_value = json.loads(raw_navigation)
            except json.JSONDecodeError:
                continue
        if not isinstance(navigation_value, list):
            continue
        for item in navigation_value:
            if not isinstance(item, dict):
                continue
            bundle_section = item.get("section")
            bundle_label = item.get("label")
            nav_path = item.get("path")
            if not all(
                isinstance(value, str) and value
                for value in (bundle_section, bundle_label, nav_path)
            ):
                continue
            if not str(nav_path).startswith("/"):
                continue
            nav_icon = item.get("icon")
            staged.append(
                (
                    module,
                    NavigationEntryOut(
                        section=_nav_section(language, module, str(bundle_section)),
                        label=_nav_label(language, module, str(bundle_label), path=str(nav_path)),
                        path=str(nav_path),
                        icon=nav_icon if isinstance(nav_icon, str) else None,
                    ),
                )
            )

    return NavigationResponse(navigation=[entry for _, entry in staged], enabled_modules=allowed)


async def _metadata_version(tx: TransactionContext) -> int:
    value = await tx.connection.fetchval("SELECT version FROM meta.metadata_version WHERE id = 1")
    return int(value or 0)


@router.get(
    "/navigation",
    response_model=NavigationResponse,
    responses={304: {"description": "Navigation unchanged (ETag match)"}},
)
@allow_service_accounts
async def read_navigation(
    request: Request, ctx: CurrentContext, tx: TransactionContext
) -> Response:
    """Return the caller's menu: visible entities grouped by module section (§12)."""
    try:
        user_id = UUID(ctx.user_id)
    except ValueError:
        user_id = None
    language = await resolve_request_language(
        tx.connection,
        tenant_id=UUID(ctx.tenant_id),
        user_id=user_id,
        accept_language=request.headers.get("accept-language"),
    )
    response = await build_navigation(
        tx,
        tenant_id=UUID(ctx.tenant_id),
        roles=tuple(ctx.roles),
        user_id=UUID(ctx.user_id),
        store=PermissionStore.for_context(ctx),
        language=language,
    )
    version = await _metadata_version(tx)
    fingerprint = hashlib.sha256(
        json.dumps(response.model_dump(mode="json", exclude_none=True), sort_keys=True).encode()
    ).hexdigest()[:16]
    etag = f'"{version}:{fingerprint}:{language}"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag})
    return JSONResponse(
        content=response.model_dump(mode="json", exclude_none=True),
        headers={"ETag": etag, "Content-Language": language},
    )
