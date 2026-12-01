"""ETag / conditional-request helpers for the generic API (issue #104, slice 1).

Documents already carry an integer ``version`` for optimistic locking (§11):
these helpers expose it as an HTTP ``ETag`` so generic clients can cache
(``If-None-Match`` → ``304``) and guard writes (``If-Match``) without
learning the body-version convention. The body ``version`` keeps working
unchanged — ``If-Match`` is an alias, not a replacement.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Literal

from erp_core import errors
from fastapi import Request

#: ``If-Match: *`` — the resource must exist; the body ``version`` still applies.
IF_MATCH_ANY: Literal["*"] = "*"


def entity_etag(version: int) -> str:
    r"""Strong ETag for one document version (``\"3\"``)."""
    return f'"{int(version)}"'


def list_etag(payload: dict[str, Any]) -> str:
    r"""Weak-ish ETag for one list page (content hash, ``\"abc123…\"``)."""
    fingerprint = hashlib.sha256(
        json.dumps(payload, sort_keys=True, default=str).encode()
    ).hexdigest()[:16]
    return f'"{fingerprint}"'


def is_not_modified(request: Request, etag: str) -> bool:
    """True when the request's ``If-None-Match`` covers ``etag``."""
    sent = request.headers.get("if-none-match")
    if sent is None:
        return False
    candidates = [part.strip() for part in sent.split(",")]
    return "*" in candidates or etag in candidates


def parse_if_match(value: str | None) -> int | Literal["*"] | None:
    r"""Parse an ``If-Match`` header to an expected version.

    Accepts ``*`` (any current version), a bare integer (``3``), or a quoted
    ETag as sent back by ``GET`` (``\"3\"``, ``W/\"3\"``). Anything else is a
    400 naming the header. Returns ``None`` when the header is absent.
    """
    if value is None:
        return None
    text = value.strip()
    if text == "*":
        return IF_MATCH_ANY
    if text[:2] in ("W/", "w/"):
        text = text[2:].strip()
    if len(text) >= 2 and text.startswith('"') and text.endswith('"'):
        text = text[1:-1].strip()
    try:
        return int(text)
    except ValueError as exc:
        raise errors.ValidationError(
            f"Invalid If-Match {value!r}: expected a document version or '*'",
            field_errors=[{"field": "If-Match", "message": "expected a version or '*'"}],
        ) from exc


def apply_if_match(body: dict[str, Any], expected: int | Literal["*"] | None) -> dict[str, Any]:
    """Fold a parsed ``If-Match`` into the PATCH body (pure: unit-testable).

    The body ``version`` keeps working: when both are present they must agree
    (400 otherwise); when only the header is present its version is injected
    so the existing stale-check runs unchanged. ``*`` (or no header) leaves
    the body alone — the body's own required-``version`` rule still applies.
    """
    if expected is None or expected == IF_MATCH_ANY:
        return body
    if "version" in body and body["version"] != expected:
        raise errors.ValidationError(
            "If-Match does not match the body 'version'",
            field_errors=[{"field": "If-Match", "message": "does not match 'version'"}],
        )
    if "version" not in body:
        return {**body, "version": expected}
    return body
