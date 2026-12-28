"""An answer that is made after the transaction of its request has ended."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable

from fastapi import Response
from pydantic import BaseModel
from starlette.types import Receive, Scope, Send

__all__ = ["LateResponse"]

#: For the access log only, since nobody reads it: "client closed request".
_HUNG_UP = 499


class LateResponse(Response):
    """Make the answer while no database connection is held, and only as long as somebody waits.

    FastAPI closes the request's transaction before it sends a response. So the
    endpoint reads what ``make`` needs and returns this. An exception of ``make``
    becomes an error answer as usual, but can no longer undo the transaction.
    """

    def __init__(self, make: Callable[[], Awaitable[BaseModel]], *, status_code: int = 200) -> None:
        super().__init__(status_code=status_code)
        self._make = make

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Send the answer, or nothing worth reading once the caller has hung up."""
        making = asyncio.ensure_future(self._make())
        leaving = asyncio.create_task(_hang_up(receive))
        try:
            await asyncio.wait((making, leaving), return_when=asyncio.FIRST_COMPLETED)
            if making.done():
                body = making.result().model_dump_json(by_alias=True)
                response = Response(
                    body, status_code=self.status_code, media_type="application/json"
                )
            else:
                response = Response(status_code=_HUNG_UP)
        finally:
            for task in (making, leaving):
                task.cancel()
                # The outcome was read above; here only its end matters.
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
        await response(scope, receive, send)


async def _hang_up(receive: Receive) -> None:
    while (await receive())["type"] != "http.disconnect":
        pass
