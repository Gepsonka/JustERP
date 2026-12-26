"""Heavy previews of one tenant do not stop the work of another (issue #477)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
import pytest_asyncio
from erp_core.child_process import live_children
from erp_core.db import get_pool
from erp_printing import api
from printing_helpers import API, CUSTOMER, Shop, app_for, close_shop, open_shop

pytestmark = pytest.mark.db

#: Runs into the time limit on every machine.
ENDLESS = "{% for i in range(1000) %}" * 4 + "{% endfor %}" * 4
SAMPLE = {"entity": CUSTOMER, "sample": True}


@pytest_asyncio.fixture
async def neighbour(shop: Shop) -> AsyncIterator[Shop]:
    """Another tenant of the same installation."""
    opened = await open_shop(shop.db)
    try:
        yield opened
    finally:
        await close_shop(opened)


async def _a_child_runs() -> None:
    async with asyncio.timeout(60):
        while not live_children:  # noqa: ASYNC110 -- a set tells nobody
            await asyncio.sleep(0.01)


def _preview(shop: Shop, format_id: str, *, status: int) -> asyncio.Task[Any]:
    path = f"{API}/formats/{format_id}/preview"
    return asyncio.create_task(shop.call(shop.admin, "POST", path, status=status, json=SAMPLE))


async def test_heavy_previews_of_a_tenant_keep_no_other_tenant_waiting(
    shop: Shop, neighbour: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    # They end when this test says so, not by the clock.
    monkeypatch.setattr(api, "render_format_page", _patient(api.render_format_page))
    heavy = await shop.format("Heavy", template=ENDLESS)
    small = await neighbour.format("Small")
    # One of them works, the others wait for their own tenant.
    previews = [_preview(shop, heavy["id"], status=200) for _ in range(6)]
    try:
        await _a_child_runs()
        for title in ("First", "Second"):
            shown = await _preview(neighbour, small["id"], status=200)
            assert "<body>" in shown["html"]
            changed = {"title": title, "template": f"<b>{title}</b>"}
            path = f"{API}/formats/{small['id']}"
            await neighbour.call(neighbour.admin, "PATCH", path, status=200, json=changed)
        assert live_children, "the heavy preview ended before the other tenant was done"
        assert len(live_children) == 1
    finally:
        for preview in previews:
            preview.cancel()
        await asyncio.gather(*previews, return_exceptions=True)
    assert not live_children


def _patient(render: Any) -> Any:
    async def rendered(format_row: Any, context: Any, *, caller: Any) -> str:
        page: str = await render(format_row, context, caller=caller, timeout=600)
        return page

    return rendered


async def test_a_preview_holds_no_database_connection(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A few slow previews would otherwise take the whole pool."""
    made, customer = await shop.format(), await shop.customer()
    render = api.render_format_page
    busy: list[int] = []

    async def _counted(*args: Any, **values: Any) -> str:
        pool = await get_pool()
        busy.append(pool.get_size() - pool.get_idle_size())
        return await render(*args, **values)

    monkeypatch.setattr(api, "render_format_page", _counted)
    await _preview(shop, made["id"], status=200)
    path, body = f"{API}/formats/{made['id']}/html", {"document_id": customer["id"]}
    body["entity"] = CUSTOMER
    await shop.call(shop.admin, "POST", path, status=200, json=body)
    assert busy == [0, 0]


async def test_a_preview_nobody_waits_for_is_stopped(shop: Shop) -> None:
    """The editor asks again at every pause in typing, and drops the request before."""
    heavy = await shop.format("Heavy", template=ENDLESS)
    hung_up = asyncio.Event()
    asked = [{"type": "http.request", "body": json.dumps(SAMPLE).encode(), "more_body": False}]
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        if asked:
            return asked.pop()
        await hung_up.wait()
        return {"type": "http.disconnect"}

    async def send(message: Any) -> None:
        sent.append(message)

    path = f"{API}/formats/{heavy['id']}/preview"
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [(b"content-type", b"application/json"), (b"host", b"test")],
        "client": ("127.0.0.1", 1),
        "server": ("test", 80),
    }
    request = asyncio.create_task(app_for(shop.admin)(scope, receive, send))  # type: ignore[arg-type]
    await _a_child_runs()
    hung_up.set()
    await request
    assert not live_children
    # Not the 400 of a preview that ran into its time limit.
    assert sent[0]["status"] == 499
