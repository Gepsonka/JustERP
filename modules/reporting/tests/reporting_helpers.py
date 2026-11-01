"""Shared helpers for the reporting module suites (issue #53).

``seed`` and the pool teardown live in ``conftest.py`` (pytest only
collects fixtures there); this module holds the app builders and row
helpers the suites share. Record-rule tests add their own
``meta.record_rule`` rows with module ``t99`` (see ``add_record_rule``).
"""

from __future__ import annotations

import json
import os
import uuid
from typing import Any
from uuid import UUID

import asyncpg
from erp_api.main import create_app
from erp_api.registries import EngineRegistries
from erp_core.controllers import ControllerRegistry
from erp_core.deps import RequestContext, get_request_context
from erp_core.hooks import HookRegistry
from erp_core.metadata.compiler import invalidate_all_cached
from fastapi import FastAPI

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)

WIDGET = "t99.Widget"

REPORTING_PREFIXES = ("/api/v1/reporting", "/api/v1/m/reporting")

WIDGET_SQL = (
    "SELECT id, widget_name, status FROM t99.widget"
    " WHERE tenant_id = :tenant_id AND (:status IS NULL OR status = :status)"
)

ENTITY_YAML = "entity: Widget\ntable: t99.widget\n"


def valid_query_doc(**overrides: Any) -> dict[str, Any]:
    """A valid ``t99.widgets_by_status`` report document (test-only)."""
    doc: dict[str, Any] = {
        "name": "widgets_by_status",
        "title": "Widgets by status",
        "entity": "t99.Widget",
        "scope": "rows",
        "record_id_column": "id",
        "reads": ["t99.Widget"],
        "parameters": [{"name": "status", "type": "text", "required": False, "default": None}],
        "columns": ["id", "widget_name", "status"],
        "sql": WIDGET_SQL,
    }
    doc.update(overrides)
    return doc


def write_query_repo(root: Any, sql: str, **overrides: Any) -> None:
    """Point report discovery at a scratch module tree (test-only)."""
    reports_dir = root / "modules" / "t99" / "metadata" / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    entities_dir = root / "modules" / "t99" / "metadata" / "entities"
    entities_dir.mkdir(parents=True, exist_ok=True)
    import yaml

    (entities_dir / "widget.yaml").write_text(ENTITY_YAML)
    (reports_dir / "widgets_by_status.yaml").write_text(
        yaml.safe_dump(valid_query_doc(sql=sql, **overrides))
    )


async def _make_member(admin: asyncpg.Connection, tag: str, roles: list[str]) -> dict[str, Any]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    email = f"rp53-{tag}-{user_id.hex}@test.example"
    slug = f"r53-{tag}-{tenant_id.hex[:12]}"
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        user_id,
        email,
    )
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Reporting53 {tag}",
        slug,
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
    for role in roles:
        role_id = await admin.fetchval(
            "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, $3) RETURNING id",
            uuid.uuid4(),
            tenant_id,
            role,
        )
        await admin.execute(
            "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
            tenant_id,
            user_id,
            role_id,
        )
    return {"tenant_id": tenant_id, "user_id": user_id, "roles": roles}


async def _add_user(
    admin: asyncpg.Connection, tenant_id: UUID, tag: str, role: str
) -> dict[str, UUID]:
    user_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        user_id,
        f"rp53-{tag}-{user_id.hex}@test.example",
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)',
        user_id,
        tenant_id,
    )
    role_id = await admin.fetchval(
        "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, $3) RETURNING id",
        uuid.uuid4(),
        tenant_id,
        role,
    )
    await admin.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        tenant_id,
        user_id,
        role_id,
    )
    return {"tenant_id": tenant_id, "user_id": user_id}


def ctx_for(member: dict[str, Any], roles: tuple[str, ...]) -> RequestContext:
    """Request context for a member (roles refreshed per request in prod)."""
    return RequestContext(
        user_id=str(member["user_id"]),
        tenant_id=str(member["tenant_id"]),
        roles=roles,
        platform_admin=False,
        principal_type="user",
        scopes=(),
    )


def app_for(
    member: dict[str, Any],
    roles: tuple[str, ...] = ("Tenant Admin",),
    registries: EngineRegistries | None = None,
) -> FastAPI:
    """API app with the request identity overridden (no JWT in tests)."""
    app = create_app()

    def _override() -> RequestContext:
        return ctx_for(member, roles)

    app.dependency_overrides[get_request_context] = _override
    if registries is not None:
        app.state.engine_registries = registries
    return app


def widget_registries(hook: Any = None, event: str = "validate") -> EngineRegistries:
    """Registries with an optional hook (mirrors the transfer suite)."""
    hooks = HookRegistry()
    if hook is not None:
        hooks.register(WIDGET, event, hook)
    return EngineRegistries(controllers=ControllerRegistry(), hooks=hooks)


async def make_widget(admin: asyncpg.Connection, tenant_id: UUID, name: str, **fields: Any) -> UUID:
    """Insert one widget row directly (tests own their rows)."""
    row = await admin.fetchrow(
        "INSERT INTO t99.widget (tenant_id, name, widget_name, email, phone, status, notes,"
        " owner_id, created_by)"
        " VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9) RETURNING id",
        tenant_id,
        f"WDG-{uuid.uuid4().hex[:8].upper()}",
        name,
        fields.get("email"),
        fields.get("phone"),
        fields.get("status", "Lead"),
        fields.get("notes"),
        fields.get("owner_id"),
        fields.get("created_by"),
    )
    assert row is not None
    return UUID(str(row["id"]))


async def add_record_rule(
    admin: asyncpg.Connection, *, roles: list[str], filter: dict[str, Any]
) -> None:
    """Add a tenant record rule on the widget (module ``t99``, active)."""
    await admin.execute(
        "INSERT INTO meta.record_rule"
        " (entity_key, module, roles, apply_to, filter, is_active)"
        " VALUES ('t99.Widget', 't99', $1, $2, $3::jsonb, TRUE)",
        roles,
        ["read"],
        json.dumps(filter),
    )
    invalidate_all_cached()
