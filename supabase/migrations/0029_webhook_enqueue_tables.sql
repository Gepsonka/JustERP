-- Webhook engine enqueue: table rights to match the 0028 grants (issue #55).
--
-- pgmq.send runs as the caller and builds a dynamic
-- ``INSERT INTO pgmq.q_<queue> ... RETURNING``: the 0028 EXECUTE grants
-- are not enough on their own. The engine only ever enqueues delivery
-- jobs, so this grants exactly that: helper execute plus INSERT/SELECT
-- on the ``webhooks`` queue table. Reads/archives stay worker-only.
set lock_timeout = '5s';

grant execute on function pgmq.format_table_name(text, text) to erp_engine;
grant insert, select on table pgmq.q_webhooks to erp_engine;
