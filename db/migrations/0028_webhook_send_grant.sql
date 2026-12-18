-- Webhook engine enqueue grant: MOVED to the optional `webhooks` module
-- (issue #222, ARCHITECTURE.md §9.11 strict absence).
--
-- This migration granted `queue.send` to the old engine role for webhook
-- fan-out. The webhooks module owns its queue now, and per-component
-- database roles are gone (issue #362).
-- Same one-time rewrite terms as 0027: no release yet, reset to converge.
select 1;
