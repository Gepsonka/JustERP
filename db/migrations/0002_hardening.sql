-- Harden internal tables: engine grants only; the engine scopes rows by tenant.
-- Forward-only (never edit 0001).
set lock_timeout = '5s';



