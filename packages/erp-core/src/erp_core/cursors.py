"""Page cursors: where the next page of a list starts, as opaque text.

A cursor comes back from the client, who can change it. It holds only a place
in a list the caller may read, so a changed one shows nothing foreign; but
whatever it holds is refused here with a 400 for ``cursor`` before it reaches
the database (issue #500).
"""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping
from datetime import datetime
from typing import Any, cast
from uuid import UUID

from erp_core.errors import ValidationError
from erp_core.filters import CoercedValue, FieldType, FilterError, coerce_value

__all__ = [
    "cursor_error",
    "cursor_value",
    "decode_cursor",
    "decode_time_cursor",
    "encode_cursor",
    "encode_time_cursor",
]


def cursor_error(message: str) -> ValidationError:
    """The 400 for a cursor that this list did not make."""
    return ValidationError(
        f"Invalid cursor: {message}", field_errors=[{"field": "cursor", "message": message}]
    )


def encode_cursor(payload: Mapping[str, Any]) -> str:
    """``payload`` (JSON values) as text that fits in a URL."""
    return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()


def decode_cursor(raw: str) -> dict[str, Any]:
    """The payload of a cursor; its values still need :func:`cursor_value`."""
    try:
        payload = json.loads(base64.urlsafe_b64decode(raw.encode()).decode())
    except (ValueError, RecursionError) as exc:
        raise cursor_error("cursor is not decodable") from exc
    if not isinstance(payload, dict):
        raise cursor_error("cursor is not decodable")
    return payload


def cursor_value(value: Any, fieldtype: FieldType) -> CoercedValue:
    """One value of the payload, checked like the value of a filter."""
    try:
        return coerce_value(value, fieldtype, name="cursor")
    except FilterError as exc:
        raise cursor_error("cursor value is malformed") from exc


def encode_time_cursor(at: datetime, row_id: UUID) -> str:
    """The place of a row in a list ordered by time and id."""
    return encode_cursor({"at": at.isoformat(), "id": str(row_id)})


def decode_time_cursor(raw: str) -> tuple[datetime, UUID]:
    """The time and id of :func:`encode_time_cursor`."""
    payload = decode_cursor(raw)
    return (
        cast("datetime", cursor_value(payload.get("at"), "datetime")),
        cast("UUID", cursor_value(payload.get("id"), "uuid")),
    )
