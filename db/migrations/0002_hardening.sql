-- Harden internal tables: engine grants only; the engine scopes rows by tenant.
-- Forward-only (never edit 0001).
set lock_timeout = '5s';

grant select, insert on audit.change_log to erp_engine;

grant select, insert, update on events.outbox to erp_engine;

grant usage on schema core, meta, audit, events to erp_engine;
