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
-- `diff` column only. The grant names the column, and the trigger below
-- additionally requires the transaction-local anonymization setting and
-- rejects any change outside `diff` -- even the engine cannot rewrite
-- who did what and when. No other writer updates the audit trail (the
-- log trigger only inserts), and client roles keep no grant at all.
grant select, insert on audit.change_log to erp_engine;
grant update (diff) on audit.change_log to erp_engine;

-- Scrub guard: `audit.change_log` rows accept UPDATEs only from the
-- anonymization service (setting present) and only on the `diff`
-- column. The column grant above is the first gate; this trigger is the
-- second, so a compromised engine session without the setting still
-- cannot touch history.
create or replace function audit.reject_unsafe_change_log_update()
returns trigger language plpgsql as $$
begin
  if nullif(current_setting('app.anonymize_entity', true), '') is null then
    raise exception 'audit.change_log may only be updated by the anonymization service'
      using errcode = 'P0001',
            hint = 'Anonymization sets app.anonymize_entity transaction-locally;'
              ' nothing else updates the audit trail';
  end if;
  if (to_jsonb(old) - 'diff') is distinct from (to_jsonb(new) - 'diff') then
    raise exception 'audit.change_log updates may only rewrite the diff'
      using errcode = 'P0001',
            hint = 'Actor, action, entity and timestamps are immutable';
  end if;
  return new;
end $$;

drop trigger if exists change_log_scrub_guard on audit.change_log;
create trigger change_log_scrub_guard
  before update on audit.change_log
  for each row execute function audit.reject_unsafe_change_log_update();
revoke all on function audit.reject_unsafe_change_log_update() from public;
