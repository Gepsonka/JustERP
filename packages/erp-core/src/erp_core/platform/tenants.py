"""Shared tenant provisioning helpers (issue #104 slice 2).

Pure planning plus owner-connection reads/writes the platform API and the
CLI both use, so the API's ``POST /platform/tenants`` cannot diverge from
``erp tenant create``. Auth user creation (Supabase Auth Admin API) and
password generation stay with the callers — this module never sees
secrets.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Final
from uuid import UUID

import asyncpg

from erp_core.modules.activation import plan_enable
from erp_core.modules.errors import ModuleActivationError
from erp_core.modules.manifest import ModuleManifest
from erp_core.platform import is_valid_module_name

__all__ = [
    "SLUG_RE",
    "PlatformTenantError",
    "enable_plan_for",
    "is_valid_slug",
]

#: Tenant slugs are DNS-like: lowercase, digits, dashes, 2-63 chars.
SLUG_RE: Final = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


class PlatformTenantError(ValueError):
    """Tenant input failed validation (slug, email, modules)."""


def is_valid_slug(slug: object) -> bool:
    """Whether ``slug`` is a well-formed tenant slug."""
    return isinstance(slug, str) and bool(SLUG_RE.match(slug)) and 2 <= len(slug) <= 63


def enable_plan_for(
    requested: list[str],
    manifests: Mapping[str, ModuleManifest],
    installed: set[str],
    *,
    already_enabled: set[str] | None = None,
) -> list[str]:
    """Dependency-ordered enable list for a new or existing tenant.

    Resolves missing dependencies first, then auto-install bridges. Raises
    :class:`PlatformTenantError` for malformed/unknown names, missing
    dependencies, or modules that are not installed in the database —
    before anything is written. The kernel is never listed: naming
    ``core`` is an error.
    """
    from erp_core.kernel import KERNEL_NAME

    for name in requested:
        if not is_valid_module_name(name):
            raise PlatformTenantError(f"invalid module name: {name!r}")
        if name == KERNEL_NAME:
            raise PlatformTenantError(
                "module 'core': core is the kernel and is always present"
                " (§9.11, issue #218); remove it from the module list."
            )
        if name not in manifests:
            raise PlatformTenantError(f"unknown module: {name!r}")
    try:
        plan = plan_enable(set(requested), already_enabled or set(), manifests)
    except ModuleActivationError as exc:
        raise PlatformTenantError(str(exc)) from exc
    # ``plan_enable`` returns dependency order already; keep that order
    # for the to-enable subset (apply is idempotent).
    missing = [name for name in plan.to_enable if name not in installed]
    if missing:
        raise PlatformTenantError(
            f"module(s) not installed (install them first): {', '.join(missing)}"
        )
    return list(plan.to_enable)


async def fetch_installed_names(conn: asyncpg.Connection) -> set[str]:
    """Names in ``meta.installed_module`` with state ``installed``."""
    try:
        rows = await conn.fetch("select name from meta.installed_module where state = 'installed'")
    except asyncpg.UndefinedTableError:
        return set()
    return {str(r["name"]) for r in rows}


async def fetch_tenant_id(conn: asyncpg.Connection, slug: str) -> UUID | None:
    """Tenant id for ``slug``, if it exists (parameterized, no formatting)."""
    row = await conn.fetchrow("select id from core.tenant where slug = $1", slug)
    return UUID(str(row["id"])) if row else None
