"""FastAPI app factory (single write path)."""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import Annotated
from uuid import UUID

import asyncpg
from erp_core import db, errors
from erp_core.deps import CurrentContext, allow_service_accounts
from erp_core.example_secrets import warn_about_example_secrets
from erp_core.identity import close_sidecar_client
from erp_core.kernel.access_guards import register_kernel_guards
from erp_core.kernel.audit import register_kernel_audit
from erp_core.kernel.catalog_hooks import ensure_catalog_hooks
from erp_core.metadata.compiler import start_meta_invalidation_listener
from erp_core.modules.registration import RouterRegistration
from erp_core.sdk.backend import engine_backend
from erp_core.storage import ensure_bucket, get_s3_client, s3_settings_from_env
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from erp_api.access import router as access_router
from erp_api.branding import router as branding_router
from erp_api.company_hints import router as company_hints_router
from erp_api.countries import router as countries_router
from erp_api.custom_entities import router as custom_entities_router
from erp_api.customization import router as customization_router
from erp_api.docs import router as docs_router
from erp_api.features import router as features_router
from erp_api.frontend_modules import meta_router as frontend_modules_meta_router
from erp_api.frontend_modules import router as frontend_modules_router
from erp_api.i18n import (
    localize_detail,
    localize_field_errors,
    problem_title,
    request_language,
)
from erp_api.inspector import router as inspector_router
from erp_api.internal import InternalListener, start_internal_listener
from erp_api.languages import router as languages_router
from erp_api.logs import configure_api_logging, log_unhandled
from erp_api.meta import router as meta_router
from erp_api.module_routers import get_module_router_registrations, mount_module_routers
from erp_api.modules import router as modules_router
from erp_api.my_files import router as my_files_router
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
from erp_api.realtime import hub as realtime_hub
from erp_api.realtime import router as realtime_router
from erp_api.request_id import RequestIdMiddleware
from erp_api.resource import router as resource_router
from erp_api.service_accounts import router as service_accounts_router
from erp_api.session import router as session_router
from erp_api.settings import ApiSettings
from erp_api.settings_api import router as settings_router
from erp_api.shares import router as shares_router
from erp_api.tax import router as tax_router
from erp_api.tenants import router as tenants_router
from erp_api.text_input import refuse_unstorable_text
from erp_api.theme import router as theme_router
from erp_api.time_zone import TimeZoneMiddleware
from erp_api.users import invitation_router as users_invitation_router
from erp_api.users import router as users_router

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Bind the internal listener, warm up the engine pool, listen for invalidation."""
    # Here and not at import: only a process that serves the app owns its log.
    configure_api_logging()
    warn_about_example_secrets()
    # Before the rest, so a taken port fails the startup before anything else runs.
    internal = await _start_internal_listener(app.state.engine_internal)
    app.state.internal_listener = internal
    try:
        async with _engine_services():
            yield
    finally:
        # The listener before the pool: a claims request after the pool closed
        # would open a new one during shutdown.
        try:
            if internal is not None:
                await internal.stop()
        finally:
            try:
                await close_sidecar_client()
            finally:
                await db.close_pool()


@asynccontextmanager
async def _engine_services() -> AsyncIterator[None]:
    """The pool, the catalog hooks, the storage bucket and the shared listeners.

    ``lifespan`` closes the pool, after the internal listener that uses it.
    """
    pool = await db.get_pool()
    # The kernel hooks that follow the catalog (document rules, #358),
    # before the first request; transactions re-check them.
    async with pool.acquire() as connection:
        await ensure_catalog_hooks(connection)
    await _ensure_storage_bucket()
    listener = await start_meta_invalidation_listener()
    try:
        # Shared LISTEN for realtime hints (§17.3): starting it only spawns
        # the supervisor task — connecting (and its retries) happens inside,
        # so this never blocks boot.
        await realtime_hub.start()
        yield
    finally:
        if listener is not None:
            listener.cancel()
            with suppress(asyncio.CancelledError):
                await listener
        with suppress(Exception):
            await realtime_hub.stop()


async def _start_internal_listener(address: tuple[str, int] | None) -> InternalListener | None:
    """The engine-internal listener (``erp_api.internal``), when a port is configured.

    Binding happens before anything else, and a port that cannot be bound
    fails the startup: the sign-in service cannot mint tokens without it.
    """
    if address is None:
        if os.environ.get("AUTH_INTERNAL_SECRET"):
            logger.warning(
                "ENGINE_INTERNAL_PORT is unset: the sign-in service cannot read token claims"
            )
        return None
    return await start_internal_listener(*address)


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


async def get_left_tenant(ctx: CurrentContext) -> str | None:
    """The tenant the caller last chose and has been put out of since."""
    return await db.left_tenant_name(UUID(ctx.user_id))


def create_app(
    settings: ApiSettings | None = None,
    *,
    module_routers: tuple[RouterRegistration, ...] | list[RouterRegistration] | None = None,
) -> FastAPI:
    """Build the FastAPI application: settings, engine, modules, routers, handlers."""
    # Fail fast on a missing, duplicate or foreign module SDK backend
    # (issue #347) instead of a 500 on every module route.
    engine_backend()
    # The kernel access and tenancy guards (issue #360) and the audit trail
    # (issue #357), before any write.
    register_kernel_guards()
    register_kernel_audit()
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
        # Before the dependencies of every route, also those of modules.
        dependencies=[Depends(refuse_unstorable_text)],
    )
    app.state.rate_limiter = RateLimiter()
    app.state.rate_limit_settings = resolved
    app.state.strict_global_decorators = resolved.strict_global_decorators
    app.state.engine_internal = (
        None
        if resolved.engine_internal_port is None
        else (resolved.engine_internal_host, resolved.engine_internal_port)
    )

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

    app.add_middleware(TimeZoneMiddleware)

    # Outermost: every request, rate-limited or not, carries a request id
    # into its audit rows and its response (``X-Request-ID``).
    app.add_middleware(RequestIdMiddleware)

    # Navigation and languages first: ``/meta/{entity}`` below would
    # otherwise swallow ``/meta/navigation`` and ``/meta/languages``.
    # Custom fields and preferences next: ``/{entity}/custom-fields`` and
    # ``/{entity}/views/{view_type}/preferences`` sit under the generic
    # ``/meta/{entity}`` route, so they register before ``meta_router``.
    app.include_router(navigation_router)
    app.include_router(languages_router)
    app.include_router(countries_router)
    app.include_router(company_hints_router)
    app.include_router(tenants_router)
    app.include_router(features_router)
    app.include_router(frontend_modules_meta_router)
    app.include_router(frontend_modules_router)
    app.include_router(customization_router)
    app.include_router(custom_entities_router)
    app.include_router(access_router)
    app.include_router(service_accounts_router)
    app.include_router(inspector_router)
    app.include_router(preferences_router)
    app.include_router(my_files_router)
    app.include_router(theme_router)
    app.include_router(branding_router)
    app.include_router(meta_router)
    app.include_router(modules_router)
    app.include_router(platform_router)
    app.include_router(openapi_router)
    app.include_router(docs_router)
    app.include_router(resource_router)
    app.include_router(session_router)
    app.include_router(users_router)
    app.include_router(users_invitation_router)
    app.include_router(shares_router)
    app.include_router(settings_router)
    app.include_router(tax_router)
    app.include_router(realtime_router)
    # Optional modules (webhooks, import_export, CRM, ...) mount below: a module that
    # declares `api_prefix` additionally serves its stable paths (issue
    # #222, ARCHITECTURE.md §9.11). The kernel owns no module routes.
    if module_routers is None:
        module_routers = get_module_router_registrations()
    mount_module_routers(app, module_routers)

    @app.get("/health")
    async def health(request: Request) -> JSONResponse:
        # Without its internal listener the API still answers, but nobody can
        # sign in and every session ends within the hour.
        internal: InternalListener | None = getattr(request.app.state, "internal_listener", None)
        if internal is not None and not internal.is_running:
            return JSONResponse(
                {"status": "unavailable", "detail": "the internal listener has stopped"},
                status_code=503,
            )
        return JSONResponse({"status": "ok"})

    @app.get("/api/v1/me", dependencies=[Depends(require_rate_limit)])
    @allow_service_accounts
    async def me(
        ctx: CurrentContext, left_tenant: Annotated[str | None, Depends(get_left_tenant)]
    ) -> dict[str, object]:
        return {
            "user_id": ctx.user_id,
            "tenant_id": ctx.tenant_id,
            "roles": list(ctx.roles),
            "platform_admin": ctx.platform_admin,
            "principal_type": ctx.principal_type,
            "scopes": list(ctx.scopes),
            # So that the app can say why it opens in another tenant.
            "left_tenant": left_tenant,
        }

    def _handler_language(request: Request) -> str:
        # Stateless negotiation for problem responses (issue #254): the
        # handlers have no tenant context, so Accept-Language decides and
        # Content-Language reports which catalog localized the members.
        return request_language(request.headers.get("accept-language"))

    @app.exception_handler(errors.NotFound)
    async def not_found_handler(request: Request, exc: errors.NotFound) -> JSONResponse:
        language = _handler_language(request)
        return problem_response(
            404,
            "not_found",
            problem_title("not_found", language),
            detail=localize_detail(exc, language=language),
            details=exc.details or None,
            language=language,
        )

    @app.exception_handler(errors.PermissionDenied)
    async def forbidden_handler(request: Request, exc: errors.PermissionDenied) -> JSONResponse:
        language = _handler_language(request)
        return problem_response(
            403,
            "forbidden",
            problem_title("forbidden", language),
            detail=localize_detail(exc, language=language),
            # Which right is missing on what, for a program that has to say so.
            details=(
                {name: exc.params[name] for name in ("entity", "right")}
                if {"entity", "right"} <= exc.params.keys()
                else exc.details or None
            ),
            language=language,
        )

    @app.exception_handler(errors.TenantSuspendedError)
    async def tenant_suspended_handler(
        request: Request, exc: errors.TenantSuspendedError
    ) -> JSONResponse:
        language = _handler_language(request)
        return problem_response(
            403,
            "tenant_suspended",
            problem_title("tenant_suspended", language),
            detail=localize_detail(exc, language=language),
            language=language,
        )

    @app.exception_handler(errors.FeatureUnavailable)
    async def feature_unavailable_handler(
        request: Request, exc: errors.FeatureUnavailable
    ) -> JSONResponse:
        language = _handler_language(request)
        return problem_response(
            503,
            "feature_unavailable",
            problem_title("feature_unavailable", language),
            detail=localize_detail(exc, language=language),
            details=exc.details or None,
            language=language,
        )

    @app.exception_handler(errors.ServiceUnavailable)
    async def service_unavailable_handler(
        request: Request, exc: errors.ServiceUnavailable
    ) -> JSONResponse:
        language = _handler_language(request)
        return problem_response(
            503,
            "service_unavailable",
            problem_title("service_unavailable", language),
            detail=localize_detail(exc, language=language),
            retry_after=exc.retry_after,
            headers={"Retry-After": str(exc.retry_after)},
            language=language,
        )

    @app.exception_handler(errors.ValidationError)
    async def validation_handler(request: Request, exc: errors.ValidationError) -> JSONResponse:
        language = _handler_language(request)
        return problem_response(
            400,
            "validation_error",
            problem_title("validation_error", language),
            detail=localize_detail(exc, language=language),
            errors=localize_field_errors(exc.field_errors, language=language, params=exc.params),
            details=exc.details or None,
            language=language,
        )

    @app.exception_handler(errors.UnprocessableError)
    async def unprocessable_handler(
        request: Request, exc: errors.UnprocessableError
    ) -> JSONResponse:
        # 422 shares the validation_error shape with a distinct status:
        # 400 is a semantic rejection, 422 a request-shape one (FastAPI
        # body errors arrive here too via RequestValidationError above,
        # idempotency fingerprint mismatches via UnprocessableError).
        language = _handler_language(request)
        return problem_response(
            422,
            "validation_error",
            problem_title("validation_error", language),
            detail=localize_detail(exc, language=language),
            errors=localize_field_errors(exc.field_errors, language=language, params=exc.params),
            language=language,
        )

    @app.exception_handler(429)
    async def rate_limit_handler(request: Request, exc: HTTPException) -> JSONResponse:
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
        language = _handler_language(request)
        return problem_response(
            429,
            "rate_limited",
            problem_title("rate_limited", language),
            retry_after=wait,
            headers=headers,
            language=language,
        )

    @app.exception_handler(errors.InvitationsUnsafeError)
    async def invitations_unsafe_handler(
        request: Request, exc: errors.InvitationsUnsafeError
    ) -> JSONResponse:
        language = _handler_language(request)
        return problem_response(
            409,
            "invitations_unsafe_auth_configuration",
            problem_title("invitations_unsafe_auth_configuration", language),
            detail=localize_detail(exc, language=language),
            language=language,
        )

    @app.exception_handler(errors.ConflictError)
    async def conflict_handler(request: Request, exc: errors.ConflictError) -> JSONResponse:
        language = _handler_language(request)
        return problem_response(
            409,
            "conflict",
            problem_title("conflict", language),
            detail=localize_detail(exc, language=language),
            errors=localize_field_errors(exc.field_errors, language=language, params=exc.params),
            details=exc.details or None,
            language=language,
        )

    @app.exception_handler(errors.AnswerGone)
    async def answer_gone_handler(request: Request, exc: errors.AnswerGone) -> JSONResponse:
        language = _handler_language(request)
        return problem_response(
            410,
            "answer_gone",
            problem_title("answer_gone", language),
            detail=localize_detail(exc, language=language),
            details=exc.details,
            language=language,
        )

    # A deadlock or serialization failure means a concurrent request won the
    # same rows: the database transaction rolled back and the client may
    # retry. A 409 instead of an unmapped 500. (Side effects outside the
    # database, such as sidecar calls, are not rolled back.)
    @app.exception_handler(asyncpg.DeadlockDetectedError)
    @app.exception_handler(asyncpg.SerializationError)
    async def retryable_conflict_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.info("retryable database conflict: %s", type(exc).__name__)
        conflict = errors.ConflictError(
            "A concurrent change conflicted with this request and it was rolled back; retry it."
        )
        conflict.details = {"retryable": True}
        return await conflict_handler(request, conflict)

    @app.exception_handler(RequestValidationError)
    async def request_validation_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        # FastAPI body errors carry no stable code of their own: a missing
        # value is "required", everything else "invalid" (issue #254).
        problems = []
        for item in exc.errors():
            error_type = str(item.get("type", ""))
            code = "required" if error_type == "missing" else "invalid"
            problems.append(
                {
                    "field": ".".join(str(part) for part in item["loc"]) or "body",
                    "code": code,
                    "message": str(item["msg"]),
                }
            )
        language = _handler_language(request)
        return problem_response(
            422,
            "validation_error",
            problem_title("validation_error", language),
            detail=problem_title("validation_error", language),
            errors=localize_field_errors(problems, language=language),
            language=language,
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        # Covers the stragglers that previously returned FastAPI's default
        # ``{"detail": ...}`` body: missing/invalid bearer tokens (401),
        # unknown routes (404), wrong methods (405), and the explicit
        # ``HTTPException`` raises in session/module routers. Every one
        # keeps its status code and ``WWW-Authenticate`` header but adopts
        # the shared problem+json shape (issue #104, slice 1). Titles
        # follow Accept-Language; the raised detail stays the source text.
        language = _handler_language(request)
        status = int(exc.status_code)
        headers = dict(exc.headers) if exc.headers else None
        detail = str(exc.detail) if isinstance(exc.detail, str) else "Request failed"
        if status == 401:
            return problem_response(
                401,
                "unauthorized",
                problem_title("unauthorized", language),
                detail=None if detail == "Unauthorized" else detail,
                language=language,
                headers=headers,
            )
        if status == 403:
            return problem_response(
                403,
                "forbidden",
                problem_title("forbidden", language),
                detail=None if detail == "Forbidden" else detail,
                language=language,
                headers=headers,
            )
        if status == 404:
            title = problem_title("not_found", language)
            detail_out = None if detail == "Not Found" else detail
            return problem_response(
                404,
                "not_found",
                title,
                detail=detail_out,
                language=language,
                headers=headers,
            )
        if status == 405:
            return problem_response(
                405,
                "method_not_allowed",
                problem_title("method_not_allowed", language),
                detail=None if detail == "Method Not Allowed" else detail,
                language=language,
                headers=headers,
            )
        problem_type = "rate_limited" if status == 429 else "http_error"
        return problem_response(
            status,
            problem_type,
            problem_title(problem_type, language),
            language=language,
            headers=headers,
        )

    @app.exception_handler(Exception)
    async def unhandled_handler(request: Request, exc: Exception) -> JSONResponse:
        log_unhandled(logger, exc)
        language = _handler_language(request)
        return problem_response(
            500,
            "internal_error",
            problem_title("internal_error", language),
            language=language,
        )

    return app


app = create_app()
