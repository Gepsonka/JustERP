"""HMAC signature verification for remote module webhooks."""

from __future__ import annotations

import hashlib
import hmac
import time


def verify_signature(
    secret: str, body: bytes, signature: str, timestamp: str, tolerance_s: int = 300
) -> bool:
    """Whether ``signature`` is a fresh, valid HMAC of ``timestamp.body``."""
    try:
        ts = int(timestamp)
    except ValueError:
        return False
    if abs(time.time() - ts) > tolerance_s:
        return False
    expected = hmac.new(
        secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, signature)
