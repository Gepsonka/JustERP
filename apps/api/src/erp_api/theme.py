"""Tenant theme (issue #109, ``ARCHITECTURE.md`` §8, §17.6, §17.7).

``GET /api/v1/meta/theme`` returns the tenant's theme override plus the
compiled CSS; ``PUT``/``DELETE`` manage it (Tenant Admin only). The
override is one ``meta.customization`` row (``target='theme'``,
``kind='theme'``), so tenant isolation comes from the engine's tenant scoping exactly like every
other customization, writes are audited by the same trigger, and another
tenant never receives the theme. Validation runs the shared token grammar
+ contrast rules (``erp_core.metadata.theme``), so the API rejects what
the editor rejects and returns every issue at once.

``GET/PUT /api/v1/meta/theme/mode`` store the caller's light/dark/system
preference in ``core.user_view_settings`` (entity ``theme``, view
``mode``): caller-only rows like the view preferences, never part of the
metadata ETag.

``GET/PUT/DELETE /api/v1/meta/theme/companies/{company_id}`` layer a
company's brand over the tenant theme (``target='theme/company/<uuid>'``):
the response compiles the merged override, so contrast runs on what the
company's users actually see, and a company without a layer inherits the
tenant theme.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.data import NOW, Excluded, Table, delete_where, raw_write, upsert
from erp_core.deps import CurrentContext, TransactionContext
from erp_core.metadata.customizations import CUSTOMIZATION
from erp_core.metadata.theme import (
    company_id_for_target,
    company_theme_target,
    load_base_theme,
    merge_theme_overrides,
    resolve_theme,
    theme_layer_has_tokens,
    theme_to_css,
    validate_theme_override,
)
from fastapi import Depends, Request, Response, status
from fastapi.routing import APIRouter
from pydantic import BaseModel, ConfigDict

from erp_api.companies import created_by, parse_company_id, require_admin, require_live_company
from erp_api.ratelimit import require_rate_limit

router = APIRouter(
    prefix="/api/v1/meta/theme",
    tags=["theme"],
    dependencies=[Depends(require_rate_limit)],
)

_TARGET: Final = "theme"
_KIND: Final = "theme"

_MODE_ENTITY: Final = "theme"
_MODE_VIEW: Final = "mode"
_MODES: Final = frozenset({"light", "dark", "system"})
_DEFAULT_MODE: Final = "system"

USER_VIEW_SETTINGS: Final = Table(
    "core.user_view_settings",
    columns=(
        "name",
        "user_id",
        "entity_key",
        "view_type",
        "settings",
        "created_by",
        "modified_by",
        "modified_at",
    ),
)


class ThemeResponse(BaseModel):
    """The tenant's theme: override plus compiled CSS.

    Company endpoints set ``company_id`` to the resolved company and
    ``company_layer`` to its stored layer (``None`` when the company
    inherits the tenant theme unchanged); tenant endpoints leave both
    ``None``.
    """

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    override: dict[str, Any] | None = None
    css: str
    etag: str
    company_id: str | None = None
    company_layer: dict[str, Any] | None = None


class ThemeModeResponse(BaseModel):
    """The caller's theme mode; unset reads back as ``system``."""

    model_config = ConfigDict(extra="forbid")

    mode: str = _DEFAULT_MODE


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
    override = await _load_layer(_TARGET, ctx, tx)
    if override is None:
        default = _default_theme()
        if _not_modified(request, default.etag):
            return Response(status_code=304, headers={"ETag": default.etag})
        response.headers["ETag"] = default.etag
        return default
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


async def _revalidate_company_layers(
    tenant_layer: dict[str, Any], ctx: CurrentContext, tx: TransactionContext
) -> None:
    """Re-check every company layer against a new tenant theme (issue #109).

    A company layer that passes on its own can fail once the tenant
    ground beneath it changes (e.g. an explicit ``primary-foreground``
    plus a later light tenant primary). Saving the tenant theme would
    otherwise 400 every later company read while the tenant looks fine,
    so the tenant write is rejected instead, naming the company and the
    failing pair.
    """
    rows = await tx.connection.fetch(
        "select target, payload from meta.customization"
        " where tenant_id = $1::uuid and kind = $2 and target like 'theme/company/%'",
        ctx.tenant_id,
        _KIND,
    )
    problems: list[dict[str, str]] = []
    for row in rows:
        target = str(row["target"])
        layer = row["payload"]
        if isinstance(layer, str):
            try:
                layer = json.loads(layer)
            except json.JSONDecodeError as exc:
                raise errors.IntegrationError("Stored theme is not valid JSON") from exc
        if not isinstance(layer, dict) or not theme_layer_has_tokens(layer):
            continue
        merged = merge_theme_overrides(tenant_layer, dict(layer))
        try:
            validate_theme_override(merged)
        except errors.ValidationError as exc:
            company = company_id_for_target(target) or target
            problems.extend(
                {"field": f"companies/{company}.{error['field']}", "message": error["message"]}
                for error in exc.field_errors
            )
    if problems:
        raise errors.ValidationError(
            "Tenant theme breaks company layers",
            field_errors=problems,
        )


