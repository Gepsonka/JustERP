"""HTTP helpers for module routes: request bodies, problem responses, rate limits.

Module routers (``ARCHITECTURE.md`` §12) answer exactly like the generic
resource routes: RFC 9457 problem bodies and the per-user rate limit come
from the engine. Part of the module SDK (:mod:`erp_core.sdk`, issue #347).
"""

from __future__ import annotations

import functools
import inspect
import json
from collections.abc import Awaitable, Callable
from typing import Annotated, Any, cast

from fastapi import Header, Request, Response
from fastapi.responses import JSONResponse
from pydantic import TypeAdapter

from erp_core.deps import CurrentContext, TransactionContext
from erp_core.engine import EngineHandle
from erp_core.sdk.backend import engine_backend

__all__ = [
    "field_labels",
    "json_body",
    "problem_response",
    "repeat_safe",
    "require_rate_limit",
]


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


def repeat_safe[**P, T](route: Callable[P, Awaitable[T]]) -> Callable[P, Awaitable[T]]:
    """Let callers repeat a ``POST`` that creates something (since SDK 1.18.0).

    Goes between the router's decorator and the route::

        @router.post("/orders/{order_id}/make-invoice", status_code=201)
        @repeat_safe
        async def make_invoice(order_id: UUID, ...) -> MadeInvoice: ...

    With an ``Idempotency-Key`` header the route takes effect once, by the
    rules of the generic resource routes: the same key and body get the
    stored answer, the same key with another body a 422. The key is stored
    in the request's transaction, so a failed request does not use it up.
    The route's own dependencies, such as the permission check, run first.
    """
    signature = inspect.signature(route, eval_str=True)
    answer_type = signature.return_annotation

    def stored(request: Request, answer: Any) -> tuple[int, Any]:
        if isinstance(answer, JSONResponse):
            return answer.status_code, json.loads(bytes(answer.body))
        body = TypeAdapter(answer_type).dump_python(answer, mode="json", by_alias=True)
        return request.scope["route"].status_code or 200, body

    @functools.wraps(route)
    async def once(
        *,
        repeat_request: Request,
        repeat_ctx: CurrentContext,
        repeat_tx: TransactionContext,
        idempotency_key: str | None,
        **arguments: Any,
    ) -> Any:
        # Only declared for the API reference; the engine reads the header.
        del idempotency_key
        return await engine_backend().run_once(
            repeat_request,
            repeat_ctx,
            repeat_tx,
            lambda: route(**arguments),  # type: ignore[call-arg]
            functools.partial(stored, repeat_request),
        )

    key = Annotated[
        str | None,
        Header(
            alias="Idempotency-Key",
            description="Repeating the request with the same key takes effect once.",
        ),
    ]
    added = {
        "repeat_request": Request,
        "repeat_ctx": CurrentContext,
        "repeat_tx": TransactionContext,
    }
    keyword = inspect.Parameter.KEYWORD_ONLY
    parameters = [item.replace(kind=keyword) for item in signature.parameters.values()]
    parameters.extend(
        inspect.Parameter(name, keyword, annotation=kind) for name, kind in added.items()
    )
    parameters.append(
        inspect.Parameter("idempotency_key", keyword, default=None, annotation=key),
    )
    once.__signature__ = signature.replace(parameters=parameters)  # type: ignore[attr-defined]
    return cast("Callable[P, Awaitable[T]]", once)
