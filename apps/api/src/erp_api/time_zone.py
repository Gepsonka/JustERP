"""The time zone of the caller's browser, from the ``Time-Zone`` header (issue #538).

It counts only for somebody who has none in their profile and whose company has
none either; :mod:`erp_core.time_zones` decides. An unknown name is ignored.
"""

from __future__ import annotations

from typing import Final

from erp_core.time_zones import use_browser_time_zone
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

__all__ = ["TIME_ZONE_HEADER", "TimeZoneMiddleware"]

#: An IANA name such as ``Europe/Budapest``.
TIME_ZONE_HEADER: Final = "Time-Zone"


class TimeZoneMiddleware:
    """Run each HTTP request with what its browser says about the time zone."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Set the browser's zone, which also keeps one request's zone from the next."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        with use_browser_time_zone(Headers(scope=scope).get(TIME_ZONE_HEADER)):
            await self.app(scope, receive, send)
