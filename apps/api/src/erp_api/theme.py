"""Tenant theme (issue #109, ``ARCHITECTURE.md`` §8, §17.6, §17.7).

``GET /api/v1/meta/theme`` returns the tenant's theme override plus the
compiled CSS; ``PUT``/``DELETE`` manage it (Tenant Admin only). The
override is one ``meta.customization`` row (``target='theme'``,
``kind='theme'``), so tenant isolation comes from RLS exactly like every
other customization, writes are audited by the same trigger, and another
tenant never receives the theme. Validation runs the shared token grammar
+ contrast rules (``erp_core.metadata.theme``), so the API rejects what
the editor rejects and returns every issue at once.

``GET/PUT /api/v1/meta/theme/mode`` store the caller's light/dark/system
preference in ``core.user_view_settings`` (entity ``theme``, view
``mode``): caller-only rows like the view preferences, never part of the
metadata ETag.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.deps import CurrentContext, TransactionContext
from erp_core.metadata.theme import (
    load_base_theme,
    resolve_theme,
    theme_to_css,
    validate_theme_override,
)
from fastapi import Depends, Request, Response, status
from fastapi.routing import APIRouter
from pydantic import BaseModel, ConfigDict

from erp_api.ratelimit import require_rate_limit

router = APIRouter(
    prefix="/api/v1/meta/theme",
    tags=["theme"],
    dependencies=[Depends(require_rate_limit)],
)

_ADMIN_ROLE: Final = "Tenant Admin"
_TARGET: Final = "theme"
_KIND: Final = "theme"

_MODE_ENTITY: Final = "theme"
_MODE_VIEW: Final = "mode"
_MODES: Final = frozenset({"light", "dark", "system"})
_DEFAULT_MODE: Final = "system"


class ThemeResponse(BaseModel):
    """The tenant's theme: override plus compiled CSS."""

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    override: dict[str, Any] | None = None
    css: str
    etag: str


class ThemeModeResponse(BaseModel):
    """The caller's theme mode; unset reads back as ``system``."""

    model_config = ConfigDict(extra="forbid")

    mode: str = _DEFAULT_MODE


def _require_admin(ctx: CurrentContext) -> None:
    if _ADMIN_ROLE not in ctx.roles:
        raise errors.PermissionDenied("Theme writes need the Tenant Admin role")


def _coerce_payload(raw: Any) -> dict[str, Any] | None:
    """Coerce a stored ``meta.customization`` payload to a mapping.

    asyncpg returns JSONB as text without a codec registered, so both the
    parsed mapping and its serialized form arrive here. Corrupt JSON is a
    server bug, never a client error.
    """
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str) and raw:
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise errors.IntegrationError("Stored theme is not valid JSON") from exc
        return dict(parsed) if isinstance(parsed, dict) else None
    return None


def _etag_for(css: str) -> str:
    return f'"{hashlib.sha256(css.encode()).hexdigest()}"'


def _default_theme() -> ThemeResponse:
    base = load_base_theme()
    resolved = resolve_theme(base, None)
    css = theme_to_css(resolved)
    return ThemeResponse(
        id=resolved.id,
        name=resolved.name,
        override=None,
        css=css,
        etag=_etag_for(css),
    )


def _not_modified(request: Request, etag: str) -> bool:
    return request.headers.get("if-none-match") == etag


@router.get(
    "",
    response_model=ThemeResponse,
    summary="Read the tenant's theme (override plus compiled CSS)",
    responses={304: {"description": "Theme unchanged (ETag match)."}},
)
async def read_theme(
    request: Request, response: Response, ctx: CurrentContext, tx: TransactionContext
) -> ThemeResponse | Response:
    """Return the override and the CSS the app injects into one ``<style>``."""
    row = await tx.connection.fetchrow(
        "select payload from meta.customization"
        " where tenant_id = $1::uuid and target = $2 and kind = $3",
        ctx.tenant_id,
        _TARGET,
        _KIND,
    )
    if row is None:
        default = _default_theme()
        if _not_modified(request, default.etag):
            return Response(status_code=304, headers={"ETag": default.etag})
        response.headers["ETag"] = default.etag
        return default
    override = _coerce_payload(row["payload"])
    if override is None:
        raise errors.IntegrationError("Stored theme is not valid JSON")
    resolved = validate_theme_override(override)
    css = theme_to_css(resolved)
    etag = _etag_for(css)
    if _not_modified(request, etag):
        return Response(status_code=304, headers={"ETag": etag})
    response.headers["ETag"] = etag
    return ThemeResponse(
        id=resolved.id,
        name=resolved.name,
        override=override,
        css=css,
        etag=etag,
    )


