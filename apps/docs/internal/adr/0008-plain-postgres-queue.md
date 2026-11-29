# ADR-0008: plain-Postgres queue transport

- Date: 2026-11-29
- Status: accepted
- Deciders: framework team
- Supersedes: [0003](0003-pgmq-queue-backend.md)
- Superseded by: none

## Context

[§13.1](/root/ARCHITECTURE#131-transactional-outbox) needs transactional
enqueue (the event row and the business write commit atomically) plus named
queues with priorities, retries, and DLQs (§13.3). [ADR-0003](0003-pgmq-queue-backend.md)
chose the pgmq extension for this, but epic #329 moves the platform from
Supabase to plain Postgres: pgmq ships with the Supabase Postgres image
and is missing from plain `postgres:17` and most managed Postgres
services, so the platform needs no extension beyond `pgcrypto`.

## Decision

Replace pgmq with a small queue written in plain SQL in the platform
migrations (issue #325): a `queue` schema holding one message/archive
table pair per queue (`queue.q_<name>`, `queue.a_<name>`), a `queue.queues`
registry, and `queue.create/send/read/archive/delete/pop` functions with
the same at-least-once, visibility-timeout and archive-first semantics the
worker relied on.

- One table pair per queue (not one table keyed by queue name): per-queue
  tables keep the grants exactly as narrow as before — table privileges
  alone restrict `erp_engine` to the queues it sends to, with no RLS and
  no in-function role checks — and keep raw-table queries in tests and
  tooling nearly identical.
- Column names (`msg_id`, `read_ct`, `enqueued_at`, `vt`, `message`) stay
  pgmq's, so the worker change is mostly renames.
- Visibility leases use wall-clock time (`clock_timestamp()`), not
  transaction-start time (`now()`), so a lease expires even inside a long
  transaction and redelivery never depends on transaction boundaries.
- `validate_queue_name` is the only `SECURITY DEFINER` function (it only
  reads the registry); everything else runs as the caller, preserving the
  table-grant enforcement. `pop` and `create` stay owner-only.

## Alternatives considered

- **Single table keyed by queue name:** rejected — restricting the engine
  to its queues would need RLS or in-function role checks instead of plain
  table privileges, and the tenant-isolation suite would need an allowlist
  entry for a non-tenant table.
- **Keep pgmq, install the extension ourselves:** rejected — self-hosting
  an extension still leaves managed Postgres services (no extension
  installs) behind, which defeats the epic's portability goal.
- **External broker (Redis/RabbitMQ):** rejected — same as in 0003: a
  second stateful system to run and keep consistent, and enqueue could not
  share the business transaction.

## Consequences

- Handlers stay idempotent via `events.handler_deliveries` and
  `events.dead_letters` (migrations 0008, 0017); "runs exactly once" is
  still never promised.
- Engine enqueue grants changed shape along with the function names:
  `erp_engine` holds EXECUTE on `queue.send`/`validate_queue_name` plus
  INSERT and a column-scoped SELECT on just `msg_id` of `q_default` /
  `q_webhooks` — enough for `insert ... returning msg_id`, never enough
  to read queued payloads. The grants still live in the notifications /
  webhooks module migrations.
- pgTAP `007_queues_and_worker_test.sql` covers the grant matrix and
  `053_queue_functions_test.sql` covers send/read/vt/archive and
  crash-replay; two-session concurrency lives in
  `apps/worker/tests/test_queue_transport.py`.
- Swapping backends later is still contained behind the `queue.*` API:
  its users are the dispatcher and runner, the engine send helpers
  (`erp_notifications/queue.py`, `erp_webhooks/delivery.py`), both
  module migrations, and the pgTAP/Python suites.

## Open questions

None.
