-- Harden internal tables. Its grants are gone (issue #362: one application
-- role); the file stays so the migration ledger keeps its numbering.
set lock_timeout = '5s';
