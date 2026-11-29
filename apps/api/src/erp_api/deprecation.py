r"""Opt-in endpoint deprecation headers (issue #104, slice 1).

An endpoint opts in with the ``deprecated_endpoint`` dependency factory::

    @router.get(
        \"/legacy\",
        dependencies=[Depends(deprecated_endpoint(\"Sun, 01 Nov 2026 00:00:00 GMT\"))],
        deprecated=True,
    )

Every response then carries ``Deprecation: true`` plus the ``Sunset`` date
(RFC 8594 / draft-ietf-httpapi-deprecation-header). The written policy —
one major version at a time with a notice period — lives in the public
API conventions page (``apps/docs/public/api/conventions.md``); this module
is only the mechanism. No endpoint is deprecated yet: the first use will
prove the headers in the wild.
"""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import Response

#: Value of the ``Deprecation`` header on every deprecated response.
DEPRECATION_HEADER_VALUE = "true"


def deprecated_endpoint(sunset: str) -> Callable[[Response], Coroutine[Any, Any, None]]:
    """Build a dependency that stamps ``Deprecation``/``Sunset`` headers.

    ``sunset`` must be an HTTP-date (``Sun, 06 Nov 1994 08:49:37 GMT``);
    it is stored verbatim so the OpenAPI document and the docs page stay
    the single source of the human-readable timetable.
    """

    async def _stamp_deprecation(response: Response) -> None:
        response.headers["Deprecation"] = DEPRECATION_HEADER_VALUE
        response.headers["Sunset"] = sunset

    _stamp_deprecation.__name__ = "stamp_deprecation_headers"
    return _stamp_deprecation
