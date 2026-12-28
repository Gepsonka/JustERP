"""What the module adds to the worker."""

from __future__ import annotations

from copy import deepcopy

from erp_core.jobs import get_jobs, get_schedules
from erp_core.modules.manifest import ModuleManifest
from erp_core.modules.registration import ModuleEntry, register_modules
from erp_labels import module


async def test_the_worker_starts_with_the_module() -> None:
    """Composed as the worker does it, onto the registries that hold its own jobs."""
    manifest = ModuleManifest(
        name="labels", version="0.1.0", provides_features=("labels.print", "labels.end_waiting")
    )
    result = await register_modules(
        {"labels": ModuleEntry(manifest, module)},
        job_registry=deepcopy(get_jobs()),
        schedule_registry=deepcopy(get_schedules()),
    )
    assert [item.name for item in result.scheduled] == ["labels.fail_forgotten"]
    assert [item.event_type for item in result.handlers] == ["labels.print_requested"]
