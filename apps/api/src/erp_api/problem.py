"""RFC 9457 ``application/problem+json`` error envelope (issue #104, slice 1).

Every error response the API returns shares one shape so API clients can
branch on ``type`` + ``status`` without sniffing endpoints::

    {"type": "validation_error", "title": "...", "status": 400, "errors": [...]}

``type`` stays the short kebab string the API already used
(``validation_error``, ``not_found``, ``forbidden``, ``conflict``,
``rate_limited``) plus ``unauthorized``, ``method_not_allowed`` and
``internal_error`` for the stragglers that previously returned FastAPI's
default ``{"detail": ...}`` body. ``status`` always mirrors the HTTP
status code (RFC 9457 §3.1). Optional members: ``detail`` (one-line
machine-safe extra), ``errors`` (per-field problems on 400/422),
``details`` (409 conflict extras such as ``current_version``, the ``entity`` and
``right`` a 403 is about),
``retry_after`` (429 and 503 ``service_unavailable``). The media type is always
``application/problem+json``.
"""

from __future__ import annotations

import json
from typing import Any, override

from fastapi.responses import JSONResponse

#: Media type of every error response.
PROBLEM_MIME = "application/problem+json"


class _ProblemResponse(JSONResponse):
    """A message may quote what the client sent, also a broken Unicode character."""

    @override
    def render(self, content: Any) -> bytes:
        text = json.dumps(content, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        return text.encode("utf-8", "replace")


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
    """Build one ``problem+json`` error response with a fixed member order.

    ``language`` is the negotiated render language (issue #254): it is
    echoed back as ``Content-Language`` so API clients can tell which
    catalog localized the human-readable members.
    """
    content: dict[str, Any] = {"type": problem_type, "title": title, "status": status}
    if detail is not None:
        content["detail"] = detail
    if errors is not None:
        content["errors"] = errors
    if details is not None:
        content["details"] = details
    if retry_after is not None:
        content["retry_after"] = retry_after
    outgoing = dict(headers) if headers else {}
    if language is not None:
        outgoing.setdefault("Content-Language", language)
    return _ProblemResponse(
        status_code=status, content=content, headers=outgoing or None, media_type=PROBLEM_MIME
    )
