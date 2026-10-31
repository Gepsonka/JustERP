-- Webhook engine enqueue grant: MOVED to the optional `webhooks` module
-- (issue #222, ARCHITECTURE.md §9.11 strict absence).
--
-- This migration granted `pgmq.send` overloads to `erp_engine` for webhook
-- fan-out. Those grants now live in `modules/webhooks/migrations/0001_init.sql`
-- (only module code enqueues from engine transactions; the kernel
-- dispatcher and runner send as the worker role via migration 0008).
-- Same one-time rewrite terms as 0027: no release yet, reset to converge.
select 1;
