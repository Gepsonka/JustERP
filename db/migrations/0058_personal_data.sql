-- 0058: `personal_data` field flag and the anonymization exception (issue #71).
--
-- GDPR access/anonymization support (ARCHITECTURE.md §19) needs two
-- small kernel additions; anonymization itself lives in an optional
-- module, which the kernel never imports (§9.11):
--
-- * `meta.field.personal_data` flags the fields that hold personal data.
--   The metadata sync carries it from `personal_data: true` in entity YAML
--   (default false), and the metadata compiler serves it on the compiled
--   field (`GET /api/v1/meta/{entity}`), where the anonymization service reads
--   it. Only the flag is kernel: no kernel code names any module.
-- * The lifecycle rules (kernel write hooks, `erp_core.kernel.document_guards`,
--   issue #358) honour a transaction-local `app.anonymize_entity` setting
--   as the ONLY exception to submitted/cancelled immutability: when the
--   setting equals the entity key being updated, exactly the
--   `personal_data` column/custom values — plus the engine bookkeeping the
--   write path always stamps — may change, with `docstatus` pinned. Every
--   other column (ledger amounts included) falls through to the standard
--   immutability errors. The anonymization service sets the setting after
--   checking the explicit compliance permission; no API endpoint exposes
--   `set_config`.
--
-- Forward-only. Roll back by hand: drop the column.

set lock_timeout = '5s';

-- Field flag the metadata sync and the compiler read (§19).
alter table meta.field
  add column if not exists personal_data boolean not null default false;

comment on column meta.field.personal_data is
  'GDPR flag (issue #71): the field holds personal data and is replaced by the anonymization service.';

-- The anonymization service scrubs superseded personal values out of
-- `audit.change_log` diffs (section 19): the engine needs UPDATE on the
-- `diff` column only. The grant names the column; the engine's kernel
-- before-write hook on `audit.change_log` (erp_core.kernel.audit, issue
-- #357) additionally refuses every update outside an anonymization scrub
-- and any change outside `diff`. No other writer updates the audit trail,
-- and client roles keep no grant at all.
grant select, insert on audit.change_log to erp_engine;
grant update (diff) on audit.change_log to erp_engine;
