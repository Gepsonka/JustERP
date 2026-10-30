"""Post-authentication rate limiting (``ARCHITECTURE.md`` §12, §23).

The limiter runs only AFTER the bearer token is verified, never before:
:func:`require_rate_limit` takes the already-authenticated
:class:`~erp_core.deps.RequestContext` and keys every bucket on those
verified claims. Forged, expired, or missing tokens fail authentication
(``401``) before any tenant or user bucket is touched, so an attacker
crafting tokens that name a victim tenant cannot burn the victim's
budget — the flood never reaches a tenant-keyed counter.

Buckets, in order:

* per principal: ``(tenant_id, principal_type, user_id)`` from the
  verified claims, so a service principal never shares a budget with a
  user even when both belong to the same tenant;
* per tenant: one shared bucket that caps the whole tenant;
* per client address (best effort, OFF by default): a bucket keyed on
  the directly connected peer (``request.client.host`` — never
  ``X-Forwarded-For``, there is no trusted-proxy configuration),
  enforced in middleware so floods of invalid tokens still meet *some*
  resistance before authentication rejects them. Enable it
  (``RATE_LIMIT_IP_MAX_REQUESTS > 0``) only when clients reach the API
  directly: behind a reverse proxy/ingress every client appears as the
  proxy address and would share one bucket (``ARCHITECTURE.md`` §21).

Health, docs and OpenAPI routes are exempt from every bucket. Limits
come from environment settings with generous defaults that never
interfere with the test suite. This is deliberately per process: a
deployment with several API replicas needs a shared store (Redis), which
arrives in a later ticket — see the limitation note in
``apps/docs/internal/api/generic-api.md``.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict, deque

from erp_core.deps import CurrentContext
from fastapi import HTTPException, Request

#: Paths that never count against any bucket (no auth, no tenant data, or
#: the tenant OpenAPI document, which stays freely fetchable).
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


def retry_wait(retry_after: float) -> int:
    """Whole-second ``Retry-After`` for a fractional sliding-window delay."""
    return max(1, int(retry_after) + 1)


def rate_limited_response(retry_after: float) -> dict[str, object]:
    """JSON body for a ``429`` with the single-endpoint error shape."""
    wait = retry_wait(retry_after)
    return {
        "type": "rate_limited",
        "title": "Rate limit exceeded, retry shortly",
        "retry_after": wait,
    }


async def require_rate_limit(request: Request, ctx: CurrentContext) -> None:
    """Enforce the principal and tenant buckets for one verified caller.

    Wired as a router dependency on every authenticated router, so it runs
    after :func:`~erp_core.deps.get_request_context` verified the token:
    ``ctx`` carries the verified ``(tenant_id, principal_type, user_id)``
    and nothing unverified ever reaches a bucket key. Raises ``429`` with a
    ``Retry-After`` header when the principal or the tenant bucket overflows.
    """
    settings = request.app.state.rate_limit_settings
    if not settings.rate_limit_enabled:
        return
    limiter: RateLimiter = request.app.state.rate_limiter
    retry_after = limiter.check(
        f"principal:{ctx.tenant_id}:{ctx.principal_type}:{ctx.user_id}",
        limit=settings.rate_limit_max_requests,
        window=settings.rate_limit_window_seconds,
    ) or limiter.check(
        f"tenant:{ctx.tenant_id}",
        limit=settings.rate_limit_tenant_max_requests,
        window=settings.rate_limit_tenant_window_seconds,
    )
    if retry_after is not None:
        wait = retry_wait(retry_after)
        raise HTTPException(
            status_code=429,
            detail="Rate limit exceeded, retry shortly",
            headers={"Retry-After": str(wait)},
        )
