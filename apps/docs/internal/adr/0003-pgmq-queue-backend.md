# ADR-0003: pgmq as the queue backend

- Date: 2026-10-30
- Status: superseded by [0008](0008-plain-postgres-queue.md)
- Deciders: framework team
- Supersedes: none
- Superseded by: [0008](0008-plain-postgres-queue.md)

## Context

[§13.1](/root/ARCHITECTURE#131-transactional-outbox) needs transactional
enqueue (the event row and the business write commit atomically) plus named
queues with priorities, retries, and DLQs (§13.3). Options were a
Postgres-native queue extension, an external broker (Redis/RabbitMQ), or
hand-rolled `SKIP LOCKED` polling tables.

## Decision

Use [pgmq](https://github.com/pgmoneta/pgmq) as the queue backend behind the
transactional outbox: one `pgmq.send` inside the business transaction, one
dispatcher that reads and fans out to handlers.

## Alternatives considered

- **Redis / RabbitMQ:** rejected — a second stateful system to run, back up,
  and keep consistent; enqueue could not share the business transaction.
- **Hand-rolled SKIP LOCKED tables:** rejected — reimplements visibility
  timeouts, DLQs, and metrics the extension already provides.

## Consequences

- Queue semantics (ordering, at-least-once delivery, retries) are pgmq's;
  handlers must be idempotent — the runtime helps via
  `events.handler_deliveries` and `events.dead_letters` (migrations 0008,
  0017), but "runs exactly once" is never promised.
- Local development and CI need the pgmq extension in Postgres (it ships
  with the Supabase stack used here).
- Swapping backends later is contained: only the dispatcher and the send
  helper know pgmq exists.

## Open questions

None; this settles the queue half of §27's "reporting engine" discussion
only insofar as events are concerned — OLAP offload is separate and still
open.
