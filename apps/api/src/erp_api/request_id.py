"""Request ids: every API request carries one into its audit rows (issue #357).

A pure ASGI middleware: it takes the caller's ``X-Request-ID`` when it is a
short token of safe characters (a proxy or client correlating its own
logs), otherwise mints one, runs the request inside
:func:`erp_core.kernel.audit.audit_request` so every ``audit.change_log``
row the request writes carries it, and echoes it in the ``X-Request-ID``
response header.
"""

from __future__ import annotations

import re
from typing import Final
from uuid import uuid4

from erp_core.kernel.audit import audit_request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

__all__ = ["REQUEST_ID_HEADER", "RequestIdMiddleware", "request_id_from"]

#: The request and response header.
REQUEST_ID_HEADER: Final = "X-Request-ID"

_HEADER_KEY: Final = REQUEST_ID_HEADER.lower().encode("latin-1")
_SAFE: Final = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


def request_id_from(headers: list[tuple[bytes, bytes]]) -> str:
    """The caller's request id when it is safe to keep, else a fresh one."""
    for key, value in headers:
        if key.lower() == _HEADER_KEY:
            candidate = value.decode("latin-1").strip()
            if _SAFE.match(candidate):
                return candidate
            break
    return uuid4().hex


class RequestIdMiddleware:
    """Tag each HTTP request (and its audit rows) with a request id."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Run the request with its id in context and in the response headers."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_id = request_id_from(list(scope.get("headers", [])))

        async def send_with_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = [
                    (key, value)
                    for key, value in message.get("headers", [])
                    if key.lower() != _HEADER_KEY
                ]
                headers.append((_HEADER_KEY, request_id.encode("latin-1")))
                message["headers"] = headers
            await send(message)

        with audit_request(request_id):
            await self.app(scope, receive, send_with_id)
