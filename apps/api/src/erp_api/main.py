"""FastAPI app factory (single write path)."""

from __future__ import annotations

from collections.abc import AsyncIterator

from erp_core import errors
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
