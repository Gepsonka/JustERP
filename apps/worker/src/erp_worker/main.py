"""Worker entrypoint: outbox dispatch, job/handler running, schedule ticks."""

from __future__ import annotations

import asyncio
import contextlib

from erp_core.jobs import get_jobs, get_schedules
from erp_core.metadata.compiler import start_meta_invalidation_listener
from erp_core.modules.discovery import discover_modules
from erp_core.modules.manifest import ModuleManifest
from erp_core.modules.registration import ModuleEntry, register_modules

import erp_worker.attachments  # registers the attachment cleanup schedule
import erp_worker.indexes  # registers the custom-field index schedule
import erp_worker.ledger  # registers the ledger rebuild schedule
import erp_worker.maintenance  # registers the audit schedule
import erp_worker.workflow_sla  # noqa: F401  (registers the workflow SLA schedule)
from erp_worker.dispatcher import DispatcherSettings, run_forever
from erp_worker.runner import RunnerSettings, run_forever_runner
from erp_worker.scheduler import SchedulerSettings, run_forever_scheduler


async def _run_meta_listener() -> None:
    """Evict compiled metadata on ``meta_changed`` (same listener as the API).

    The supervisor reconnects with backoff on its own; worker shutdown
    cancels this task, which cancels the supervisor and closes its
    dedicated connection.
    """
    task = await start_meta_invalidation_listener()
    if task is None:  # pragma: no cover - no database in this environment
        return
    try:
        await task
    except asyncio.CancelledError:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        raise


async def run() -> None:
    """Discover modules, freeze registries, and run every worker loop.

    The dispatcher moves outbox rows to pgmq, the runner executes jobs
    and event handlers with retries, and the scheduler fans out
    ``@scheduled`` ticks — all until SIGTERM/SIGINT.
    """
    # Issue #253: runtime-installed module libs (<store>/*/lib) join sys.path
    # before discovery so a rolling reload picks them up without a rebuild.
    try:
        from erp_core.modules.runtime import ensure_module_store_on_sys_path

        ensure_module_store_on_sys_path()
    except Exception:
        pass
    discovered = discover_modules()
    entries = {
        name: ModuleEntry(
            manifest=ModuleManifest(name=name, version="0"),
            module=module,
        )
        for name, module in discovered.items()
    }
    # The audit maintenance job lives in the worker (no tenant module owns
    # it): its @scheduled registration already sits in the default
    # registries, so compose the modules onto those instead of fresh ones.
    result = await register_modules(
        entries,
        job_registry=get_jobs(),
        schedule_registry=get_schedules(),
    )
    dispatcher_settings = DispatcherSettings()
    runner_settings = RunnerSettings()
    scheduler_settings = SchedulerSettings()
    async with asyncio.TaskGroup() as group:
        group.create_task(_run_meta_listener(), name="meta-changed-listener")
        group.create_task(run_forever(dispatcher_settings))
        group.create_task(
            run_forever_runner(
                runner_settings,
                handlers=result.event_handlers,
                jobs=result.jobs_registry,
            )
        )
        group.create_task(run_forever_scheduler(scheduler_settings, schedules=result.schedules))


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()
