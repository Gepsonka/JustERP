-- Webhook engine enqueue grant, take two (issue #55).
--
-- 0027 tried to grant pgmq.send to erp_engine but matched nothing:
-- this pgmq build reports identity arguments *with* parameter names
-- (``queue_name text, msg jsonb``), so the name-less IN list never hit.
-- Grant every send overload explicitly instead of pattern-matching.
set lock_timeout = '5s';

grant usage on schema pgmq to erp_engine;
grant execute on function pgmq.send(text, jsonb) to erp_engine;
grant execute on function pgmq.send(text, jsonb, integer) to erp_engine;
grant execute on function pgmq.send(text, jsonb, timestamp with time zone) to erp_engine;
grant execute on function pgmq.send(text, jsonb, jsonb) to erp_engine;
grant execute on function pgmq.send(text, jsonb, jsonb, integer) to erp_engine;
grant execute on function pgmq.send(text, jsonb, jsonb, timestamp with time zone) to erp_engine;
