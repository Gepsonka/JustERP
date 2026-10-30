"""FastAPI app factory (single write path)."""

from __future__ import annotations

from collections.abc import AsyncIterator

from erp_core import errors
from erp_core.deps import CurrentContext
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse


async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # TODO: init engine, JWKS cache, module discovery
    yield


def create_app() -> FastAPI:
    app = FastAPI(title="JustERP API", lifespan=lifespan)  # type: ignore[arg-type]  # FastAPI expects AbstractAsyncContextManager; asynccontextmanager generator is runtime-compatible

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

    @app.exception_handler(errors.ValidationError)
    async def validation_handler(_req: Request, exc: errors.ValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=400, content={"type": "validation_error", "title": str(exc)}
        )

    @app.exception_handler(errors.ConflictError)
    async def conflict_handler(_req: Request, exc: errors.ConflictError) -> JSONResponse:
        return JSONResponse(status_code=409, content={"type": "conflict", "title": str(exc)})

    return app


app = create_app()
