"""FastAPI app factory (single write path)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

from erp_core import db, errors
from erp_core.deps import CurrentContext
from erp_core.metadata.compiler import start_meta_invalidation_listener
from erp_core.modules.registration import RouterRegistration
from erp_core.storage import ensure_bucket, get_s3_client, s3_settings_from_env
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from erp_api.customization import router as customization_router
from erp_api.inspector import router as inspector_router
from erp_api.meta import router as meta_router
from erp_api.module_routers import get_module_router_registrations, mount_module_routers
from erp_api.modules import router as modules_router
from erp_api.navigation import router as navigation_router
from erp_api.openapi_tenant import router as openapi_router
from erp_api.preferences import router as preferences_router
from erp_api.ratelimit import (
    EXEMPT_PATHS,
    RateLimiter,
    rate_limited_response,
    require_rate_limit,
    retry_wait,
)
from erp_api.resource import router as resource_router
from erp_api.session import router as session_router
from erp_api.settings import ApiSettings
from erp_api.settings_api import router as settings_router
from erp_api.shares import router as shares_router
from erp_api.theme import router as theme_router
from erp_api.transfer import router as transfer_router
from erp_api.webhooks import router as webhooks_router


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Warm up the ``erp_engine`` pool; listen for metadata invalidation."""
    del app  # the pool is process-wide (see ``erp_core.db``).
    await db.get_pool()
    await _ensure_storage_bucket()
    listener = await start_meta_invalidation_listener()
    try:
        yield
    finally:
        if listener is not None:
            listener.cancel()
            with suppress(asyncio.CancelledError):
                await listener
        await db.close_pool()


async def _ensure_storage_bucket() -> None:
    """Create the attachments bucket when S3 is configured (``ARCHITECTURE.md`` §20).

    Best-effort at boot so `docker compose up` leaves a usable bucket
    behind: storage hiccups warn and never block the API itself.
    """
    try:
        settings = s3_settings_from_env()
        if not settings.endpoint_url or not settings.bucket:
            return
        await asyncio.to_thread(ensure_bucket, get_s3_client(settings), settings.bucket)
    except Exception:
        logging.getLogger(__name__).warning("storage bucket check skipped", exc_info=True)


def create_app(
    settings: ApiSettings | None = None,
    *,
    module_routers: tuple[RouterRegistration, ...] | list[RouterRegistration] | None = None,
) -> FastAPI:
    resolved = settings or ApiSettings()
    app = FastAPI(title="JustERP API", lifespan=lifespan)
    app.state.rate_limiter = RateLimiter()
    app.state.rate_limit_settings = resolved
    app.state.strict_global_decorators = resolved.strict_global_decorators

    # Best-effort flood guard, installed only when explicitly enabled with
    # a positive limit: behind a reverse proxy/ingress every client shares
    # the proxy's address (ARCHITECTURE.md §21), so a shared bucket there
    # would 429 the whole installation under normal load. This is the only
    # limiter that runs before authentication, so it keys on
    # ``request.client.host`` alone — never on tokens (verified or not)
    # and never on ``X-Forwarded-For`` (no trusted-proxy configuration
    # exists). Forged or missing tokens still fail with ``401`` downstream
    # without touching any tenant or user bucket.
    if resolved.rate_limit_enabled and resolved.rate_limit_ip_max_requests > 0:

        @app.middleware("http")
        async def ip_flood_guard(request: Request, call_next):  # type: ignore[no-untyped-def]
            limiter: RateLimiter = request.app.state.rate_limiter
            if request.url.path not in EXEMPT_PATHS:
                host = request.client.host if request.client is not None else None
                if host is not None:
                    retry_after = limiter.check(
                        f"ip:{host}",
                        limit=resolved.rate_limit_ip_max_requests,
                        window=resolved.rate_limit_ip_window_seconds,
                    )
                    if retry_after is not None:
                        wait = retry_wait(retry_after)
                        return JSONResponse(
                            status_code=429,
                            content=rate_limited_response(retry_after),
                            headers={"Retry-After": str(wait)},
                        )
            return await call_next(request)

    origins = resolved.cors_origins()
    if origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    # Navigation first: ``/meta/{entity}`` below would otherwise swallow ``/meta/navigation``.
    # Custom fields and preferences next: ``/{entity}/custom-fields`` and
    # ``/{entity}/views/{view_type}/preferences`` sit under the generic
    # ``/meta/{entity}`` route, so they register before ``meta_router``.
    app.include_router(navigation_router)
    app.include_router(customization_router)
    app.include_router(inspector_router)
    app.include_router(preferences_router)
    app.include_router(theme_router)
    app.include_router(meta_router)
    app.include_router(modules_router)
    app.include_router(openapi_router)
    app.include_router(resource_router)
    app.include_router(transfer_router)
    app.include_router(session_router)
    app.include_router(shares_router)
    app.include_router(settings_router)
    # Outbound webhooks (issue #55): Tenant Admin endpoints for the
    # subscription admin UI (event types, secret, test, deliveries).
    app.include_router(webhooks_router)
    if module_routers is None:
        module_routers = get_module_router_registrations()
    mount_module_routers(app, module_routers)

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/v1/me", dependencies=[Depends(require_rate_limit)])
    async def me(ctx: CurrentContext) -> dict[str, object]:
        return {
            "user_id": ctx.user_id,
            "tenant_id": ctx.tenant_id,
            "roles": list(ctx.roles),
            "platform_admin": ctx.platform_admin,
            "principal_type": ctx.principal_type,
            "scopes": list(ctx.scopes),
        }

    @app.exception_handler(errors.NotFound)
    async def not_found_handler(_req: Request, exc: errors.NotFound) -> JSONResponse:
        return JSONResponse(status_code=404, content={"type": "not_found", "title": str(exc)})

    @app.exception_handler(errors.PermissionDenied)
    async def forbidden_handler(_req: Request, exc: errors.PermissionDenied) -> JSONResponse:
        return JSONResponse(status_code=403, content={"type": "forbidden", "title": str(exc)})

    @app.exception_handler(errors.ValidationError)
    async def validation_handler(_req: Request, exc: errors.ValidationError) -> JSONResponse:
        content: dict[str, object] = {"type": "validation_error", "title": str(exc)}
        if exc.field_errors:
            content["errors"] = exc.field_errors
        return JSONResponse(status_code=400, content=content)

    @app.exception_handler(429)
    async def rate_limit_handler(_req: Request, exc: HTTPException) -> JSONResponse:
        retry_after = exc.headers.get("Retry-After", "1") if exc.headers else "1"
        try:
            wait = max(1, int(retry_after))
        except ValueError:
            wait = 1
        return JSONResponse(
            status_code=429,
            content={
                "type": "rate_limited",
                "title": "Rate limit exceeded, retry shortly",
                "retry_after": wait,
            },
            headers={"Retry-After": str(wait)},
        )

    @app.exception_handler(errors.ConflictError)
    async def conflict_handler(_req: Request, exc: errors.ConflictError) -> JSONResponse:
        content: dict[str, object] = {"type": "conflict", "title": str(exc)}
        if exc.field_errors:
            content["errors"] = exc.field_errors
        if exc.details:
            content["details"] = exc.details
        return JSONResponse(status_code=409, content=content)

    return app


app = create_app()