@router.put(
    "",
    response_model=ThemeResponse,
    summary="Replace the tenant's theme (Tenant Admin only)",
    responses={
        400: {"description": "Invalid tokens, a failing pair, or a broken company layer (listed)."},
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
    require_admin(ctx, action="Theme writes")
    # Every issue at once: grammar first, then the contrast pairs, then
    # every company layer composed over the new tenant theme.
    resolved = validate_theme_override(body)
    await _revalidate_company_layers(body, ctx, tx)
    css = theme_to_css(resolved)
    etag = _etag_for(css)
    author = created_by(ctx)
    # The conflict target is a partial unique index, which the write
    # layer's upsert cannot name: a raw upsert, still firing the hooks.
    await raw_write(
        tx.connection,
        CUSTOMIZATION,
        "insert into meta.customization (tenant_id, target, kind, payload, created_by)"
        " values ($1::uuid, $2, $3, $4::jsonb, $5)"
        " on conflict (tenant_id) where target = 'theme' and kind = 'theme' do update"
        " set payload = excluded.payload, updated_at = now()"
        " returning *",
        ctx.tenant_id,
        _TARGET,
        _KIND,
        json.dumps(body, sort_keys=True),
        author,
        op="upsert",
        pre_read={"target": _TARGET, "kind": _KIND},
    )
    response.headers["ETag"] = etag
    return ThemeResponse(id=resolved.id, name=resolved.name, override=body, css=css, etag=etag)


@router.delete(
    "",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Reset the tenant's theme to the built-in default",
    responses={
        204: {"description": "The built-in theme applies (idempotent)."},
        403: {"description": "Missing the Tenant Admin role."},
    },
)
async def delete_theme(ctx: CurrentContext, tx: TransactionContext) -> None:
    """Remove the theme row; the tenant falls back to the built-in theme.

    Idempotent: deleting a tenant with no stored override is a 204, not a
    404 — "make sure no override applies" is the intent, and it already
    holds.
    """
    require_admin(ctx, action="Theme writes")
    await delete_where(tx.connection, CUSTOMIZATION, {"target": _TARGET, "kind": _KIND})


# ---------------------------------------------------------------------------
# Company themes (issue #109, §8, §17.7).
#
# A company in a multi-company tenant layers its own brand over the tenant
# theme: the API merges the company layer over the tenant layer and
# validates + compiles the merged result, so contrast runs on what the
# company's users actually see. A layer with no token changes is not
# stored (PUT clears the row); soft-deleted companies keep their row so
# undeleting restores their theme, and reads 404 while deleted.
# ---------------------------------------------------------------------------


async def _load_layer(
    target: str, ctx: CurrentContext, tx: TransactionContext
) -> dict[str, Any] | None:
    row = await tx.connection.fetchrow(
        "select payload from meta.customization"
        " where tenant_id = $1::uuid and target = $2 and kind = $3",
        ctx.tenant_id,
        target,
        _KIND,
    )
    if row is None:
        return None
    layer = _coerce_payload(row["payload"])
    if layer is None:
        raise errors.IntegrationError("Stored theme is not valid JSON")
    return layer


def _effective_theme(
    tenant_layer: dict[str, Any] | None,
    company_layer: dict[str, Any] | None,
    company_id: UUID,
) -> ThemeResponse:
    """Merge both layers and validate the result users actually see."""
    merged = merge_theme_overrides(tenant_layer, company_layer)
    resolved = validate_theme_override(merged) if merged is not None else None
    if resolved is None:
        default = _default_theme()
        return ThemeResponse(
            id=default.id,
            name=default.name,
            override=None,
            css=default.css,
            etag=default.etag,
            company_id=str(company_id),
            company_layer=None,
        )
    css = theme_to_css(resolved)
    return ThemeResponse(
        id=resolved.id,
        name=resolved.name,
        override=merged,
        css=css,
        etag=_etag_for(css),
        company_id=str(company_id),
        company_layer=company_layer,
    )


@router.get(
    "/companies/{company_id}",
    response_model=ThemeResponse,
    summary="Read a company's effective theme (company layer over tenant)",
    responses={
        304: {"description": "Theme unchanged (ETag match)."},
        404: {"description": "Unknown company."},
    },
)
async def read_company_theme(
    company_id: str,
    request: Request,
    response: Response,
    ctx: CurrentContext,
    tx: TransactionContext,
) -> ThemeResponse | Response:
    """Return the merged override plus the CSS the app injects."""
    parsed = parse_company_id(company_id)
    await require_live_company(parsed, ctx, tx)
    tenant_layer = await _load_layer(_TARGET, ctx, tx)
    company_layer = await _load_layer(company_theme_target(str(parsed)), ctx, tx)
    effective = _effective_theme(tenant_layer, company_layer, parsed)
    if _not_modified(request, effective.etag):
        return Response(status_code=304, headers={"ETag": effective.etag})
    response.headers["ETag"] = effective.etag
    return effective


@router.put(
    "/companies/{company_id}",
    response_model=ThemeResponse,
    summary="Replace a company's theme layer (Tenant Admin only)",
    responses={
        400: {"description": "Invalid tokens or a failing contrast pair (all listed)."},
        403: {"description": "Missing the Tenant Admin role."},
        404: {"description": "Unknown company."},
    },
)
async def write_company_theme(
    company_id: str,
    body: dict[str, Any],
    response: Response,
    ctx: CurrentContext,
    tx: TransactionContext,
) -> ThemeResponse:
    """Validate the merged theme, then upsert the company's layer row."""
    require_admin(ctx, action="Theme writes")
    parsed = parse_company_id(company_id)
    await require_live_company(parsed, ctx, tx)
    tenant_layer = await _load_layer(_TARGET, ctx, tx)
    target = company_theme_target(str(parsed))
    if not theme_layer_has_tokens(body):
        # A layer with no token changes inherits the tenant theme: keep
        # no row so a cleared company falls back without a stale override.
        await delete_where(tx.connection, CUSTOMIZATION, {"target": target, "kind": _KIND})
        effective = _effective_theme(tenant_layer, None, parsed)
        response.headers["ETag"] = effective.etag
        return effective
    # Every issue at once, on the merged theme users actually see.
    merged = merge_theme_overrides(tenant_layer, body)
    if merged is None:  # pragma: no cover - body is always a mapping here
        merged = dict(body)
    validate_theme_override(merged)
    # Partial unique index again (see write_theme): a raw upsert.
    await raw_write(
        tx.connection,
        CUSTOMIZATION,
        "insert into meta.customization (tenant_id, target, kind, payload, created_by)"
        " values ($1::uuid, $2, $3, $4::jsonb, $5)"
        " on conflict (tenant_id, target)"
        " where kind = 'theme' and target like 'theme/company/%' do update"
        " set payload = excluded.payload, updated_at = now()"
        " returning *",
        ctx.tenant_id,
        target,
        _KIND,
        json.dumps(body, sort_keys=True),
        created_by(ctx),
        op="upsert",
        pre_read={"target": target, "kind": _KIND},
    )
    effective = _effective_theme(tenant_layer, body, parsed)
    response.headers["ETag"] = effective.etag
    return effective


@router.delete(
    "/companies/{company_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Reset a company to the tenant theme (Tenant Admin only)",
    responses={
        403: {"description": "Missing the Tenant Admin role."},
        404: {"description": "Unknown company or no company theme is set."},
    },
)
async def delete_company_theme(
    company_id: str, ctx: CurrentContext, tx: TransactionContext
) -> None:
    """Remove the company layer; the company inherits the tenant theme."""
    require_admin(ctx, action="Theme writes")
    parsed = parse_company_id(company_id)
    await require_live_company(parsed, ctx, tx)
    deleted = await delete_where(
        tx.connection,
        CUSTOMIZATION,
        {"target": company_theme_target(str(parsed)), "kind": _KIND},
    )
    if not deleted:
        raise errors.NotFound(f"No theme is set for company {parsed}")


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
    await upsert(
        tx.connection,
        USER_VIEW_SETTINGS,
        {
            "name": _mode_settings_name(user_id),
            "user_id": user_id,
            "entity_key": _MODE_ENTITY,
            "view_type": _MODE_VIEW,
            "settings": raw,
            "created_by": user_id,
        },
        conflict=["user_id", "entity_key", "view_type"],
        update={"settings": Excluded(), "modified_at": NOW, "modified_by": user_id},
    )
    # No metadata invalidation: the mode is a per-user setting (§8 layer 4),
    # not a compilation input, and never joins the metadata ETag.
    return ThemeModeResponse(mode=mode)
