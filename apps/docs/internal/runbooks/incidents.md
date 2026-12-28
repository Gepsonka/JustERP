---
title: "Runbook: incidents"
sidebar_position: 1
---

# Runbook: incident basics

JustERP has three moving parts — the API, the worker, and the database.
Figure out which one is sick before touching anything: most "data is wrong"
reports are permission or tenant-context problems, not outages.

## Where the logs are

API and worker log to stdout of their own processes. Locally (`erp dev`)
that is your terminal with prefixed lines (`api | …`, `worker | …`); in
production it is whatever collects stdout from the API and worker
deployments. Structured [§13](/root/ARCHITECTURE#13-events-jobs-and-integrations)
event history lives in the database itself (below), so start there when the
question is "what happened to this document" rather than "is the system up".

## Is it the API?

`GET /health` answers without authentication. If it fails, the API process
is down or unreachable — restart it (`erp dev` locally; redeploy/restart the
API deployment in production) and check its logs for startup errors
(missing env, database unreachable). If `/health` answers but requests fail:

- `/health` itself answers 503 `the internal listener has stopped`: nobody can
  sign in or renew a token. The log line `the engine-internal listener has
stopped` has the cause. Restart the API.
- 403 with the code `tenant_suspended`: somebody ran
  [`erp tenant suspend`](tenants.md#suspend-and-reopen).
- 401/403 on every call: the caller's JWT or its tenant claim is
  wrong, not the data. Check the token hook and
  [§15](/root/ARCHITECTURE#15-authentication-and-permissions) first.
- 503 with the code `sign_in_unavailable`: the API can't get the signing keys.
  Check the sign-in service (`auth`) and `JWT_JWKS_URL`.
- 500s mentioning `MigrationChecksumError`: a module migration file changed
  after applying — follow the [migrations runbook](migrations.md), do not
  restart-loop the API.

## Is it the worker?

The worker dispatches `events.outbox` rows, runs `@on_event` handlers and
`@job` payloads through the queue transport (`default`, `long`, `events`,
`webhooks`), and writes failures to `events.dead_letters`. Triage with SQL
(on `DATABASE_URL`; filter by `tenant_id` when you look at one tenant):

```sql
-- Pending dispatch: dispatched_at null means "not yet picked up".
select count(*) from events.outbox where dispatched_at is null;
-- Dead letters: queue, handler, attempts, last_error, failed_at.
select queue, handler, attempts, left(last_error, 200), failed_at
  from events.dead_letters order by failed_at desc limit 20;
-- Handler progress: finished_at null means "started, not finished".
select handler, attempts, first_seen_at, finished_at
  from events.handler_deliveries order by first_seen_at desc limit 20;
```

- A print stays `queued`: see what runs and who waits on `long`. One job of each
  name runs per tenant, and a dead worker's jobs count until `vt` has passed.

  ```sql
  select message->>'tenant_id' as tenant, message->>'handler' as handler,
         read_ct > 0 and vt > now() as running, count(*), min(enqueued_at)
    from queue.q_long group by 1, 2, 3 order by 3 desc, 5;
  ```

- Outbox growing, no dead letters: the dispatcher is not running or cannot
  reach the database. Restart the worker (`erp dev` locally; restart the
  worker deployment in production) and check that the `outbox_events` wake-ups arrive
  (`LISTEN outbox_events` in `psql`; the engine publishes one after each
  committed transaction that wrote outbox rows, `erp_core.outbox.publish_outbox`).
  The dispatcher also polls, so missing wake-ups only delay delivery.
- Dead letters growing with the same `last_error`: the handler is broken or
  its downstream is down — fix the cause, not the row. Retrying a poison
  message without a fix just writes another dead letter.
- `emptied_at` set, or a `last_error` that says "removed together with the values of
  the record": an anonymization took the content. The row still says which event and
  handler it was.
- `finished_at` null for a long time on one handler: a stuck job holding its
  attempt. Old leaders stop re-enqueuing ticks already recorded in
  `events.schedule_state`; a new leader takes over via `pg_advisory_lock`,
  so a stuck scheduler resolves by restart.

### Expired answers of repeatable requests

A loop of the worker (`erp_worker.stored_answers`) deletes expired rows of
`core.idempotency_key` every 10 minutes, 500 at a time, for all tenants, also
suspended ones. This must stay near zero:

```sql
select count(*) from core.idempotency_key where expires_at < now() - interval '1 hour';
```

If it grows, look for `deleting expired answers failed` in the worker's log. The
rows are copies of records and may hold personal data. How an anonymization finds
them is described in `erp_core.kernel.stored_answers`.

### Stopping and restarting the worker

`SIGTERM` or `SIGINT` (a deploy, `docker stop`, Ctrl+C) stops the worker
cleanly and it exits 0 (`erp_worker.shutdown`):

1. One stop event, created in `erp_worker.main.run()`, reaches the dispatcher,
   the runner and the scheduler. No new queue claim, message, schedule tick or
   outbox batch is started. The metadata listener is cancelled.
2. Work in hand has `WORKER_SHUTDOWN_GRACE_SECONDS` (default 5) to finish.
3. What still runs then is cancelled: its transaction rolls back, and the
   message is neither archived, dead-lettered nor counted as an attempt. It is
   retried once its lease (`WORKER_VISIBILITY_TIMEOUT_SECONDS`, default 60)
   runs out. Messages claimed in the same batch but not yet started are
   released (`erp_core.queue.release`) as soon as the job in hand has ended,
   with no attempt counted.
4. A second signal cancels at once.
5. A thread (`asyncio.to_thread`) or a handler that swallows the cancellation
   cannot be stopped, so the process ends itself 3 seconds after the grace
   period (or after the second signal). Behind a handler that keeps running
   nothing is released, so the rest of its batch waits for the lease. Behind
   a job stuck in a thread the rest is released, since the job itself ends
   when cancelled; only the thread forces the exit.

The log says which case you hit: `shutdown grace period over; cancelling
job-runner` for work cut off, `shutdown did not finish in time` for a forced
exit. A job cut off runs again from the start, so anything it did outside its
transaction (mail, HTTP calls) can happen twice. A handler that blocks the
event loop with synchronous work also blocks the shutdown, and only the
orchestrator's `SIGKILL` ends it.

A `SIGTERM` that arrives while the worker, as PID 1 of its container, is still
importing ends it at once with `SIGTERM received while starting`
(`erp_worker.early_signals`); only the interpreter's own start is uncovered.

A `CancelledError` that the worker did not ask for is not a shutdown: from a
handler it is a failed attempt, retried and dead-lettered like any other error
(`last_error` begins with `CancelledError`), and the queue keeps being
consumed. Each handler runs in a task of its own, so one that cancels "the
current task" only fails itself.

A loop that crashes takes the whole worker down with a non-zero exit code. It
is logged as `<task> crashed` at once, and the process is gone within 3
seconds even if a handler ignores the cancellation.

### The worker without the database

Every loop waits by itself (`erp_worker.database`). The log says once that the
database is away, once for each further kind of reason (`still away`), and once that
it is back. A loop tries again after 1, 2, 4, 8, 16
and then every 30 seconds. `GET /ready` on `WORKER_HEALTH_PORT` answers 503
meanwhile, `GET /health` 200; the log says `/ready answers 503:` once, with each
loop that has no database and why. Nothing needs a restart. "Too many clients", a
server that is starting, one that only reads (after a failover) and a refused
password count as away too, so look at the reason in the log.

- A job whose connection broke has not failed. Its message cannot be handed back
  without a database, so it waits for the end of its lease, at most
  `WORKER_VISIBILITY_TIMEOUT_SECONDS`.
- From the tenth claim without an outcome on, a lost connection counts as a failed
  attempt. Otherwise a job that breaks its connection itself, for example because
  Postgres crashes on its query, would run for ever. The message of the next
  attempt keeps the number (`claims`), so that one counts at once.
- When the network breaks silently, nobody learns of it: the worker cuts a
  connection that has not answered within the time limit of its step. A job may
  reach its own timeout before that, and this counts as a failed attempt.

### The worker ended itself

`the worker has not answered for … and ends` comes from the watchdog
(`erp_worker.stall`): a job did synchronous work, or waited without `await`, for
five minutes. The lines after it name the job and where it was. The attempt is
counted, the process exits 1, and the container starts again; the job runs again
until its attempts are used up. Fix the job: move the work to a child process or
to `asyncio.to_thread`. If the job holds Python's interpreter lock, for example
in a C library, only a traceback on stderr after seven and a half minutes of
computing tells, the signal `SIGVTALRM` ends the process, and the attempt is not
counted. A worker that was paused, with its container or its machine, goes on.

A worker that hangs in a C library without computing, for example in a deadlock, can't
end itself: `/health` and `/ready` stop answering and the log stays silent. In
Kubernetes the livenessProbe restarts it after ten minutes. With Compose the container
turns `unhealthy`, but nothing restarts it: do it yourself (`docker compose restart
worker`), and alert on the state of the container.

### Jobs that run twice, hang or fail to stop

- `message … went to another worker; skipping`: normal after a slow batch. The
  lease of a waiting message ran out and another worker took it.
- `message … was claimed by another worker while its handler runs here`: the
  lease could not be renewed in time, because a handler blocked the event loop
  or the database was away. The job may run twice.
- `lost a queue connection (…); opening another`: harmless once. The worker
  repeats the step on a new connection and keeps its lease.
- `could not write the outcome of message … ; trying again`: the database is
  away. The worker repeats this until it is back, also after the lease, because
  the job's work is saved. See [without the database](#the-worker-without-the-database).
- `message … is finished or claimed by another worker; its failure here is not
counted`: the lease was lost and this run then failed. The other worker's
  outcome stands. A run that succeeds is archived even then.
- `no worker takes the work of these queues: … Add them to WORKER_QUEUES`: work
  has waited there for a minute and nobody took any. Each worker looks once, a
  minute after its start (`erp_worker.unserved`). Add the queue to a worker's
  `WORKER_QUEUES`, or leave the variable out to serve all queues. In the Helm
  chart, `workerPools` needs a pool for it.
- `message … was not started: no database connection within 30s`: every
  connection of the worker's pool is in use. The message goes back to the queue
  without counting as an attempt. Look for jobs that hold transactions for long,
  add workers, or raise `WORKER_POOL_MAX_SIZE`.
- `… ignored the cancellation at its timeout and is still running`: the queue
  goes on, but the handler stays in memory until it ends by itself (the log then
  says that it `has ended`) or the worker restarts. Its database connections are
  closed and it gets no new ones, so nothing it does there later is saved; each
  call it still makes on them waits a second and fails. Fix
  the handler: each attempt can leave another one behind. When the worker stops,
  the process ends 3 seconds after its other work, handler or not.
- A thread (`asyncio.to_thread`) that outlives its job's timeout is not
  reported: the job ends, the thread goes on. Once all threads of the worker
  are taken, every job that needs one waits until its own timeout.

### Logs

The API and the worker log to stderr at `LOG_LEVEL` (default `INFO`,
`erp_core.logs`), as `LEVEL: logger: message`. Uvicorn's server and request
lines keep their own format and level (`--log-level`); the request lines show
the path without its query string. HTTP, AWS and upload libraries are held at
`WARNING`, because their lower levels print request URLs, signed headers or
content. A program that sets up the root logger first keeps its own setup,
without the cleaning below.

Row values that a database error quotes read `[left out]`, in logs, dead letters
and platform jobs alike (`erp_core.error_text`, whose docstring lists what it
cannot recognise). The SQLSTATE, the constraint or column, the type or argument
number and the traceback are kept; Postgres's own server log has the rest.

`cannot get the signing keys, requests may be answered with 503` is logged once
a minute while the API cannot reach the sign-in service (`JWT_JWKS_URL`). Known
keys stay in use for up to an hour
([when the sign-in service is away](/deployment/self-hosting#when-the-sign-in-service-is-away)).

## Is it the database?

- Every query failing, API and worker both down: Postgres or the pooler is
  unreachable. Check the database locally (`docker compose ps db`, then
  `erp db status` **(not run here)**); never reset or drop the shared local
  database to "fix" it.
- One tenant affected, others fine: tenant data or context problem, not an
  outage. Confirm with `erp tenant show demo`, then check the tenant's enabled
  modules. A `TenantScopeError` in the logs means a query the tenant SQL
  guard could not prove ([tenant isolation](../tenant-isolation.md)).
- Writes blocked after a migration: check for a migration that took a strong
  lock (new `NOT NULL`, rewrites) in violation of expand/contract — fix
  forward with a new migration per the [migrations runbook](migrations.md).

## After the incident

Record what broke and what fixed it in the relevant runbook (this folder) or
as a correction to an ADR (`docs/adr/`). If the fix needs a schema, metadata,
or code change, it goes through the normal contributor flow — tests first,
never a hot edit on a shared database.
