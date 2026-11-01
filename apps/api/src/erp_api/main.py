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
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from erp_api.access import router as access_router
from erp_api.config import router as config_router
from erp_api.customization import router as customization_router
from erp_api.docs import router as docs_router
from erp_api.features import router as features_router
from erp_api.frontend_modules import meta_router as frontend_modules_meta_router
from erp_api.frontend_modules import router as frontend_modules_router
from erp_api.inspector import router as inspector_router
from erp_api.meta import router as meta_router
from erp_api.module_routers import get_module_router_registrations, mount_module_routers
from erp_api.modules import router as modules_router
from erp_api.navigation import router as navigation_router
from erp_api.openapi_tenant import router as openapi_router
from erp_api.platform import router as platform_router
from erp_api.preferences import router as preferences_router
from erp_api.problem import PROBLEM_MIME, problem_response
from erp_api.ratelimit import (
    EXEMPT_PATHS,
    RateLimiter,
    rate_limit_headers,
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
from erp_api.users import invitation_router as users_invitation_router
from erp_api.users import router as users_router

logger = logging.getLogger(__name__)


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
    # ReDoc (self-hosted, see erp_api.docs) replaces both of FastAPI's
    # built-in UIs: no Swagger UI, no Swagger OAuth redirect, no CDN Redoc
    # (ARCHITECTURE.md §9.14). ``/openapi.json`` stays the static document.
    app = FastAPI(
        title="JustERP API",
        version="1.0",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url="/openapi.json",
        swagger_ui_oauth2_redirect_url=None,
    )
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
                            headers={
                                "Retry-After": str(wait),
                                **rate_limit_headers(
                                    limit=resolved.rate_limit_ip_max_requests,
                                    remaining=0,
                                    reset=wait,
                                ),
                            },
                            media_type=PROBLEM_MIME,
                        )
                    remaining, reset = limiter.state(
                        f"ip:{host}",
                        limit=resolved.rate_limit_ip_max_requests,
                        window=resolved.rate_limit_ip_window_seconds,
                    )
                    response = await call_next(request)
                    for name, value in rate_limit_headers(
                        limit=resolved.rate_limit_ip_max_requests,
                        remaining=remaining,
                        reset=reset,
                    ).items():
                        response.headers[name] = value
                    return response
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
    app.include_router(features_router)
    app.include_router(frontend_modules_meta_router)
    app.include_router(frontend_modules_router)
    app.include_router(config_router)
    app.include_router(customization_router)
    app.include_router(access_router)
    app.include_router(inspector_router)
    app.include_router(preferences_router)
    app.include_router(theme_router)
    app.include_router(meta_router)
    app.include_router(modules_router)
    app.include_router(platform_router)
    app.include_router(openapi_router)
    app.include_router(docs_router)
    app.include_router(resource_router)
    app.include_router(transfer_router)
    app.include_router(session_router)
    app.include_router(users_router)
    app.include_router(users_invitation_router)
    app.include_router(shares_router)
    app.include_router(settings_router)
    # Optional modules (webhooks, CRM, ...) mount below: a module that
    # declares `api_prefix` additionally serves its stable paths (issue
    # #222, ARCHITECTURE.md §9.11). The kernel owns no module routes.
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
        return problem_response(404, "not_found", str(exc))

    @app.exception_handler(errors.PermissionDenied)
    async def forbidden_handler(_req: Request, exc: errors.PermissionDenied) -> JSONResponse:
        return problem_response(403, "forbidden", str(exc))

    @app.exception_handler(errors.FeatureUnavailable)
    async def feature_unavailable_handler(
        _req: Request, exc: errors.FeatureUnavailable
    ) -> JSONResponse:
        return problem_response(503, "feature_unavailable", str(exc), details=exc.details or None)

    @app.exception_handler(errors.ValidationError)
    async def validation_handler(_req: Request, exc: errors.ValidationError) -> JSONResponse:
        return problem_response(400, "validation_error", str(exc), errors=exc.field_errors or None)

    @app.exception_handler(errors.UnprocessableError)
    async def unprocessable_handler(_req: Request, exc: errors.UnprocessableError) -> JSONResponse:
        # 422 shares the validation_error shape with a distinct status:
        # 400 is a semantic rejection, 422 a request-shape one (FastAPI
        # body errors arrive here too via RequestValidationError above,
        # idempotency fingerprint mismatches via UnprocessableError).
        return problem_response(422, "validation_error", str(exc), errors=exc.field_errors or None)

    @app.exception_handler(429)
    async def rate_limit_handler(_req: Request, exc: HTTPException) -> JSONResponse:
        retry_after = exc.headers.get("Retry-After", "1") if exc.headers else "1"
        try:
            wait = max(1, int(retry_after))
        except ValueError:
            wait = 1
        headers = {"Retry-After": str(wait)}
        if exc.headers:
            for name in ("RateLimit-Limit", "RateLimit-Remaining", "RateLimit-Reset"):
                if name in exc.headers:
                    headers[name] = exc.headers[name]
        return problem_response(
            429,
            "rate_limited",
            "Rate limit exceeded, retry shortly",
            retry_after=wait,
            headers=headers,
        )

    @app.exception_handler(errors.InvitationsUnsafeError)
    async def invitations_unsafe_handler(
        _req: Request, exc: errors.InvitationsUnsafeError
    ) -> JSONResponse:
        return problem_response(409, "invitations_unsafe_auth_configuration", str(exc))

    @app.exception_handler(errors.ConflictError)
    async def conflict_handler(_req: Request, exc: errors.ConflictError) -> JSONResponse:
        return problem_response(
            409,
            "conflict",
            str(exc),
            errors=exc.field_errors or None,
            details=exc.details or None,
        )

    @app.exception_handler(RequestValidationError)
    async def request_validation_handler(
        _req: Request, exc: RequestValidationError
    ) -> JSONResponse:
        problems = [
            {
                "field": ".".join(str(part) for part in item["loc"]) or "body",
                "message": str(item["msg"]),
            }
            for item in exc.errors()
        ]
        return problem_response(
            422, "validation_error", "Request failed validation", errors=problems or None
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(_req: Request, exc: StarletteHTTPException) -> JSONResponse:
        # Covers the stragglers that previously returned FastAPI's default
        # ``{"detail": ...}`` body: missing/invalid bearer tokens (401),
        # unknown routes (404), wrong methods (405), and the explicit
        # ``HTTPException`` raises in session/module routers. Every one
        # keeps its status code and ``WWW-Authenticate`` header but adopts
        # the shared problem+json shape (issue #104, slice 1).
        status = int(exc.status_code)
        headers = dict(exc.headers) if exc.headers else None
        detail = str(exc.detail) if isinstance(exc.detail, str) else "Request failed"
        if status == 401:
            return problem_response(401, "unauthorized", detail, headers=headers)
        if status == 403:
            return problem_response(403, "forbidden", detail, headers=headers)
        if status == 404:
            title = detail if detail != "Not Found" else "Not found"
            return problem_response(404, "not_found", title, headers=headers)
        if status == 405:
            return problem_response(405, "method_not_allowed", detail, headers=headers)
        problem_type = "rate_limited" if status == 429 else "http_error"
        return problem_response(status, problem_type, detail, headers=headers)

    @app.exception_handler(Exception)
    async def unhandled_handler(_req: Request, _exc: Exception) -> JSONResponse:
        logger.exception("unhandled exception")
        return problem_response(500, "internal_error", "Internal server error")

    return app


app = create_app()
