"""Worker startup and shutdown inside the test process.

The SDK backend comes first (issue #347), the sidecar client is closed last,
and only :func:`erp_worker.main.main` may end a process by force (issue #399).
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from erp_worker import main, shutdown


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


async def test_run_never_arms_a_forced_exit_of_its_callers_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A crashing loop arms one in the worker process; in a test it would kill pytest."""
    armed: list[float] = []

    class Timer:
        daemon = False

        def __init__(self, seconds: float, _function: object) -> None:
            armed.append(seconds)

        def start(self) -> None:
            pass

        def cancel(self) -> None:
            pass

    async def crash(*_: object, **__: object) -> None:
        raise RuntimeError("loop broke")

    async def idle(*_: object, **__: object) -> None:
        return

    monkeypatch.setattr(shutdown, "threading", SimpleNamespace(Timer=Timer))
    monkeypatch.setattr(main, "discover_modules", dict)
    monkeypatch.setattr(main, "run_forever", crash)
    for name in ("_run_meta_listener", "run_forever_runner", "run_forever_scheduler"):
        monkeypatch.setattr(main, name, idle)

    with pytest.raises(ExceptionGroup, match="unhandled errors"):
        await main.run()

    assert armed == []
