"""Outbound webhook signing (issue #55, ``ARCHITECTURE.md`` §13.4).

Every delivery carries::

    X-ERP-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256 of "<t>.<raw body>">
    X-ERP-Event: <event type, e.g. crm.Customer.created>
    X-ERP-Delivery: <delivery id, stable across retries>

The receiver recomputes the HMAC over the raw request bytes and rejects
anything outside the replay window (:data:`REPLAY_TOLERANCE_SECONDS`).
Signing and verification never log or store the secret.
"""

from __future__ import annotations

import hashlib
import hmac
import time
from typing import Final

__all__ = [
    "DELIVERY_HEADER",
    "EVENT_HEADER",
    "REPLAY_TOLERANCE_SECONDS",
    "SIGNATURE_HEADER",
    "SIGNATURE_VERSION",
    "parse_signature_header",
    "sign_delivery",
    "verify_delivery",
]

#: Header carrying the timestamp and HMAC.
SIGNATURE_HEADER: Final[str] = "X-ERP-Signature"
#: Header carrying the event type (``{entity}.{kind}``).
EVENT_HEADER: Final[str] = "X-ERP-Event"
#: Header carrying the stable delivery id (unique per subscription + event).
DELIVERY_HEADER: Final[str] = "X-ERP-Delivery"
#: Signature scheme version pinned in the header.
SIGNATURE_VERSION: Final[str] = "v1"
#: How far a delivery timestamp may drift from the receiver's clock.
#: Matches the remote SDK's verification window (``erp_remote_sdk``).
REPLAY_TOLERANCE_SECONDS: Final[int] = 300


def sign_delivery(secret: bytes, body: bytes, timestamp: int) -> str:
    """Build the :data:`SIGNATURE_HEADER` value for ``body`` at ``timestamp``.

    The digest covers ``"<t>.<raw body>"`` so the timestamp itself is
    authenticated; a tampered ``t=`` fails verification instead of
    widening the replay window.
    """
    if not secret:
        raise ValueError("secret must not be empty")
    if timestamp < 0:
        raise ValueError(f"timestamp must not be negative, got {timestamp}")
    mac = hmac.new(secret, f"{timestamp}.".encode("ascii") + body, hashlib.sha256)
    return f"t={timestamp},v1={mac.hexdigest()}"


def parse_signature_header(value: str) -> tuple[int, str]:
    """Split a signature header into ``(timestamp, hex_digest)``.

    Raises :exc:`ValueError` when the shape is wrong; callers map that to
    a rejection, never to a retry.
    """
    parts = [part.strip() for part in value.split(",")]
    if len(parts) != 2:
        raise ValueError(f"malformed {SIGNATURE_HEADER}: expected two comma parts")
    timestamp_raw, _, digest_raw = parts[0].partition("=")
    version_raw, _, digest = parts[1].partition("=")
    if timestamp_raw != "t" or not digest_raw.isdigit():
        raise ValueError(f"malformed {SIGNATURE_HEADER}: bad t=<unix> part")
    if version_raw != SIGNATURE_VERSION or not digest:
        raise ValueError(f"malformed {SIGNATURE_HEADER}: bad v1=<hex> part")
    try:
        return int(digest_raw), digest
    except ValueError as exc:
        raise ValueError(f"malformed {SIGNATURE_HEADER}: bad t=<unix> part") from exc


def verify_delivery(
    secret: bytes,
    body: bytes,
    signature: str,
    *,
    now: int | None = None,
    tolerance_seconds: int = REPLAY_TOLERANCE_SECONDS,
) -> str | None:
    """Check a received delivery; ``None`` means valid.

    Returns a short machine-readable reason when the delivery must be
    rejected: ``missing``, ``malformed``, ``stale``, ``future`` or
    ``mismatch``. The timestamp is checked before the digest so replays
    fail fast without a (still constant-time) HMAC comparison; the digest
    comparison itself always uses :func:`hmac.compare_digest`.
    """
    if not signature:
        return "missing"
    try:
        timestamp, digest = parse_signature_header(signature)
    except ValueError:
        return "malformed"
    current = int(time.time()) if now is None else now
    skew = current - timestamp
    if skew > tolerance_seconds:
        return "stale"
    if skew < -tolerance_seconds:
        return "future"
    expected = hmac.new(secret, f"{timestamp}.".encode("ascii") + body, hashlib.sha256)
    if not hmac.compare_digest(expected.hexdigest(), digest):
        return "mismatch"
    return None
