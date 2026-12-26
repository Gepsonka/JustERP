-- HAND-WRITTEN: only the application role reaches this database (ADR 0012).
--
-- The role that runs the migrations owns everything. Postgres gives PUBLIC no
-- table rights by itself, but a server's own default privileges may, and it
-- does let every login connect.
SET LOCAL lock_timeout = '5s';

REVOKE ALL ON SCHEMA core, meta, events, queue, audit FROM public;
REVOKE ALL ON ALL TABLES IN SCHEMA core, meta, events, queue, audit FROM public;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA core, meta, events, queue, audit FROM public;

-- Queues are created while the system runs (erp_core.queue.create_queue).
ALTER DEFAULT PRIVILEGES IN SCHEMA queue REVOKE ALL ON TABLES FROM public;
ALTER DEFAULT PRIVILEGES IN SCHEMA queue REVOKE ALL ON SEQUENCES FROM public;

-- The sign-in service logs in as `erp_auth` and must reach its own database
-- only. Postgres grants CONNECT to PUBLIC on every new database, so without
-- this `erp_auth`, or any other login on the server, could open a session here.
DO $$
BEGIN
  EXECUTE format('REVOKE CONNECT ON DATABASE %I FROM PUBLIC', current_database());
  EXECUTE format('GRANT CONNECT ON DATABASE %I TO %I', current_database(), current_user);
END $$;