@router.put(
    "",
    response_model=ThemeResponse,
    summary="Replace the tenant's theme (Tenant Admin only)",
    responses={
        400: {"description": "Invalid tokens or a failing contrast pair (all listed)."},
        403: {"description": "Missing the Tenant Admin role."},
    },
)
async def write_theme(
    body: dict[str, Any],
    response: Response,
    ctx: CurrentContext,
    tx: TransactionContext,
) -> ThemeResponse:
    """Validate the override and upsert the tenant's theme row."""
    _require_admin(ctx)
    # Every issue at once: grammar first, then the contrast pairs.
    resolved = validate_theme_override(body)
    css = theme_to_css(resolved)
    etag = _etag_for(css)
    created_by: UUID | None
    try:
        created_by = UUID(ctx.user_id)
    except ValueError:
        created_by = None
    await tx.connection.execute(
        "insert into meta.customization (tenant_id, target, kind, payload, created_by)"
        " values ($1::uuid, $2, $3, $4::jsonb, $5)"
        " on conflict (tenant_id) where target = 'theme' and kind = 'theme' do update"
        " set payload = excluded.payload, updated_at = now()",
        ctx.tenant_id,
        _TARGET,
        _KIND,
        json.dumps(body, sort_keys=True),
        created_by,
    )
    response.headers["ETag"] = etag
    return ThemeResponse(id=resolved.id, name=resolved.name, override=body, css=css, etag=etag)


@router.delete(
    "",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Reset the tenant's theme to the built-in default",
    responses={
        403: {"description": "Missing the Tenant Admin role."},
        404: {"description": "No tenant theme is set."},
    },
)
async def delete_theme(ctx: CurrentContext, tx: TransactionContext) -> None:
    """Remove the theme row; the tenant falls back to the built-in theme."""
    _require_admin(ctx)
    deleted = await tx.connection.execute(
        "delete from meta.customization where tenant_id = $1::uuid and target = $2 and kind = $3",
        ctx.tenant_id,
        _TARGET,
        _KIND,
    )
    # asyncpg DELETE returns e.g. "DELETE 1".
    if deleted.split()[-1] == "0":
        raise errors.NotFound("No tenant theme is set")
    return None


def _caller_user_id(ctx: CurrentContext) -> UUID:
    try:
        return UUID(ctx.user_id)
    except ValueError as exc:
        raise errors.ValidationError(
            f"Unrecognized caller identity for {ctx.tenant_id!r}",
            field_errors=[{"field": "user_id", "message": "caller identity is not a UUID"}],
        ) from exc


def _mode_settings_name(user_id: UUID) -> str:
    return f"{user_id}/{_MODE_ENTITY}/{_MODE_VIEW}"


@router.get(
    "/mode",
    response_model=ThemeModeResponse,
    summary="Read the caller's theme mode (light, dark, system)",
)
async def read_theme_mode(ctx: CurrentContext, tx: TransactionContext) -> ThemeModeResponse:
    """Return the caller's mode; unset reads back as ``system``."""
    user_id = _caller_user_id(ctx)
    row = await tx.connection.fetchrow(
        "select settings from core.user_view_settings"
        " where tenant_id = $1::uuid and user_id = $2 and entity_key = $3 and view_type = $4",
        ctx.tenant_id,
        user_id,
        _MODE_ENTITY,
        _MODE_VIEW,
    )
    if row is None:
        return ThemeModeResponse()
    raw = row["settings"]
    try:
        settings = json.loads(raw) if isinstance(raw, str) else dict(raw)
    except (json.JSONDecodeError, TypeError, ValueError) as exc:
        raise errors.IntegrationError("Stored theme mode is not valid JSON") from exc
    mode = settings.get("mode", _DEFAULT_MODE)
    if mode not in _MODES:
        return ThemeModeResponse()
    return ThemeModeResponse(mode=mode)


@router.put(
    "/mode",
    response_model=ThemeModeResponse,
    summary="Set the caller's theme mode",
    responses={400: {"description": "Mode must be light, dark, or system."}},
)
async def write_theme_mode(
    body: dict[str, Any], ctx: CurrentContext, tx: TransactionContext
) -> ThemeModeResponse:
    """Upsert the caller's mode row only; never touches the metadata ETag."""
    mode = body.get("mode", _DEFAULT_MODE)
    if mode not in _MODES:
        raise errors.ValidationError(
            f"Unknown theme mode {mode!r}",
            field_errors=[{"field": "mode", "message": "mode must be light, dark, or system"}],
        )
    user_id = _caller_user_id(ctx)
    raw = json.dumps({"mode": mode}, sort_keys=True, separators=(",", ":"))
    await tx.connection.execute(
        "insert into core.user_view_settings"
        " (tenant_id, name, user_id, entity_key, view_type, settings, created_by)"
        " values ($1::uuid, $2, $3, $4, $5, $6::jsonb, $7)"
        " on conflict (tenant_id, user_id, entity_key, view_type) do update"
        " set settings = excluded.settings, modified_at = now(), modified_by = excluded.created_by",
        ctx.tenant_id,
        _mode_settings_name(user_id),
        user_id,
        _MODE_ENTITY,
        _MODE_VIEW,
        raw,
        user_id,
    )
    # No metadata invalidation: the mode is a per-user setting (§8 layer 4),
    # not a compilation input, and never joins the metadata ETag.
    return ThemeModeResponse(mode=mode)
