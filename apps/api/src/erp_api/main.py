"""FastAPI app factory (single write path)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

from erp_core import db, errors
from erp_core.deps import CurrentContext
from erp_core.metadata.compiler import start_meta_invalidation_listener
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from erp_api.meta import router as meta_router
from erp_api.navigation import router as navigation_router
from erp_api.openapi_tenant import router as openapi_router
from erp_api.ratelimit import EXEMPT_PATHS, RateLimiter, extract_principal
from erp_api.resource import router as resource_router
from erp_api.session import router as session_router
from erp_api.settings import ApiSettings


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Warm up the ``erp_engine`` pool; listen for metadata invalidation."""
    del app  # the pool is process-wide (see ``erp_core.db``).
    await db.get_pool()
    listener = await start_meta_invalidation_listener()
    try:
        yield
    finally:
        if listener is not None:
            listener.cancel()
            with suppress(asyncio.CancelledError):
                await listener
        await db.close_pool()


def create_app(settings: ApiSettings | None = None) -> FastAPI:
    resolved = settings or ApiSettings()
    app = FastAPI(title="JustERP API", lifespan=lifespan)
    limiter = RateLimiter()

    @app.middleware("http")
    async def rate_limit(request: Request, call_next):  # type: ignore[no-untyped-def]
        """Sliding-window limits per principal and per tenant (§12, §23)."""
        if resolved.rate_limit_enabled and request.url.path not in EXEMPT_PATHS:
            scheme, _, token = request.headers.get("authorization", "").partition(" ")
            if scheme.lower() == "bearer" and token.strip():
                principal = extract_principal(token.strip())
                if principal is not None:
                    tenant_id, subject = principal
                    retry_after = limiter.check(
                        f"principal:{tenant_id}:{subject}",
                        limit=resolved.rate_limit_max_requests,
                        window=resolved.rate_limit_window_seconds,
                    ) or limiter.check(
                        f"tenant:{tenant_id}",
                        limit=resolved.rate_limit_tenant_max_requests,
                        window=resolved.rate_limit_tenant_window_seconds,
                    )
                    if retry_after is not None:
                        wait = max(1, int(retry_after) + 1)
                        return JSONResponse(
                            status_code=429,
                            content={
                                "type": "rate_limited",
                                "title": "Rate limit exceeded, retry shortly",
                                "retry_after": wait,
                            },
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
    app.include_router(navigation_router)
    app.include_router(meta_router)
    app.include_router(openapi_router)
    app.include_router(resource_router)
    app.include_router(session_router)

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/v1/me")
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
