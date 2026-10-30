"""In-process rate limiting (``ARCHITECTURE.md`` §12, §23).

A sliding-window limiter keyed on the authenticated identity
(``(tenant_id, subject)`` per principal) plus a wider per-tenant bucket,
both derived from the bearer token — never from client-supplied headers.
The token is decoded *without* verification for keying only; the normal
auth dependency still verifies it and rejects forgeries before any
handler runs, so a fake token can at worst burn its own bucket.

Limits come from environment settings with generous defaults that never
interfere with the test suite. Health, docs and OpenAPI routes are
exempt. This is deliberately per process: a deployment with several API
replicas needs a shared store (Redis), which arrives in a later ticket —
see the limitation note in ``apps/docs/internal/api/generic-api.md``.
"""

from __future__ import annotations

import base64
import json
import threading
import time
from collections import OrderedDict, deque

#: Paths that never count against any bucket (no auth, no tenant data).
EXEMPT_PATHS = frozenset(
    {
        "/health",
        "/docs",
        "/redoc",
        "/openapi.json",
        "/api/v1/openapi.json",
    }
)

#: Upper bound on tracked buckets; the oldest idle bucket is evicted past it.
_MAX_BUCKETS = 10_000


def extract_principal(token: str) -> tuple[str, str] | None:
    """Return ``(tenant_id, subject)`` from a JWT without verifying it.

    ``None`` when the token is not a decodable JWT carrying both claims;
    callers skip limiting then and let auth reject the request.
    """
    parts = token.split(".")
    if len(parts) != 3:
        return None
    try:
        padded = parts[1] + "=" * (-len(parts[1]) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode()))
    except (ValueError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    tenant_id = payload.get("tenant_id")
    subject = payload.get("sub")
    if not isinstance(tenant_id, str) or not tenant_id:
        return None
    if not isinstance(subject, str) or not subject:
        return None
    return tenant_id, subject


class RateLimiter:
    """Sliding-window counters shared by every request in this process."""

    def __init__(self, max_buckets: int = _MAX_BUCKETS) -> None:
        self._buckets: OrderedDict[str, deque[float]] = OrderedDict()
        self._max_buckets = max_buckets
        self._lock = threading.Lock()

    def check(
        self, key: str, *, limit: int, window: float, now: float | None = None
    ) -> float | None:
        """Record one hit; return retry-after seconds when over ``limit``.

        Counts the hits inside ``(now - window, now]``. At most ``limit``
        hits pass per window; the ``limit + 1``-st is rejected until the
        oldest hit in the window ages out.
        """
        moment = time.monotonic() if now is None else now
        cutoff = moment - window
        with self._lock:
            bucket = self._buckets.get(key)
            if bucket is None:
                bucket = self._buckets[key] = deque()
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= limit:
                return max(bucket[0] + window - moment, 0.0)
            bucket.append(moment)
            self._buckets.move_to_end(key)
            while len(self._buckets) > self._max_buckets:
                self._buckets.popitem(last=False)
            return None
