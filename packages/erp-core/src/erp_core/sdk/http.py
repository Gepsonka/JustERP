"""HTTP helpers for module routes: request bodies, problem responses, rate limits.

Module routers (``ARCHITECTURE.md`` §12) answer exactly like the generic
resource routes: RFC 9457 problem bodies and the per-user rate limit come
from the engine. Part of the module SDK (:mod:`erp_core.sdk`, issue #347).
"""

from __future__ import annotations

from typing import Any

from fastapi import Request, Response
from fastapi.responses import JSONResponse

from erp_core.deps import CurrentContext
from erp_core.engine import EngineHandle
from erp_core.sdk.backend import engine_backend

__all__ = ["field_labels", "json_body", "problem_response", "require_rate_limit"]


async def json_body(request: Request) -> dict[str, Any]:
    """The request body as a JSON object (a 400 ``ValidationError`` otherwise)."""
    return await engine_backend().json_body(request)


async def field_labels(request: Request, engine: EngineHandle, entity_key: str) -> dict[str, str]:
    """Field labels by name as the caller's screens show them (since SDK 1.14.0)."""
    return await engine_backend().field_labels(request, engine, entity_key)


def problem_response(
    status: int,
    problem_type: str,
    title: str,
    *,
    detail: str | None = None,
    errors: list[dict[str, str]] | None = None,
    details: dict[str, Any] | None = None,
    retry_after: int | None = None,
    headers: dict[str, str] | None = None,
    language: str | None = None,
) -> JSONResponse:
    """An ``application/problem+json`` response shaped like the engine's own."""
    return engine_backend().problem_response(
        status,
        problem_type,
        title,
        detail=detail,
        errors=errors,
        details=details,
        retry_after=retry_after,
        headers=headers,
        language=language,
    )


async def require_rate_limit(request: Request, ctx: CurrentContext, response: Response) -> None:
    """FastAPI dependency: the per-user request rate limit (429 when exceeded).

    Use it as ``APIRouter(dependencies=[Depends(require_rate_limit)])``.
    """
    await engine_backend().require_rate_limit(request, ctx, response)
