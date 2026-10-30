"""Worker entrypoint: outbox dispatch, job/handler running, schedule ticks."""

from __future__ import annotations

import asyncio

from erp_core.modules.discovery import discover_modules
from erp_core.modules.manifest import ModuleManifest
from erp_core.modules.registration import ModuleEntry, register_modules

from erp_worker.dispatcher import DispatcherSettings, run_forever
from erp_worker.runner import RunnerSettings, run_forever_runner
from erp_worker.scheduler import SchedulerSettings, run_forever_scheduler


async def run() -> None:
    """Discover modules, freeze registries, and run every worker loop.

    The dispatcher moves outbox rows to pgmq, the runner executes jobs
    and event handlers with retries, and the scheduler fans out
    ``@scheduled`` ticks — all until SIGTERM/SIGINT.
    """
    discovered = discover_modules()
    entries = {
        name: ModuleEntry(
            manifest=ModuleManifest(name=name, version="0"),
            module=module,
        )
        for name, module in discovered.items()
    }
    result = await register_modules(entries)
    dispatcher_settings = DispatcherSettings()
    runner_settings = RunnerSettings()
    scheduler_settings = SchedulerSettings()
    async with asyncio.TaskGroup() as group:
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
