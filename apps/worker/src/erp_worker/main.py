"""Worker entrypoint: outbox dispatch, job/handler running, schedule ticks."""

from __future__ import annotations

# First, so that it covers the slow imports below (issue #399).
import erp_worker.early_signals

# isort: split
import asyncio
import contextlib

from erp_core.data import Component, acting_as
from erp_core.example_secrets import warn_about_example_secrets
from erp_core.identity import close_sidecar_client
from erp_core.jobs import get_jobs, get_schedules
from erp_core.kernel.access_guards import register_kernel_guards
from erp_core.kernel.audit import register_kernel_audit
from erp_core.logs import configure_logging
from erp_core.metadata.compiler import start_meta_invalidation_listener
from erp_core.modules.discovery import discover_modules
from erp_core.modules.registration import register_modules
from erp_core.registries import module_entries, publish_registries
from erp_core.sdk.backend import engine_backend

import erp_worker.attachments  # registers the attachment cleanup schedule
import erp_worker.custom_entities  # registers the upkeep of records made in the app
import erp_worker.custom_fields  # registers the jobs of deleted custom fields
import erp_worker.ledger  # registers the ledger rebuild schedule
import erp_worker.maintenance  # registers the audit schedule
import erp_worker.sessions  # registers the job that ends sessions
import erp_worker.workflow_sla  # noqa: F401  (registers the workflow SLA schedule)
from erp_worker.database import Database
from erp_worker.dispatcher import DispatcherSettings, run_forever
from erp_worker.health import HealthSettings, answering
from erp_worker.indexes import run_forever_index_builder  # and its custom-field schedule
from erp_worker.runner import RunnerSettings, run_forever_runner
from erp_worker.scheduler import SchedulerSettings, run_forever_scheduler
from erp_worker.shutdown import Shutdown, ShutdownSettings
from erp_worker.stall import Watchdog
from erp_worker.stored_answers import run_forever_cleanup


async def _run_meta_listener() -> None:
    """Evict compiled metadata on ``meta_changed`` (same listener as the API).

    The supervisor reconnects with backoff on its own; worker shutdown
    cancels this task, which cancels the supervisor and closes its
    dedicated connection.
    """
    task = await start_meta_invalidation_listener(wait_for_database=True)
    if task is None:  # pragma: no cover - only without waiting
        return
    try:
        await task
    except asyncio.CancelledError:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        raise


async def run(shutdown: Shutdown | None = None) -> None:
    """Discover modules, freeze registries, and run every worker loop.

    The dispatcher moves outbox rows to the queue transport, the runner executes jobs
    and event handlers with retries, the scheduler fans out ``@scheduled``
    ticks, expired stored answers are deleted, and the index builder makes the
    indexes of large tables — all until SIGTERM/SIGINT, then the work in hand
    finishes within the grace period (:mod:`erp_worker.shutdown`).

    Without a ``shutdown`` of its own, the caller's process is never ended by
    force: only :func:`main` asks for that.
    """
    # Before anything slow, so a signal during startup stops the worker too.
    if shutdown is None:
        shutdown = Shutdown(ShutdownSettings().shutdown_grace_seconds)
    shutdown.install_signal_handlers()
    # Module jobs call the module SDK: resolve its backend before any loop
    # starts, so a missing or foreign backend stops the worker (issue #347).
    engine_backend()
    # The kernel access and tenancy guards (issue #360) and the audit trail
    # (issue #357), before any write.
    register_kernel_guards()
    register_kernel_audit()
    entries = module_entries(discover_modules())
    # The audit maintenance job lives in the worker (no tenant module owns
    # it): its @scheduled registration already sits in the default
    # registries, so compose the modules onto those instead of fresh ones.
    result = await register_modules(
        entries,
        job_registry=get_jobs(),
        schedule_registry=get_schedules(),
    )
    # Before the first job: it asks for other modules' features and services.
    publish_registries(result)
    dispatcher_settings = DispatcherSettings()
    runner_settings = RunnerSettings()
    scheduler_settings = SchedulerSettings()
    database = Database()
    # It ends the process, so only who owns that is watched.
    watched = (
        Watchdog(runner_settings.database_url.get_secret_value()).watching()
        if shutdown.owns_process
        else contextlib.nullcontext()
    )
    try:
        async with (
            answering(database, HealthSettings().health_port),
            asyncio.TaskGroup() as group,
        ):
            listener = group.create_task(_run_meta_listener(), name="meta-changed-listener")
            loops = [
                group.create_task(
                    run_forever(dispatcher_settings, stop_event=shutdown.stop, database=database),
                    name="outbox-dispatcher",
                ),
                group.create_task(
                    run_forever_runner(
                        runner_settings,
                        handlers=result.event_handlers,
                        jobs=result.jobs_registry,
                        stop_event=shutdown.stop,
                        watch=shutdown.watch,
                        database=database,
                    ),
                    name="job-runner",
                ),
                group.create_task(
                    run_forever_scheduler(
                        scheduler_settings,
                        schedules=result.schedules,
                        stop_event=shutdown.stop,
                        database=database,
                    ),
                    name="scheduler",
                ),
                group.create_task(
                    run_forever_index_builder(stop_event=shutdown.stop, database=database),
                    name="index-builder",
                ),
                group.create_task(
                    run_forever_cleanup(stop_event=shutdown.stop, database=database),
                    name="stored-answers-cleanup",
                ),
            ]
            with watched:
                await shutdown.drain(loops, listener=listener)
    finally:
        # Jobs ask the sign-in service through it.
        await close_sidecar_client()


def main() -> None:
    """Run the worker until it is stopped.

    The process acts as the worker component (``erp_core.data.components``):
    its own connections reach the queues, the outbox and the audit log, never
    business data; job and handler transactions switch to the engine.
    """
    configure_logging()
    warn_about_example_secrets()
    # This function owns the process, so it may end it by force (shutdown.py).
    shutdown = Shutdown(ShutdownSettings().shutdown_grace_seconds, force_exit=True)
    with acting_as(Component.WORKER):
        asyncio.run(run(shutdown))


if __name__ == "__main__":
    main()
