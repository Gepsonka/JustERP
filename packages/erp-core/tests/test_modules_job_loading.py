"""Module loading discovers ``@job``/``@scheduled``/``@on_event`` functions."""

from __future__ import annotations

import sys

import pytest
from erp_core.events import EventHandlerRegistry, on_event
from erp_core.jobs import JobRegistry, ScheduleRegistry, job, scheduled
from erp_core.modules.manifest import ModuleManifest
from erp_core.modules.registration import (
    Module,
    ModuleEntry,
    RegistrationContext,
    register_modules,
)


@job(name="billing.reconcile", queue="long")
async def reconcile(ctx: object) -> None:
    return None


@scheduled("0 2 * * *", name="billing.nightly")
async def nightly(ctx: object) -> None:
    return None


@on_event("billing.Invoice.paid")
async def on_paid(event: object, ctx: object) -> None:
    return None


class BillingModule(Module):
    name = "billing"

    def register(self, ctx: RegistrationContext) -> None:
        ctx.jobs.load(sys.modules[__name__])


def make_entry() -> dict[str, ModuleEntry]:
    return {
        "billing": ModuleEntry(
            manifest=ModuleManifest(name="billing", version="1.0.0"),
            module=BillingModule(),
        )
    }


async def test_load_discovers_jobs_schedules_and_handlers() -> None:
    jobs: JobRegistry = JobRegistry()
    schedules: ScheduleRegistry = ScheduleRegistry()
    handlers: EventHandlerRegistry = EventHandlerRegistry()

    result = await register_modules(
        make_entry(),
        job_registry=jobs,
        schedule_registry=schedules,
        event_handler_registry=handlers,
    )

    assert jobs.get("billing.reconcile")[1] is reconcile
    assert jobs.get("billing.nightly")[1] is nightly
    assert schedules.get("billing.nightly")[1] is nightly
    assert [fn for _, fn in handlers.handlers_for("billing.Invoice.paid")] == [on_paid]
    assert [(item.module, item.name) for item in result.jobs] == [
        ("billing", "billing.reconcile"),
        ("billing", "billing.nightly"),
    ]
    assert [(item.module, item.name) for item in result.scheduled] == [
        ("billing", "billing.nightly")
    ]
    assert [(item.module, item.event_type) for item in result.handlers] == [
        ("billing", "billing.Invoice.paid")
    ]


async def test_explicit_registries_are_used_and_frozen() -> None:
    jobs: JobRegistry = JobRegistry()
    schedules: ScheduleRegistry = ScheduleRegistry()
    handlers: EventHandlerRegistry = EventHandlerRegistry()

    result = await register_modules(
        make_entry(),
        job_registry=jobs,
        schedule_registry=schedules,
        event_handler_registry=handlers,
    )

    assert result.jobs_registry is jobs
    assert result.schedules is schedules
    assert result.event_handlers is handlers
    with pytest.raises(Exception, match="frozen"):
        jobs.register(reconcile.__job_spec__, reconcile)  # type: ignore[attr-defined]
