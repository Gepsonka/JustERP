"""Live-server harness for streaming endpoint tests (issue #326).

``httpx.ASGITransport`` buffers the whole response body, so an SSE stream
(which never ends) hangs forever under it. These tests run the app under
uvicorn on an ephemeral port instead and read the socket incrementally,
every read guarded by a hard timeout so a stalled stream fails the test
instead of stalling the CI db job.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import uvicorn
from erp_api.main import create_app
from erp_api.realtime import hub
from erp_api.settings import ApiSettings
from erp_core.deps import RequestContext, get_request_context
from erp_worker.dispatcher import dispatch_batch
from fastapi import FastAPI


@asynccontextmanager
async def live_server(
    ctx: RequestContext | None = None,
    settings: ApiSettings | None = None,
) -> AsyncIterator[str]:
    """Serve the app on ``127.0.0.1:<ephemeral>``; yield its base URL.

    ``ctx`` (when given) stubs the bearer-token context for every request,
    exactly like the ``dependency_overrides`` the non-streaming tests use.
    """
    app: FastAPI = create_app(settings) if settings is not None else create_app()
    if ctx is not None:

        def _override() -> RequestContext:
            return ctx

        app.dependency_overrides[get_request_context] = _override
    config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning")
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    try:
        for _ in range(200):
            if server.started:
                break
            await asyncio.sleep(0.05)
        assert server.started, "uvicorn did not start"
        port = server.servers[0].sockets[0].getsockname()[1]
        # The lifespan started the shared LISTEN; wait until it is
        # attached before tests dispatch, or the NOTIFY is silently lost.
        await hub.wait_until_listening()
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, timeout=15)


async def dispatch_until_drained(
    worker: Any,
    tenant_id: Any,
    *,
    min_rows: int = 1,
    timeout: float = 15.0,  # noqa: ASYNC109 test deadline forwarded to asyncio.wait_for
) -> list[Any]:
    """Dispatch until the tenant's outbox is empty (deadline-guarded).

    FastAPI closes the request's yield dependencies after the response is
    sent, so the outbox row of an HTTP write commits a moment after the
    client sees its 200. Call this (instead of a single ``dispatch_batch``)
    after every write: it waits for at least ``min_rows`` pending rows to
    become visible, then keeps dispatching until none remain.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout

    async def _pending() -> int:
        count: Any = await worker.fetchval(
            "SELECT count(*) FROM events.outbox WHERE tenant_id = $1 AND dispatched_at IS NULL",
            tenant_id,
        )
        return int(count)

    while await _pending() < min_rows:
        if loop.time() > deadline:
            raise TimeoutError(f"no outbox rows appeared for {tenant_id} within {timeout}s")
        await asyncio.sleep(0.05)
    moved: list[Any] = []
    while True:
        moved.extend(await dispatch_batch(worker, batch_size=100, tenant_ids=[tenant_id]))
        if await _pending() == 0:
            return moved
        if loop.time() > deadline:
            raise TimeoutError(f"outbox for {tenant_id} did not drain within {timeout}s")
        await asyncio.sleep(0.05)


async def next_line(lines: AsyncIterator[str], timeout: float = 10.0) -> str:  # noqa: ASYNC109 test deadline forwarded to asyncio.wait_for
    """Next SSE line off one shared stream iterator; hard timeout."""
    return await asyncio.wait_for(lines.__anext__(), timeout=timeout)


async def next_data_payload(lines: AsyncIterator[str], timeout: float = 10.0) -> dict[str, Any]:  # noqa: ASYNC109 test deadline forwarded to asyncio.wait_for
    """Next SSE ``data:`` payload off one shared stream iterator.

    Skips heartbeat comments; the overall deadline (not per line) bounds
    the wait so a quiet stream fails the test instead of stalling CI.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        remaining = deadline - loop.time()
        if remaining <= 0:
            raise TimeoutError(f"no SSE data within {timeout}s")
        line = await asyncio.wait_for(lines.__anext__(), timeout=remaining)
        if line.startswith("data:"):
            payload: Any = json.loads(line[len("data:") :].strip())
            assert isinstance(payload, dict)
            return payload
