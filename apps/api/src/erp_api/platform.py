"""Platform API: deployment operators, not tenants (``ARCHITECTURE.md`` §15.1).

Every route here needs the ``platform_admin`` JWT claim (``core.platform_admin``,
stamped from ``erp_core.kernel.claims`` by the auth sidecar). A Tenant Admin is not a platform
admin: anything without the claim fails with 403. A platform admin has **no
tenant data access**: these routes never open a tenant transaction, never
read business tables, and return only platform-level facts (names, states,
counts of tenants per module). Documents, users' personal data, and
per-tenant configuration never appear — tenant user emails are deliberately
absent from every response (the create response echoes only the
request-supplied admin email plus a one-time password).

Database access uses owner-level connections (``DATABASE_URL``, like the
``erp`` CLI), not the tenant-scoped engine pool: global tables such as
``core.tenant`` are invisible to engine sessions scoped to one tenant, and
``core.platform_job`` has no engine policy at all (tenant admins must not
read platform jobs). The auth sidecar's internal secret
(``AUTH_INTERNAL_SECRET``) is read from the environment only when creating
a tenant admin login, is sent as a bearer header, and never appears in a
response or a log.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import secrets
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Annotated, Any
from uuid import UUID

import asyncpg
from erp_core import errors
from erp_core.data import (
    NOW,
    Append,
    insert,
    raw_write,
    update,
    upsert,
)
from erp_core.db import CheckedConnection, CommitOutcomeUnknownError, settled_transaction
from erp_core.deps import RequestContext, bearer_scheme, get_verifier
from erp_core.kernel.schema.writes import kernel_table
from erp_core.metadata.sync import INSTALLED_MODULE
from erp_core.modules.activation import plan_disable
from erp_core.modules.errors import ModuleActivationError
from erp_core.modules.manifest import ModuleManifest, load_manifest
from erp_core.modules.pydeps import LockPackage
from erp_core.modules.registration import Module
from erp_core.platform import PLATFORM_MODULE_LOCK_KEY, is_valid_module_name
from erp_core.platform.modules import (
    PlatformModuleError,
    check_before_migrating,
    ensure_modules,
    ordered_closure,
)
from erp_core.platform.tenants import (
    PlatformTenantError,
    enable_plan_for,
    fetch_installed_names,
    fetch_tenant_id,
    is_valid_slug,
)
from erp_core.registries import EngineRegistries, get_engine_registries
from erp_core.tables import ROLE, TENANT, TENANT_MODULE, USER, USER_ROLE
from fastapi import Depends, Query, Response
from fastapi.routing import APIRouter
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, Field

from erp_api.auth_admin import get_admin_client
from erp_api.owner_db import owner_dsn

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/platform", tags=["platform"])

#: Tenant slugs for the uninstall preview: platform facts, not personal data.
_SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")

#: Background module-operation tasks, kept so exceptions are never dropped
#: silently (each task logs and records its own failure on its job row).
_PLATFORM_TASKS: set[asyncio.Task[None]] = set()

PLATFORM_JOB = kernel_table("core.platform_job")


# ---------------------------------------------------------------------------
# Auth: platform admins only, with or without a tenant claim
# ---------------------------------------------------------------------------


async def require_platform_admin(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> RequestContext:
    """Verify the bearer token and require the ``platform_admin`` claim.

    Unlike the tenant request context, this accepts operator tokens without
    a ``tenant_id`` claim (a fresh deployment has no tenants for the
    operator to belong to): the tenant field is a ``""`` placeholder that
    is never used for data access — every query here runs on an
    owner-level connection, never a tenant transaction. Anything without
    ``platform_admin: true`` fails with 403, including tenant admins.
    """
    if (
        credentials is None
        or credentials.scheme.lower() != "bearer"
        or not credentials.credentials.strip()
    ):
        from fastapi import HTTPException, status

        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    from erp_core.auth import TokenVerificationError

    try:
        claims = await get_verifier().verify_token(credentials.credentials.strip())
    except TokenVerificationError as exc:
        logger.info("rejected platform bearer token: %s", exc)
        from fastapi import HTTPException, status

        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    if claims.get("platform_admin") is not True:
        raise errors.PermissionDenied("Platform admin access required")
    subject = claims.get("sub")
    if not isinstance(subject, str) or not subject:
        from fastapi import HTTPException, status

        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    tenant_claim = claims.get("tenant_id")
    tenant_id = tenant_claim if isinstance(tenant_claim, str) and tenant_claim else ""
    roles_claim = claims.get("roles", ())
    roles: tuple[str, ...] = (
        tuple(roles_claim)
        if isinstance(roles_claim, (list, tuple)) and all(isinstance(r, str) for r in roles_claim)
        else ()
    )
    return RequestContext(
        user_id=subject,
        tenant_id=tenant_id,
        roles=roles,
        platform_admin=True,
        principal_type="user",
        scopes=(),
    )


PlatformContext = Annotated[RequestContext, Depends(require_platform_admin)]


# ---------------------------------------------------------------------------
# Owner connections, manifests, identity users
# ---------------------------------------------------------------------------


def _modules_dir() -> Path | None:
    """Locate the ``modules/`` checkout (same search as the catalog)."""
    override = os.environ.get("JUSTERP_MODULES_DIR")
    if override:
        candidate = Path(override)
        return candidate if candidate.is_dir() else None
    image_dir = Path("/app/modules")
    if image_dir.is_dir():
        return image_dir
    repo_dir = Path(__file__).resolve().parents[4] / "modules"
    return repo_dir if repo_dir.is_dir() else None


def _load_manifests(modules_dir: Path | None = None) -> dict[str, ModuleManifest]:
    """Every manifest in the distribution, keyed by module name.

    The kernel (``core``) is never listed (§9.11).
    """
    from erp_core.kernel import KERNEL_NAME

    directory = modules_dir if modules_dir is not None else _modules_dir()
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


#: Injectable identity user creator: tests set a fake so no network or real
#: credentials are involved; production calls the auth sidecar through
#: :mod:`erp_api.auth_admin` (shared with the users API, issue #215).
AuthUserCreator = Callable[[str, str], Awaitable[str]]
_auth_user_creator: AuthUserCreator | None = None


def set_auth_user_creator(creator: AuthUserCreator | None) -> None:
    """Override the identity user creation (tests only)."""
    global _auth_user_creator
    _auth_user_creator = creator


async def _create_auth_user(email: str, password: str) -> str:
    """Create a verified identity user through the auth sidecar; return its id."""
    if _auth_user_creator is not None:
        return await _auth_user_creator(email, password)
    return await get_admin_client().create_user(email, password=password, email_verified=True)


async def _delete_auth_user(user_id: str) -> None:
    """Best-effort cleanup when tenant creation fails after the auth insert."""
    if _auth_user_creator is not None:
        return
    try:
        await get_admin_client().delete_user(user_id)
    except errors.IntegrationError:
        return


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------


class HealthOut(BaseModel):
    status: str = "ok"
    database: str = "ok"
    installed_modules: int = 0
    tenants: int = 0


class TenantSummaryOut(BaseModel):
    slug: str
    name: str
    status: str
    enabled_modules: list[str] = Field(default_factory=list)
    users: int = 0


class TenantCreateRequest(BaseModel):
    slug: str = Field(min_length=2, max_length=63)
    name: str | None = Field(default=None, max_length=200)
    admin_email: str = Field(min_length=3, max_length=320)
    modules: list[str] = Field(default_factory=list)


class TenantCreateOut(BaseModel):
    slug: str
    name: str
    status: str = "active"
    enabled_modules: list[str] = Field(default_factory=list)
    admin_email: str
    admin_password_once: str = Field(
        description="Generated one-time password: store it now, it is never stored or shown again."
    )


class TenantDetailOut(BaseModel):
    slug: str
    name: str
    status: str
    enabled_modules: list[str] = Field(default_factory=list)
    users: int = 0


class TenantModuleEnableRequest(BaseModel):
    preview: bool = False


class TenantModuleEnableOut(BaseModel):
    requested: str
    to_enable: list[str] = Field(default_factory=list)
    already_enabled: list[str] = Field(default_factory=list)
    applied: bool = False


class TenantModuleDisableRequest(BaseModel):
    preview: bool = False
    force: bool = False


class TenantModuleDisableOut(BaseModel):
    target: str
    to_disable: list[str] = Field(default_factory=list)
    unaffected: list[str] = Field(default_factory=list)
    applied: bool = False


class PlatformModuleOut(BaseModel):
    name: str
    title: str
    application: bool = False
    available_version: str | None = None
    installed_version: str | None = None
    state: str = "available"
    tenants_using: int = 0


class ModulePlanOut(BaseModel):
    module: str
    to_install: list[str] = Field(default_factory=list)
    already_installed: list[str] = Field(default_factory=list)
    pending_migrations: dict[str, int] = Field(default_factory=dict)
    applied: bool = False


class JobOut(BaseModel):
    id: str
    operation: str
    module: str
    state: str
    progress: dict[str, Any] = Field(default_factory=dict)
    log: str = ""
    error: str | None = None
    requested_by: str | None = None
    created_at: str = ""
    updated_at: str = ""
    finished_at: str | None = None


class UninstallPreviewOut(BaseModel):
    module: str
    dependents: list[str] = Field(default_factory=list)
    enabled_tenants: list[str] = Field(default_factory=list)
    enabled_tenants_count: int = 0
    requires_confirm: str = ""
    applied: bool = False


class UninstallRequest(BaseModel):
    confirm: str | None = None
    purge: bool = False


# ---------------------------------------------------------------------------
# Small DB helpers (owner connections, parameterized throughout)
# ---------------------------------------------------------------------------


def _job_out(row: Mapping[str, Any]) -> JobOut:
    import json as _json

    progress = row["progress"]
    if isinstance(progress, str):
        try:
            parsed: Any = _json.loads(progress)
        except ValueError:
            parsed = {}
        progress_obj = parsed if isinstance(parsed, dict) else {}
    elif isinstance(progress, dict):
        progress_obj = dict(progress)
    else:
        progress_obj = {}
    requested = row["requested_by"]
    return JobOut(
        id=str(row["id"]),
        operation=str(row["operation"]),
        module=str(row["module"]),
        state=str(row["state"]),
        progress=progress_obj,
        log=str(row["log"] or ""),
        error=str(row["error"]) if row["error"] is not None else None,
        requested_by=str(requested) if requested is not None else None,
        created_at=row["created_at"].isoformat() if row["created_at"] is not None else "",
        updated_at=row["updated_at"].isoformat() if row["updated_at"] is not None else "",
        finished_at=row["finished_at"].isoformat() if row["finished_at"] is not None else None,
    )


def _check_module_name(name: str) -> None:
    """Whitelist a module name before it reaches the filesystem or SQL."""
    from erp_core.kernel import KERNEL_NAME

    if not is_valid_module_name(name):
        raise errors.ValidationError(f"invalid module name: {name!r}")
    if name == KERNEL_NAME:
        raise errors.ValidationError(
            "module 'core': core is the kernel and is always present"
            " (§9.11, issue #218); it is never a module operation."
        )


def _refuse_colliding_prefixes(manifests: dict[str, ModuleManifest], names: list[str]) -> None:
    """Refuse modules whose ``api_prefix`` would collide once installed (409).

    Checked before any job row is created or plan applied, so the refusal
    changes nothing (issue #221, ``ARCHITECTURE.md`` §9.11). Modules
    without a stable prefix always pass.
    """
    from erp_core.modules.api_prefixes import ApiPrefixCollisionError, check_module_prefix

    from erp_api.module_routers import kernel_app_route_paths

    kernel_paths = kernel_app_route_paths()
    for name in names:
        try:
            check_module_prefix(name, manifests, kernel_paths)
        except ApiPrefixCollisionError as exc:
            raise errors.ConflictError(str(exc)) from exc


def _load_module_instances() -> dict[str, Module]:
    """Installed ``Module`` objects for lifecycle hooks (tests override)."""
    try:
        from erp_core.modules.discovery import discover_modules

        return dict(discover_modules())
    except Exception:
        return {}


async def _running_job(conn: asyncpg.Connection) -> asyncpg.Record | None:
    return await conn.fetchrow(
        "select id, operation, module from core.platform_job"
        " where state in ('queued', 'running') order by created_at limit 1"
    )


async def _append_log(conn: asyncpg.Connection, job_id: UUID, line: str) -> None:
    await update(
        conn,
        PLATFORM_JOB,
        job_id,
        {"log": Append(line if line.endswith("\n") else line + "\n"), "updated_at": NOW},
    )


async def _set_job(
    conn: asyncpg.Connection,
    job_id: UUID,
    *,
    state: str,
    progress: dict[str, Any] | None = None,
    error: str | None = None,
    finish: bool = False,
) -> None:
    import json as _json

    values: dict[str, Any] = {"state": state, "error": error, "updated_at": NOW}
    if progress is not None:
        values["progress"] = _json.dumps(progress)
    if finish:
        values["finished_at"] = NOW
    await update(conn, PLATFORM_JOB, job_id, values)


# ---------------------------------------------------------------------------
# Health and tenants
# ---------------------------------------------------------------------------


@router.get("/health", response_model=HealthOut)
async def platform_health(ctx: PlatformContext) -> HealthOut:
    """Deployment health for operators: database plus platform-level counts."""
    del ctx  # the platform_admin claim already gated this route.
    conn = await asyncpg.connect(owner_dsn(), connection_class=CheckedConnection)
    try:
        await conn.fetchval("select 1")
        installed = await conn.fetchval("select count(*) from meta.installed_module") or 0
        tenants = await conn.fetchval("select count(*) from core.tenant") or 0
    finally:
        await conn.close()
    return HealthOut(installed_modules=int(installed), tenants=int(tenants))


@router.get("/tenants", response_model=list[TenantSummaryOut])
async def platform_list_tenants(ctx: PlatformContext) -> list[TenantSummaryOut]:
    """List tenants: slugs, names, statuses, enabled modules, user counts.

    No personal data: user emails and ids never appear, only the count.
    """
    del ctx
    conn = await asyncpg.connect(owner_dsn(), connection_class=CheckedConnection)
    try:
        rows = await conn.fetch(
            "select t.slug, t.name, t.status,"
            " (select count(*) from meta.tenant_module m"
            " where m.tenant_id = t.id and m.state = 'enabled') as modules,"
            " (select count(distinct user_id) from core.user_role r"
            " where r.tenant_id = t.id) as users"
            " from core.tenant t order by t.slug"
        )
        out: list[TenantSummaryOut] = []
        for record in rows:
            tenant_id = await fetch_tenant_id(conn, str(record["slug"]))
            enabled: list[str] = []
            if tenant_id is not None:
                mod_rows = await conn.fetch(
                    "select module from meta.tenant_module"
                    " where tenant_id = $1 and state = 'enabled' order by module",
                    tenant_id,
                )
                enabled = [str(r["module"]) for r in mod_rows]
            out.append(
                TenantSummaryOut(
                    slug=str(record["slug"]),
                    name=str(record["name"]),
                    status=str(record["status"]),
                    enabled_modules=enabled,
                    users=int(record["users"] or 0),
                )
            )
        return out
    finally:
        await conn.close()


@router.post("/tenants", response_model=TenantCreateOut, status_code=201)
async def platform_create_tenant(
    ctx: PlatformContext, body: TenantCreateRequest
) -> TenantCreateOut:
    """Create a tenant with a Tenant Admin login (the API form of ``erp tenant create``).

    Enables the requested modules through the activation planner, creates
    the admin as an identity user through the auth sidecar, and
    returns the generated password **once** — it is never stored or logged.
    Re-running with the same slug fails with 409. The kernel needs no
    enablement and is never listed.
    """
    slug = body.slug.strip()
    if not is_valid_slug(slug):
        raise errors.ValidationError(
            f"invalid tenant slug: {body.slug!r} (2-63 chars, lowercase, digits, dashes)"
        )
    email = body.admin_email.strip()
    if "@" not in email or len(email) > 320:
        raise errors.ValidationError(f"invalid admin email: {body.admin_email!r}")
    display_name = (body.name or slug).strip() or slug
    if not 1 <= len(display_name) <= 200:
        raise errors.ValidationError("tenant name must be 1-200 characters")

    conn = await asyncpg.connect(owner_dsn(), connection_class=CheckedConnection)
    try:
        if await fetch_tenant_id(conn, slug) is not None:
            raise errors.ConflictError(f"tenant {slug!r} already exists")
        manifests = _load_manifests()
        installed = await fetch_installed_names(conn)
        try:
            plan = enable_plan_for(list(body.modules), manifests, installed)
        except PlatformTenantError as exc:
            raise errors.ValidationError(str(exc)) from exc
        _refuse_colliding_prefixes(manifests, plan)
    finally:
        await conn.close()

    password = secrets.token_urlsafe(18)
    auth_user_id = await _create_auth_user(email, password)
    try:
        auth_uuid = UUID(auth_user_id)
    except ValueError as exc:
        await _delete_auth_user(auth_user_id)
        raise errors.ValidationError("auth admin API returned an invalid user id") from exc

    conn = await asyncpg.connect(owner_dsn(), connection_class=CheckedConnection)
    try:
        # Re-check the slug inside the write transaction: two concurrent
        # creates race here, and the unique constraint is the arbiter.
        async with settled_transaction(conn, owner_dsn()):
            existing = await conn.fetchval("select id from core.tenant where slug = $1", slug)
            if existing is not None:
                raise errors.ConflictError(f"tenant {slug!r} already exists")
            tenant = await insert(conn, TENANT, {"name": display_name, "slug": slug})
            tenant_id = UUID(str(tenant["id"]))
            role = await insert(
                conn,
                ROLE,
                {"name": "Tenant Admin", "description": "Full tenant administration"},
                tenant_id=tenant_id,
            )
            await insert(
                conn,
                USER,
                {"id": auth_uuid, "active_tenant_id": tenant_id, "display_name": email},
            )
            await insert(
                conn,
                USER_ROLE,
                {"user_id": auth_uuid, "role_id": role["id"]},
                tenant_id=tenant_id,
            )
            from erp_core.modules.activation import EnablePlan
            from erp_core.modules.errors import ModuleActivationError
            from erp_core.modules.lifecycle import apply_enable_plan

            try:
                await apply_enable_plan(
                    conn,
                    tenant_id=tenant_id,
                    plan=EnablePlan(to_enable=tuple(plan), already_enabled=()),
                    modules=_load_module_instances(),
                )
            except ModuleActivationError as exc:
                raise errors.ValidationError(str(exc)) from exc
    except CommitOutcomeUnknownError:
        # The tenant may exist: deleting its admin's account would lock it out.
        logger.exception("creating tenant %s: kept sign-in account %s", slug, auth_user_id)
        raise
    except Exception:
        await _delete_auth_user(auth_user_id)
        raise
    finally:
        await conn.close()
    # The password travels in this response only; nothing above logged it.
    _ = ctx
    return TenantCreateOut(
        slug=slug,
        name=display_name,
        enabled_modules=plan,
        admin_email=email,
        admin_password_once=password,
    )


@router.get("/tenants/{slug}", response_model=TenantDetailOut)
async def platform_get_tenant(ctx: PlatformContext, slug: str) -> TenantDetailOut:
    """One tenant: identity, enabled modules, and user count (no personal data)."""
    del ctx
    if not is_valid_slug(slug):
        raise errors.NotFound(f"Unknown tenant: {slug!r}")
    conn = await asyncpg.connect(owner_dsn(), connection_class=CheckedConnection)
    try:
        row = await conn.fetchrow("select id, name, status from core.tenant where slug = $1", slug)
        if row is None:
            raise errors.NotFound(f"Unknown tenant: {slug!r}")
        tenant_id = UUID(str(row["id"]))
        mod_rows = await conn.fetch(
            "select module from meta.tenant_module"
            " where tenant_id = $1 and state = 'enabled' order by module",
            tenant_id,
        )
        users = await conn.fetchval(
            "select count(distinct user_id) from core.user_role where tenant_id = $1", tenant_id
        )
        return TenantDetailOut(
            slug=slug,
            name=str(row["name"]),
            status=str(row["status"]),
            enabled_modules=[str(r["module"]) for r in mod_rows],
            users=int(users or 0),
        )
    finally:
        await conn.close()


@router.post("/tenants/{slug}/modules/{module}/enable", response_model=TenantModuleEnableOut)
async def platform_enable_tenant_module(
    ctx: PlatformContext,
    slug: str,
    module: str,
    body: TenantModuleEnableRequest,
    # As on the tenant's own route: install hooks need the services (#443).
    _registries: Annotated[EngineRegistries, Depends(get_engine_registries)],
) -> TenantModuleEnableOut:
    """Enable a module for a tenant (same plan semantics as the tenant API)."""
    del ctx
    if not is_valid_slug(slug):
        raise errors.NotFound(f"Unknown tenant: {slug!r}")
    _check_module_name(module)
    conn = await asyncpg.connect(owner_dsn(), connection_class=CheckedConnection)
    try:
        tenant_id = await fetch_tenant_id(conn, slug)
        if tenant_id is None:
            raise errors.NotFound(f"Unknown tenant: {slug!r}")
        manifests = _load_manifests()
        if module not in manifests:
            raise errors.NotFound(f"Unknown module: {module!r}")
        enabled_rows = await conn.fetch(
            "select module from meta.tenant_module where tenant_id = $1 and state = 'enabled'",
            tenant_id,
        )
        enabled = {str(r["module"]) for r in enabled_rows}
        installed = await fetch_installed_names(conn)
        try:
            plan = enable_plan_for([module], manifests, installed, already_enabled=enabled)
        except PlatformTenantError as exc:
            raise errors.ValidationError(str(exc)) from exc
        _refuse_colliding_prefixes(manifests, plan)
        already = [module] if module in enabled else []
        if not body.preview and plan:
            from erp_core.modules.activation import EnablePlan
            from erp_core.modules.errors import ModuleActivationError
            from erp_core.modules.lifecycle import apply_enable_plan

            try:
                await apply_enable_plan(
                    conn,
                    tenant_id=tenant_id,
                    plan=EnablePlan(to_enable=tuple(plan), already_enabled=tuple(already)),
                    modules=_load_module_instances(),
                )
            except ModuleActivationError as exc:
                raise errors.ValidationError(str(exc)) from exc
        return TenantModuleEnableOut(
            requested=module, to_enable=plan, already_enabled=already, applied=not body.preview
        )
    finally:
        await conn.close()


@router.post("/tenants/{slug}/modules/{module}/disable", response_model=TenantModuleDisableOut)
async def platform_disable_tenant_module(
    ctx: PlatformContext, slug: str, module: str, body: TenantModuleDisableRequest
) -> TenantModuleDisableOut:
    """Disable a module for a tenant (data kept; same force semantics as the tenant API)."""
    del ctx
    if not is_valid_slug(slug):
        raise errors.NotFound(f"Unknown tenant: {slug!r}")
    _check_module_name(module)
    conn = await asyncpg.connect(owner_dsn(), connection_class=CheckedConnection)
    try:
        tenant_id = await fetch_tenant_id(conn, slug)
        if tenant_id is None:
            raise errors.NotFound(f"Unknown tenant: {slug!r}")
        manifests = _load_manifests()
        if module not in manifests:
            raise errors.NotFound(f"Unknown module: {module!r}")
        enabled_rows = await conn.fetch(
            "select module from meta.tenant_module where tenant_id = $1 and state = 'enabled'",
            tenant_id,
        )
        enabled = {str(r["module"]) for r in enabled_rows}
        if module not in enabled:
            return TenantModuleDisableOut(target=module, unaffected=sorted(enabled), applied=True)
        try:
            plan = plan_disable(module, enabled, manifests)
        except ModuleActivationError as exc:
            raise errors.ValidationError(str(exc)) from exc
        if body.preview:
            return TenantModuleDisableOut(
                target=module,
                to_disable=list(plan.to_disable),
                unaffected=list(plan.unaffected),
                applied=False,
            )
        extra = [name for name in plan.to_disable if name != module]
        if extra and not body.force:
            conflict = errors.ConflictError(
                f"refusing to disable {module!r} while {', '.join(extra)} need it;"
                " re-run with force=true to disable them too (data is kept)"
            )
            conflict.details["target"] = module
            conflict.details["to_disable"] = list(plan.to_disable)
            conflict.details["unaffected"] = list(plan.unaffected)
            raise conflict
        from erp_core.modules.lifecycle import apply_disable_plan

        await apply_disable_plan(conn, tenant_id=tenant_id, plan=plan)
        return TenantModuleDisableOut(
            target=module,
            to_disable=list(plan.to_disable),
            unaffected=list(plan.unaffected),
            applied=True,
        )
    finally:
        await conn.close()


# ---------------------------------------------------------------------------
# Module catalog (database state) and background install/upgrade/uninstall
# ---------------------------------------------------------------------------


@router.get("/modules", response_model=list[PlatformModuleOut])
async def platform_list_modules(ctx: PlatformContext) -> list[PlatformModuleOut]:
    """Database-level catalog: available vs installed versions plus tenant counts.

    Counts of tenants per module are platform facts; no per-tenant
    configuration or personal data is returned.
    """
    del ctx
    from erp_core.kernel import KERNEL_NAME

    manifests = _load_manifests()
    conn = await asyncpg.connect(owner_dsn(), connection_class=CheckedConnection)
    try:
        installed_rows = await conn.fetch("select name, version, state from meta.installed_module")
        installed = {str(r["name"]): (str(r["version"]), str(r["state"])) for r in installed_rows}
        installed.pop(KERNEL_NAME, None)  # legacy rows: the kernel is never listed.
        count_rows = await conn.fetch(
            "select module, count(*)::int as tenants from meta.tenant_module"
            " where state = 'enabled' group by module"
        )
        counts = {str(r["module"]): int(r["tenants"]) for r in count_rows}
        counts.pop(KERNEL_NAME, None)
        names = sorted(set(manifests) | set(installed))
        out: list[PlatformModuleOut] = []
        for name in names:
            manifest = manifests.get(name)
            version, state = installed.get(name, ("", "available"))
            out.append(
                PlatformModuleOut(
                    name=name,
                    title=(manifest.title if manifest else None) or name,
                    application=manifest.application if manifest else False,
                    available_version=str(manifest.version) if manifest else None,
                    installed_version=version or None if name in installed else None,
                    state=state if name in installed else "available",
                    tenants_using=counts.get(name, 0),
                )
            )
        return out
    finally:
        await conn.close()


async def _pending_migrations(
    conn: asyncpg.Connection, names: list[str], modules_dir: Path
) -> dict[str, int]:
    """Pending (on-disk but unapplied) migration counts per module."""
    from erp_core.modules.migrations import migration_files, read_applied

    pending: dict[str, int] = {}
    for name in names:
        files = migration_files(modules_dir / name / "migrations")
        applied = await read_applied(conn, name)
        pending[name] = len([p for p in files if p.name not in applied])
    return pending


@router.post("/modules/{name}/install", response_model=JobOut | ModulePlanOut)
async def platform_install_module(
    ctx: PlatformContext,
    name: str,
    response: Response,
    preview: Annotated[bool, Query()] = False,
) -> JobOut | ModulePlanOut:
    """Install a module at database level as a background job (202 + job id).

    ``?preview=true`` returns the dependency-ordered plan with pending
    migration counts and runs nothing. Otherwise a job row is created and
    the operation runs in the background; poll ``GET /platform/jobs/{id}``.
    One module operation runs at a time: a queued or running job elsewhere
    fails this call with 409.
    """
    _check_module_name(name)
    manifests = _load_manifests()
    if name not in manifests:
        raise errors.NotFound(f"Unknown module: {name!r}")
    try:
        ordered = ordered_closure([name], manifests)
    except PlatformModuleError as exc:
        raise errors.ValidationError(str(exc)) from exc
    _refuse_colliding_prefixes(manifests, ordered)
    modules_dir = _modules_dir()
    if modules_dir is None:
        raise errors.ValidationError("no modules directory is available on this deployment")
    # Preview gate: refuse fast on missing system libs (the job re-validates).
    conn = await asyncpg.connect(owner_dsn(), connection_class=CheckedConnection)
    try:
        if preview:
            _refuse_missing_system_libraries(ordered, manifests)
            pending = await _pending_migrations(conn, ordered, modules_dir)
            installed = await fetch_installed_names(conn)
            if response is not None:
                response.status_code = 200
            return ModulePlanOut(
                module=name,
                to_install=[m for m in ordered if m not in installed],
                already_installed=[m for m in ordered if m in installed],
                pending_migrations=pending,
            )
        busy = await _running_job(conn)
        if busy is not None:
            conflict = errors.ConflictError(
                f"module operation {busy['operation']} on {busy['module']!r} is already running;"
                " one module operation at a time"
            )
            conflict.details["job_id"] = str(busy["id"])
            raise conflict
        try:
            requested_by = UUID(ctx.user_id)
        except ValueError:
            requested_by = None
        row = await insert(
            conn,
            PLATFORM_JOB,
            {
                "operation": "install",
                "module": name,
                "state": "queued",
                "requested_by": requested_by,
                "progress": "{}",
            },
        )
        job = _job_out(row)
    finally:
        await conn.close()
    _launch_job(UUID(job.id), "install", name, str(modules_dir), ctx.user_id)
    if response is not None:
        response.status_code = 202
    return job


@router.post("/modules/{name}/upgrade", response_model=JobOut | ModulePlanOut)
async def platform_upgrade_module(
    ctx: PlatformContext,
    name: str,
    response: Response,
    preview: Annotated[bool, Query()] = False,
) -> JobOut | ModulePlanOut:
    """Upgrade a module at database level as a background job (202 + job id).

    Same preview and single-operation semantics as install. The job is
    idempotent: a repeat run with no new migrations and no YAML change is
    a no-op success.
    """
    _check_module_name(name)
    manifests = _load_manifests()
    if name not in manifests:
        raise errors.NotFound(f"Unknown module: {name!r}")
    try:
        ordered = ordered_closure([name], manifests)
    except PlatformModuleError as exc:
        raise errors.ValidationError(str(exc)) from exc
    _refuse_colliding_prefixes(manifests, ordered)
    modules_dir = _modules_dir()
    if modules_dir is None:
        raise errors.ValidationError("no modules directory is available on this deployment")
    # Preview gate: refuse fast on missing system libs (the job re-validates).
    conn = await asyncpg.connect(owner_dsn(), connection_class=CheckedConnection)
    try:
        if preview:
            _refuse_missing_system_libraries(ordered, manifests)
            pending = await _pending_migrations(conn, ordered, modules_dir)
            installed = await fetch_installed_names(conn)
            if response is not None:
                response.status_code = 200
            return ModulePlanOut(
                module=name,
                to_install=[m for m in ordered if m not in installed],
                already_installed=[m for m in ordered if m in installed],
                pending_migrations=pending,
            )
        busy = await _running_job(conn)
        if busy is not None:
            conflict = errors.ConflictError(
                f"module operation {busy['operation']} on {busy['module']!r} is already running;"
                " one module operation at a time"
            )
            conflict.details["job_id"] = str(busy["id"])
            raise conflict
        try:
            requested_by = UUID(ctx.user_id)
        except ValueError:
            requested_by = None
        row = await insert(
            conn,
            PLATFORM_JOB,
            {
                "operation": "upgrade",
                "module": name,
                "state": "queued",
                "requested_by": requested_by,
                "progress": "{}",
            },
        )
        job = _job_out(row)
    finally:
        await conn.close()
    _launch_job(UUID(job.id), "upgrade", name, str(modules_dir), ctx.user_id)
    if response is not None:
        response.status_code = 202
    return job


def _uninstall_dependents(target: str, manifests: dict[str, ModuleManifest]) -> list[str]:
    """Installed-or-distributed modules that require ``target`` (sorted)."""
    dependents: list[str] = []
    for name, manifest in manifests.items():
        if name == target:
            continue
        required = {req.name for req in manifest.requirements}
        if target in required:
            dependents.append(name)
    return sorted(dependents)


@router.post("/modules/{name}/uninstall", response_model=JobOut | UninstallPreviewOut)
async def platform_uninstall_module(
    ctx: PlatformContext,
    name: str,
    response: Response,
    preview: Annotated[bool, Query()] = False,
    body: UninstallRequest | None = None,
) -> JobOut | UninstallPreviewOut:
    """Uninstall a module at database level as a background job (202 + job id).

    ``?preview=true`` lists the installed dependents and the tenants that
    have the module enabled, and runs nothing. Otherwise the body must
    carry ``{"confirm": "<module>"}`` naming the module explicitly;
    uninstalling while installed dependents remain fails with 409
    (uninstall dependents first). Uninstall never drops data: it disables
    the module for every tenant and marks it ``to_remove`` (hidden from
    navigation); destroying tables is a separate ``purge`` step that this
    slice deliberately does not offer (``purge: true`` is refused).
    """
    _check_module_name(name)
    manifests = _load_manifests()
    if name not in manifests:
        raise errors.NotFound(f"Unknown module: {name!r}")
    conn = await asyncpg.connect(owner_dsn(), connection_class=CheckedConnection)
    try:
        installed_rows = await conn.fetch(
            "select name from meta.installed_module where name = $1", name
        )
        installed_dependents = [
            dep
            for dep in _uninstall_dependents(name, manifests)
            if await conn.fetchval(
                "select 1 from meta.installed_module where name = $1 and state = 'installed'", dep
            )
            is not None
        ]
        tenant_rows = await conn.fetch(
            "select t.slug from meta.tenant_module m join core.tenant t on t.id = m.tenant_id"
            " where m.module = $1 and m.state = 'enabled' order by t.slug",
            name,
        )
        enabled_tenants = [str(r["slug"]) for r in tenant_rows]
        if preview:
            if response is not None:
                response.status_code = 200
            return UninstallPreviewOut(
                module=name,
                dependents=installed_dependents,
                enabled_tenants=enabled_tenants,
                enabled_tenants_count=len(enabled_tenants),
                requires_confirm=name,
            )
        payload = body or UninstallRequest()
        if payload.purge:
            raise errors.ValidationError(
                "purge (destroying tables) is not offered in this slice:"
                " uninstall keeps all data; re-enable the module to restore it"
            )
        if payload.confirm != name:
            conflict = errors.ConflictError(
                f"uninstall of {name!r} needs an explicit confirm field naming the module"
            )
            conflict.details["module"] = name
            conflict.details["dependents"] = installed_dependents
            conflict.details["enabled_tenants"] = enabled_tenants
            conflict.details["requires_confirm"] = name
            raise conflict
        if installed_dependents:
            conflict = errors.ConflictError(
                f"refusing to uninstall {name!r} while {', '.join(installed_dependents)}"
                " are still installed; uninstall dependents first"
            )
            conflict.details["module"] = name
            conflict.details["dependents"] = installed_dependents
            conflict.details["enabled_tenants"] = enabled_tenants
            raise conflict
        if not installed_rows:
            raise errors.ValidationError(f"module {name!r} is not installed; nothing to uninstall")
        busy = await _running_job(conn)
        if busy is not None:
            conflict = errors.ConflictError(
                f"module operation {busy['operation']} on {busy['module']!r} is already running;"
                " one module operation at a time"
            )
            conflict.details["job_id"] = str(busy["id"])
            raise conflict
        try:
            requested_by = UUID(ctx.user_id)
        except ValueError:
            requested_by = None
        row = await insert(
            conn,
            PLATFORM_JOB,
            {
                "operation": "uninstall",
                "module": name,
                "state": "queued",
                "requested_by": requested_by,
                "progress": "{}",
            },
        )
        job = _job_out(row)
    finally:
        await conn.close()
    _launch_job(UUID(job.id), "uninstall", name, "", ctx.user_id)
    if response is not None:
        response.status_code = 202
    return job


@router.get("/jobs/{job_id}", response_model=JobOut)
async def platform_get_job(ctx: PlatformContext, job_id: str) -> JobOut:
    """One platform job: state, progress, safe log, and failure reason.

    Job ids are unguessable UUIDs; tenant admins (non-platform tokens)
    fail with 403 before any lookup, so platform jobs are never visible
    outside operators.
    """
    del ctx
    try:
        job_uuid = UUID(job_id)
    except ValueError as exc:
        raise errors.NotFound(f"Unknown job: {job_id!r}") from exc
    conn = await asyncpg.connect(owner_dsn(), connection_class=CheckedConnection)
    try:
        row = await conn.fetchrow("select * from core.platform_job where id = $1", job_uuid)
    finally:
        await conn.close()
    if row is None:
        raise errors.NotFound(f"Unknown job: {job_id!r}")
    return _job_out(row)


# ---------------------------------------------------------------------------
# Background runner (poll-friendly progress, failed is explicit, re-runnable)
# ---------------------------------------------------------------------------


def _launch_job(job_id: UUID, operation: str, module: str, modules_dir: str, actor: str) -> None:
    """Schedule a module operation without blocking the 202 response."""
    task = asyncio.create_task(_run_module_job(job_id, operation, module, modules_dir, actor))
    _PLATFORM_TASKS.add(task)
    task.add_done_callback(_PLATFORM_TASKS.discard)


async def _run_module_job(
    job_id: UUID, operation: str, module: str, modules_dir: str, actor: str
) -> None:
    """Execute one platform job, updating progress so polling sees it run."""
    del actor  # recorded on the job row at creation; the runner needs no identity.
    conn = await asyncpg.connect(owner_dsn(), connection_class=CheckedConnection)
    try:
        locked = await conn.fetchval("select pg_try_advisory_lock($1)", PLATFORM_MODULE_LOCK_KEY)
        if not locked:
            await _set_job(
                conn,
                job_id,
                state="failed",
                progress={"step": "lock", "detail": "another module operation is running"},
                error="another module operation is running; retry when it finishes",
                finish=True,
            )
            return
        try:
            await _set_job(
                conn, job_id, state="running", progress={"step": "start", "module": module}
            )
            if operation in ("install", "upgrade"):
                await _run_ensure(conn, job_id, operation, module, Path(modules_dir))
            elif operation == "uninstall":
                await _run_uninstall(conn, job_id, module)
            else:  # pragma: no cover - guarded by the table check constraint
                raise RuntimeError(f"unknown platform operation {operation!r}")
        finally:
            await conn.execute("select pg_advisory_unlock($1)", PLATFORM_MODULE_LOCK_KEY)
    except Exception as exc:
        safe = f"{type(exc).__name__}: {exc}"
        logger.warning("platform job %s (%s %s) failed: %s", job_id, operation, module, safe)
        try:
            await _set_job(conn, job_id, state="failed", error=safe[:2000], finish=True)
            await _append_log(conn, job_id, f"failed: {safe[:500]}")
            await _mark_to_upgrade(conn, module)
        except Exception:
            logger.exception("platform job %s could not record its failure", job_id)
    finally:
        await conn.close()


def _module_system_requirements(
    manifest: ModuleManifest,
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """System-level needs for one manifest: ``(debian, shared libs, python imports)``.

    Debian packages and shared libraries cannot be installed at runtime, so
    the preview and the job refuse upfront when they are missing. Python
    imports are installable: they are verified only after the pip step.
    """
    debian = tuple(manifest.system_dependencies)
    system_libraries = tuple(
        check.name for check in manifest.available_when if check.kind == "system_library"
    )
    python_imports = tuple(
        check.name for check in manifest.available_when if check.kind == "python_import"
    )
    return debian, system_libraries, python_imports


def _platform_lock(modules_dir: Path) -> tuple[dict[str, LockPackage], Path | None]:
    """Parse the platform lock next to ``modules_dir`` (best effort).

    Returns ``(packages, lock_path)`` with ``lock_path`` ``None`` when no
    ``uv.lock`` sits next to the modules directory — callers name it in
    their error instead of a bare "run `uv lock`".
    """
    from erp_core.modules.pydeps import parse_uv_lock

    candidate = modules_dir.parent / "uv.lock"
    if not candidate.is_file():
        return {}, None
    return parse_uv_lock(candidate), candidate


def _modules_needing_system_install(
    ordered: list[str], manifests: dict[str, ModuleManifest]
) -> list[tuple[str, tuple[str, ...], tuple[str, ...]]]:
    """``(module, debian, shared libs)`` for modules with system prerequisites.

    Python imports are installable at job time, so they are not part of
    this precondition — see ``verify_python_imports`` after the install.
    """
    needing: list[tuple[str, tuple[str, ...], tuple[str, ...]]] = []
    for target in ordered:
        manifest = manifests.get(target)
        if manifest is None:
            continue
        debian, system_libraries, _ = _module_system_requirements(manifest)
        if debian or system_libraries:
            needing.append((target, debian, system_libraries))
    return needing


async def _validate_runtime_system_dependencies(
    conn: asyncpg.Connection,
    job_id: UUID,
    ordered: list[str],
    manifests: dict[str, ModuleManifest],
) -> None:
    """Refuse when a runtime install needs system libraries."""
    from erp_core.modules.runtime import validate_runtime_install

    for target, debian, system_libraries in _modules_needing_system_install(ordered, manifests):
        try:
            # dpkg-query runs per package (up to 10 s each): keep it off-loop.
            await asyncio.to_thread(
                validate_runtime_install,
                module=target,
                debian=debian,
                system_libraries=system_libraries,
            )
        except ValueError as exc:
            await _append_log(conn, job_id, f"refused: {exc}"[:500])
            raise PlatformModuleError(str(exc)) from exc


async def _install_runtime_python_requirements(
    conn: asyncpg.Connection,
    job_id: UUID,
    ordered: list[str],
    modules_dir: Path,
    manifests: dict[str, ModuleManifest],
) -> None:
    """Install missing Python requirements into the module store."""
    from erp_core.modules.runtime import (
        install_python_requirements,
        missing_python_packages,
        python_requirements_for_module,
        verify_python_imports,
    )

    lock, lock_path = await asyncio.to_thread(_platform_lock, modules_dir)
    for target in ordered:
        try:
            requirements = python_requirements_for_module(modules_dir, target)
        except ValueError as exc:
            await _append_log(conn, job_id, f"refused: {exc}"[:500])
            raise PlatformModuleError(str(exc)) from exc
        if not requirements:
            continue
        if not lock and lock_path is None:
            await _append_log(
                conn,
                job_id,
                f"refused: module {target!r} needs Python requirements but no "
                f"platform lock was found next to {modules_dir} (expected "
                f"{modules_dir.parent / 'uv.lock'}): rebuild the image with the "
                "module included instead of installing it at runtime",
            )
            raise PlatformModuleError(
                f"module {target!r} needs Python requirements "
                f"{', '.join(str(r) for r in requirements)} but no platform lock "
                f"was found next to {modules_dir} (expected "
                f"{modules_dir.parent / 'uv.lock'}): rebuild the image with the "
                "module included instead of installing it at runtime"
            )
        # Distribution-presence and dpkg checks touch the filesystem/system
        # tools: keep them off the event loop.
        missing = await asyncio.to_thread(missing_python_packages, requirements)
        if missing:
            await _append_log(
                conn,
                job_id,
                f"{target}: installing Python requirements {', '.join(str(r) for r in missing)}",
            )
            try:
                installed = await asyncio.to_thread(
                    install_python_requirements, target, requirements, lock=lock
                )
            except RuntimeError as exc:
                await _append_log(conn, job_id, f"refused: {exc}"[:500])
                raise PlatformModuleError(str(exc)) from exc
            if installed:
                await _append_log(
                    conn,
                    job_id,
                    f"{target}: installed {', '.join(installed)} into the module store "
                    "(takes effect at the next rolling reload)",
                )
        # Post-install check: declared Python imports must import now. A
        # failure here means a system library is missing (pip cannot fix
        # that), so refuse with the rebuild message instead of migrating.
        manifest = manifests.get(target)
        if manifest is not None:
            _, _, python_imports = _module_system_requirements(manifest)
            if python_imports:
                from erp_core.modules.runtime import module_lib_dir

                try:
                    lib_dir = str(module_lib_dir(target))
                except ValueError:
                    lib_dir = ""
                try:
                    # Subprocess + off-loop: a native binding that aborts on a
                    # missing system library cannot take the API down.
                    await asyncio.to_thread(
                        verify_python_imports,
                        target,
                        python_imports,
                        lib_dirs=(lib_dir,) if lib_dir else (),
                    )
                except ValueError as exc:
                    await _append_log(conn, job_id, f"refused: {exc}"[:500])
                    raise PlatformModuleError(str(exc)) from exc


def _refuse_missing_system_libraries(
    ordered: list[str],
    manifests: dict[str, ModuleManifest],
) -> None:
    """Preview-time refusal when system libraries are missing.

    Python imports are installable at job time, so only Debian packages
    and shared libraries refuse the preview.
    """
    from erp_core.modules.runtime import validate_runtime_install

    for target, debian, system_libraries in _modules_needing_system_install(ordered, manifests):
        try:
            validate_runtime_install(
                module=target, debian=debian, system_libraries=system_libraries
            )
        except ValueError as exc:
            raise errors.ValidationError(str(exc)) from exc


async def _run_ensure(
    conn: asyncpg.Connection, job_id: UUID, operation: str, module: str, modules_dir: Path
) -> None:
    """Run install/upgrade stepwise, reporting migration x of y as it goes."""
    manifests = _load_manifests(modules_dir if str(modules_dir) else None)
    if module not in manifests:
        raise PlatformModuleError(f"unknown module: {module!r}")
    ordered = ordered_closure([module], manifests)
    await check_before_migrating(conn, ordered, manifests, modules_dir)
    await _validate_runtime_system_dependencies(conn, job_id, ordered, manifests)
    await _install_runtime_python_requirements(conn, job_id, ordered, modules_dir, manifests)
    old_versions: dict[str, str | None] = {}
    try:
        old_rows = await conn.fetch(
            "select name, version from meta.installed_module where name = any($1)",
            ordered,
        )
        old_versions = {str(r["name"]): str(r["version"]) for r in old_rows}
    except asyncpg.UndefinedTableError:
        old_versions = {}
    from erp_core.modules.migrations import migration_files, read_applied

    totals = {name: len(migration_files(modules_dir / name / "migrations")) for name in ordered}
    await _append_log(conn, job_id, f"{operation} {module}: plan {', '.join(ordered)}")
    await _set_job(
        conn,
        job_id,
        state="running",
        progress={
            "step": "verify",
            "modules_total": len(ordered),
            "modules_done": 0,
            "migrations_total": sum(totals.values()),
            "migrations_done": 0,
            "detail": "verifying migration checksums",
        },
    )
    from erp_core.modules.migrations import verify_module_migrations

    await verify_module_migrations(conn, [(n, modules_dir / n / "migrations") for n in ordered])
    done_migrations = 0
    for index, target in enumerate(ordered):
        applied_before = await read_applied(conn, target)
        pending = [
            p
            for p in migration_files(modules_dir / target / "migrations")
            if p.name not in applied_before
        ]
        await _set_job(
            conn,
            job_id,
            state="running",
            progress={
                "step": "migrate",
                "modules_total": len(ordered),
                "modules_done": index,
                "migrations_total": sum(totals.values()),
                "migrations_done": done_migrations,
                "detail": f"migrating {target} ({len(pending)} pending)",
            },
        )
        outcomes, warnings = await ensure_modules(conn, [target], modules_dir)
        outcome = outcomes[target]
        done_migrations += outcome.migrations_applied
        # Runtime frontend bundle (issue #67, §17.5 Phase 2): when the
        # module ships `frontend/dist/bundle.json`, validate it and
        # publish it into the bundle store. A bad bundle fails the job.
        bundle_message = await _sync_frontend_bundle(conn, target, modules_dir)
        if bundle_message is not None:
            await _append_log(conn, job_id, bundle_message)
        await _append_log(
            conn,
            job_id,
            f"{target}: {outcome.migrations_applied} migration(s) applied,"
            f" version {outcome.sync.version}",
        )
        for warning in warnings:
            await _append_log(conn, job_id, f"warning: {warning[:500]}")
        await _set_job(
            conn,
            job_id,
            state="running",
            progress={
                "step": "sync",
                "modules_total": len(ordered),
                "modules_done": index + 1,
                "migrations_total": sum(totals.values()),
                "migrations_done": done_migrations,
                "detail": f"metadata synced for {target}",
            },
        )
    if operation == "upgrade":
        await _run_upgrade_hooks(conn, job_id, ordered, old_versions, manifests)
    await _append_log(conn, job_id, f"{operation} {module}: done")
    await _set_job(
        conn,
        job_id,
        state="succeeded",
        progress={
            "step": "done",
            "modules_total": len(ordered),
            "modules_done": len(ordered),
            "migrations_total": sum(totals.values()),
            "migrations_done": done_migrations,
            "detail": f"{operation} {module} succeeded",
        },
        finish=True,
    )


async def _run_upgrade_hooks(
    conn: asyncpg.Connection,
    job_id: UUID,
    ordered: list[str],
    old_versions: dict[str, str | None],
    manifests: dict[str, ModuleManifest],
) -> None:
    """Run ``on_upgrade`` for tenants of modules whose version moved.

    One transaction per tenant; a failing tenant is logged and reported
    while the others still run. Any failure fails the job naming the
    tenants, so the operator retries (hooks are idempotent by contract).
    """
    from erp_core.modules.lifecycle import fetch_enabled_tenant_ids, run_upgrade_for_tenants

    instances = _load_module_instances()
    failures: list[str] = []
    for name in ordered:
        old = old_versions.get(name)
        manifest = manifests.get(name)
        new = str(manifest.version) if manifest is not None else None
        if old is None or new is None or old == new:
            continue
        module = instances.get(name)
        if module is None:
            continue  # metadata-only or code not installed: no hook to run.
        tenant_ids = await fetch_enabled_tenant_ids(conn, name)
        if not tenant_ids:
            continue
        await _set_job(
            conn,
            job_id,
            state="running",
            progress={"step": "upgrade_hooks", "module": name, "detail": f"{old} -> {new}"},
        )
        outcomes = await run_upgrade_for_tenants(
            conn, module=module, from_version=str(old), tenant_ids=tenant_ids
        )
        for outcome in outcomes:
            slug = await conn.fetchval(
                "select slug from core.tenant where id = $1", outcome.tenant_id
            )
            label = str(slug) if slug is not None else str(outcome.tenant_id)
            if outcome.ok:
                await _append_log(
                    conn, job_id, f"{name}: tenant {label!r} upgraded ({old} -> {new})"
                )
            else:
                await _append_log(
                    conn, job_id, f"{name}: tenant {label!r} on_upgrade failed: {outcome.error}"
                )
                failures.append(f"{name}:{label}")
    if failures:
        raise PlatformModuleError(f"on_upgrade failed for {', '.join(failures)} (tenant data kept)")


async def _sync_frontend_bundle(
    conn: asyncpg.Connection, module: str, modules_dir: Path
) -> str | None:
    """Publish the module's runtime frontend bundle, if it ships one.

    ``<modules_dir>/<module>/frontend/dist/bundle.json`` (written by
    ``erp modules publish-frontend`` or the module's release pipeline)
    is validated with the shared :mod:`erp_core.frontend` engine, copied
    into the bundle store, and recorded in ``meta.frontend_bundle``.
    Returns a job-log line, or ``None`` when the module ships no bundle.
    A bad bundle raises :class:`PlatformModuleError` and fails the job.
    """
    from erp_core.frontend import (
        BundleError,
        bundle_store_dir,
        install_bundle_from_dir,
        remove_bundle_files,
        signing_previous_public_key,
        signing_public_key,
        signing_settings,
        upsert_bundle_row,
    )

    bundle_dir = modules_dir / module / "frontend" / "dist"
    if not (bundle_dir / "bundle.json").is_file():
        return None
    try:
        from importlib import metadata as importlib_metadata

        platform_version = importlib_metadata.version("erp-core")
    except Exception as exc:
        raise PlatformModuleError(
            f"cannot determine the platform version for bundle validation: {exc}"
        ) from exc
    required, _key_id, public_key = signing_settings()
    try:
        manifest = install_bundle_from_dir(
            bundle_dir,
            module=module,
            platform_version=platform_version,
            root=bundle_store_dir(),
            require_signature=required,
            public_key_pem=public_key or signing_public_key(),
            previous_public_key_pem=signing_previous_public_key(),
        )
    except BundleError as exc:
        # A half-copied bundle must never serve: drop what we wrote.
        remove_bundle_files(bundle_store_dir(), module)
        raise PlatformModuleError(f"frontend bundle for {module!r} is invalid: {exc}") from exc
    try:
        await upsert_bundle_row(conn, manifest)
    except Exception as exc:
        remove_bundle_files(bundle_store_dir(), module)
        raise PlatformModuleError(
            f"frontend bundle for {module!r} could not be recorded: {exc}"
        ) from exc
    from erp_api.frontend_modules import invalidate_bundle_index

    invalidate_bundle_index()
    return f"{module}: frontend bundle {manifest.version} published ({len(manifest.files)} file(s))"


async def _remove_frontend_bundle(conn: asyncpg.Connection, module: str) -> str:
    """Drop the runtime frontend bundle (uninstall removes the files)."""
    from erp_core.frontend import bundle_store_dir, delete_bundle_row, remove_bundle_files

    from erp_api.frontend_modules import invalidate_bundle_index

    remove_bundle_files(bundle_store_dir(), module)
    await delete_bundle_row(conn, module)
    invalidate_bundle_index()
    return f"{module}: frontend bundle removed"


async def _run_uninstall(conn: asyncpg.Connection, job_id: UUID, module: str) -> None:
    """Disable for every tenant and mark ``to_remove`` (data kept, no DDL)."""
    await _set_job(
        conn, job_id, state="running", progress={"step": "disable_tenants", "module": module}
    )
    # Platform work across every tenant that enabled the module: one
    # statement on the platform's owner connection (allow-listed raw write);
    # write hooks still fire once per tenant. ``conn`` is a plain
    # connection: each tenant's enablement is read once, before the
    # statement, and decides that tenant's before and after hooks (the
    # statement disables the module, whose own after hooks still fire).
    # There is no transaction memo to drop afterwards.
    await raw_write(
        conn,
        TENANT_MODULE,
        "update meta.tenant_module set state = 'disabled', updated_at = now()"
        " where module = $1 and state = 'enabled' returning *",
        module,
        op="update",
        pre_read={"module": module, "state": "enabled"},
        all_tenants=True,
    )
    count = await conn.fetchval(
        "select count(*) from meta.tenant_module where module = $1 and state = 'disabled'", module
    )
    await _append_log(conn, job_id, f"{module}: disabled for tenants ({int(count or 0)} rows kept)")
    await _set_job(
        conn, job_id, state="running", progress={"step": "mark_removed", "module": module}
    )
    await update(conn, INSTALLED_MODULE, module, {"state": "to_remove", "updated_at": NOW})
    await _append_log(
        conn, job_id, f"{module}: marked to_remove (data kept, hidden from navigation)"
    )
    # File removal is best-effort (missing files are fine); the catalog
    # row delete runs inside the job so a stale bundle can never linger.
    await _append_log(conn, job_id, await _remove_frontend_bundle(conn, module))
    await _set_job(
        conn,
        job_id,
        state="succeeded",
        progress={"step": "done", "module": module, "detail": f"uninstall {module} succeeded"},
        finish=True,
    )
    # Runtime-installed Python libraries are per-module, so uninstalling
    # drops the module's store directory (shared platform libs untouched).
    # Removed last, after the job is marked: a failure here must not fail
    # an otherwise complete uninstall, and the libs are inert on disk.
    from erp_core.modules.runtime import remove_module_store_dir

    try:
        removed = await asyncio.to_thread(remove_module_store_dir, module)
    except ValueError:
        removed = False
    if removed:
        await _append_log(conn, job_id, f"{module}: module store directory removed")


async def _mark_to_upgrade(conn: asyncpg.Connection, module: str) -> None:
    """Leave a failed module in ``to_upgrade`` so the failure stays visible.

    Best-effort: never masks the original job error. A re-run is
    idempotent (pending migrations resume, metadata re-syncs).
    """
    try:
        manifests = _load_manifests()
        version = str(manifests[module].version) if module in manifests else "0.0.0"
        await upsert(
            conn,
            INSTALLED_MODULE,
            {"name": module, "version": version, "state": "to_upgrade"},
            conflict=["name"],
            update={"state": "to_upgrade", "updated_at": NOW},
        )
    except Exception:
        logger.exception("platform job could not mark %s to_upgrade", module)
