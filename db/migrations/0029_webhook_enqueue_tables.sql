-- Webhook engine enqueue table rights: MOVED to the optional `webhooks`
-- module (issue #222, ARCHITECTURE.md §9.11 strict absence).
--
-- This migration granted `INSERT`/`SELECT` on `queue.q_webhooks` (plus the
-- former `validate_queue_name` helper, removed in issue #361) to
-- `erp_engine`. The table grants now live in
-- `modules/webhooks/migrations/0001_init.sql`. Same one-time rewrite
-- terms as 0027: no release yet, reset to converge.
select 1;
