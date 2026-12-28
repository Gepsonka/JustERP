"""``repeat_safe`` refuses an answer with a record that nobody would check (issue #421)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from erp_core.sdk import http

ORDER = {"id": "o-1", "name": "SO-1", "lines": [{"id": "l-1"}]}
INVOICE = {"id": "i-1", "name": "INV-1"}


class _Backend:
    """Runs the route and keeps its answer, as the API does for a request with a key."""

    async def run_once(self, *_: Any, run: Any, stored: Any, records: Any) -> Any:
        assert records
        return stored(await run())


async def _stored(
    monkeypatch: pytest.MonkeyPatch, records: str | dict[str, str], answer: dict[str, Any]
) -> Any:
    monkeypatch.setattr(http, "engine_backend", _Backend)
    monkeypatch.setattr("erp_core.sdk.http.EngineHandle.for_request", lambda *_: None)

    @http.repeat_safe(records)
    async def make() -> dict[str, Any]:
        return answer

    route: Any = make
    request = SimpleNamespace(path_params={}, scope={"route": SimpleNamespace(status_code=201)})
    return await route(
        repeat_request=request,
        repeat_ctx=None,
        repeat_tx=None,
        repeat_registries=None,
        idempotency_key="key",
    )


BOTH = {"order": "sales.Order", "invoice": "invoicing.Invoice"}


@pytest.mark.parametrize(
    ("records", "answer"),
    [
        ("sales.Order", ORDER),
        (BOTH, {"order": ORDER, "invoice": INVOICE}),
        (BOTH, {"order": ORDER, "invoice": None}),
        ({"order": "sales.Order"}, {"order": ORDER, "created": True, "warnings": ["late"]}),
    ],
)
async def test_an_answer_with_the_named_records_is_kept(
    monkeypatch: pytest.MonkeyPatch, records: str | dict[str, str], answer: dict[str, Any]
) -> None:
    assert await _stored(monkeypatch, records, answer) == (201, answer)


@pytest.mark.parametrize(
    ("records", "answer"),
    [
        pytest.param({"order": "sales.Order"}, {"order": ORDER, "invoice": INVOICE}, id="unnamed"),
        pytest.param(BOTH, {"order": ORDER}, id="a name without a record"),
        pytest.param({"order": "sales.Order"}, {**INVOICE, "order": ORDER}, id="itself"),
        pytest.param(
            {"order": "sales.Order"}, {"order": ORDER, "invoices": [INVOICE]}, id="in a list"
        ),
        pytest.param(BOTH, {"order": ORDER, "invoice": [INVOICE]}, id="named, but a list"),
    ],
)
async def test_an_answer_with_a_record_nobody_checks_is_refused(
    monkeypatch: pytest.MonkeyPatch, records: dict[str, str], answer: dict[str, Any]
) -> None:
    with pytest.raises(TypeError, match="repeat_safe names"):
        await _stored(monkeypatch, records, answer)
