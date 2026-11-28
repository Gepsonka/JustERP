-- Invoice Settings: store "no explicit base currency choice" (issue #64).
--
-- The singleton row is created lazily by the first settings read. Before
-- this migration it was born with base_currency = 'USD', which then
-- silently replaced a country pack's HUF base on existing drafts. New
-- rows now store an empty value and the effective base is resolved as
-- explicit settings > country pack > USD.
--
-- Existing rows auto-created with USD (never edited afterwards) are
-- treated as implicit. The heuristic cannot distinguish that from an
-- explicit first save of USD with no later edit: such a tenant keeps the
-- empty value and receives the pack default instead. This is documented
-- in the upgrade notes because it can change a tenant's ledger base.
set lock_timeout = '5s';

alter table invoicing.invoice_settings
  alter column base_currency set default '';

update invoicing.invoice_settings
  set base_currency = ''
  where base_currency = 'USD'
    and created_at = modified_at;

-- Manual rollback:
-- alter table invoicing.invoice_settings alter column base_currency set default 'USD';
