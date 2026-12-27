"""Worker startup and shutdown inside the test process.

The SDK backend comes first (issue #347), the sidecar client is closed last,
and only :func:`erp_worker.main.main` may end a process by force (issue #399).
"""

from __future__ import annotations

from collections.abc import Iterator
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest
from erp_core.jobs import get_jobs, get_schedules
from erp_core.modules.features import (
    features_for,
    get_feature_manifests,
    get_feature_registry,
    set_feature_manifests,
    set_feature_registry,
)
from erp_core.modules.registration import Module, RegistrationContext
from erp_core.services import get_service_registry, set_service_registry
from erp_worker import main, shutdown


@pytest.fixture(autouse=True)
def _registries_of_other_tests(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A start replaces or freezes the registries of the process; other suites need theirs."""
    jobs, schedules = deepcopy(get_jobs()), deepcopy(get_schedules())
    monkeypatch.setattr(main, "get_jobs", lambda: jobs)
    monkeypatch.setattr(main, "get_schedules", lambda: schedules)
    features, manifests = get_feature_registry(), get_feature_manifests()
    services = get_service_registry()
    yield
    set_feature_registry(features)
    set_feature_manifests(manifests)
    set_service_registry(services)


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


class _Shelf(Module):
    name = "probe_shelf"


class _Label(Module):
    """Hooks on the shelf module's entity and offers a service."""

    name = "probe_label"

    def register(self, ctx: RegistrationContext) -> None:
        async def check(_doc: object, _ctx: object) -> None: ...

        ctx.hooks.register("probe_shelf.Book", "validate", check)
        ctx.services.provide("probe_label.printer", SimpleNamespace(ready=True))


async def test_the_worker_starts_modules_like_the_api_does(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """With their manifests, and with features and services jobs can ask for.

    A hook on another module's entity needs the declared dependency; without
    the manifest the worker did not even start.
    """
    for name, extra in (
        ("probe_shelf", ""),
        ("probe_label", "depends: [probe_shelf]\nprovides: { features: [probe_label.print] }\n"),
    ):
        (tmp_path / name).mkdir()
        (tmp_path / name / "module.yaml").write_text(f"name: {name}\nversion: 1.0.0\n{extra}")
    monkeypatch.setenv("JUSTERP_MODULES_DIR", str(tmp_path))
    modules = {"probe_label": _Label(), "probe_shelf": _Shelf()}
    monkeypatch.setattr(main, "discover_modules", lambda: modules)
    seen: list[object] = []

    async def job(*_: object, **__: object) -> None:
        features = features_for("tenant", enabled={"probe_label", "probe_shelf"})
        seen.append(await features.available("probe_label.print"))
        seen.append(get_service_registry().get("probe_label.printer").ready)

    async def idle(*_: object, **__: object) -> None: ...

    for name in (
        "_run_meta_listener",
        "run_forever",
        "run_forever_scheduler",
        "run_forever_cleanup",
    ):
        monkeypatch.setattr(main, name, idle)
    monkeypatch.setattr(main, "run_forever_runner", job)
    await main.run()

    assert seen == [True, True]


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
        "run_forever_cleanup",
    ):
        monkeypatch.setattr(main, name, loop)
    monkeypatch.setattr(main, "close_sidecar_client", close)

    await main.run()

    assert events == ["loop"] * 5 + ["closed"]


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
    for name in (
        "_run_meta_listener",
        "run_forever_runner",
        "run_forever_scheduler",
        "run_forever_cleanup",
    ):
        monkeypatch.setattr(main, name, idle)

    with pytest.raises(ExceptionGroup, match="unhandled errors"):
        await main.run()

    assert armed == []
