"""The worker resolves the module SDK backend before any loop starts (issue #347)."""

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
