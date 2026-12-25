"""Worker startup and shutdown: SDK backend first (issue #347), sidecar client closed last."""

from __future__ import annotations

import pytest
from erp_worker import main


async def test_unresolvable_backend_stops_the_worker_before_discovery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse() -> None:
        raise RuntimeError("erp.sdk:engine is reserved for the engine (erp-api)")

    def discover() -> None:
        pytest.fail("module discovery ran before the SDK backend was resolved")

    monkeypatch.setattr(main, "engine_backend", refuse)
    monkeypatch.setattr(main, "discover_modules", discover)

    with pytest.raises(RuntimeError, match="reserved for the engine"):
        await main.run()


async def test_the_sidecar_client_is_closed_when_the_loops_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []

    async def loop(*_: object, **__: object) -> None:
        events.append("loop")

    async def close() -> None:
        events.append("closed")

    monkeypatch.setattr(main, "discover_modules", dict)
    for name in (
        "_run_meta_listener",
        "run_forever",
        "run_forever_runner",
        "run_forever_scheduler",
    ):
        monkeypatch.setattr(main, name, loop)
    monkeypatch.setattr(main, "close_sidecar_client", close)

    await main.run()

    assert events == ["loop"] * 4 + ["closed"]
