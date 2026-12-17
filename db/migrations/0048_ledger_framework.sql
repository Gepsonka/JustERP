-- Ledger framework: append-only entry tables with reversal on cancel
-- (ARCHITECTURE.md §20, issue #46). Forward-only.
--
-- * Ledger entry tables are append-only: inserts are the only write.
--   The rule is a kernel write hook in Python
--   (`erp_core.kernel.document_guards`, issue #358) on every entity that
--   declares `ledger`. Corrections append reversal entries through
--   `erp_core.ledger.reverse_entries`, never UPDATE or DELETE.
-- * `core.apply_ledger_standards` wires a table as a ledger: standard
--   entity guarantees (engine grants, audit
--   trigger) plus the service-managed link columns
--   (`source_entity`, `source_id`, `reversal_of`, `is_reversal`). Ledger
--   rows have no docstatus lifecycle (the source document that posted
--   them does).
-- * Cached balance tables (`<table>_balance`) are ordinary entity tables
--   created by the owning module migration: the posting service and the
--   `ledger.rebuild_balances` worker job update them, so they are not
--   ledger entities. The rebuild job only ever writes balance
--   tables, never ledger rows.
set lock_timeout = '5s';

-- Wire an existing entity table as a ledger entry table (§20).
create or replace function core.apply_ledger_standards(p_schema text, p_table text)
returns void language plpgsql as $$
begin
  -- Standard guarantees first: engine grants, audit trigger, tenant access-path index.
  perform core.apply_entity_standards(p_schema, p_table, false);

  -- Service-managed posting links, read by `reverse_entries` and the
  -- rebuild job. Module migrations add the dimension and amount columns.
  execute format(
    'alter table %I.%I'
    ' add column if not exists source_entity text,'
    ' add column if not exists source_id uuid,'
    ' add column if not exists reversal_of uuid,'
    ' add column if not exists is_reversal boolean not null default false',
    p_schema, p_table);
  execute format('create index if not exists %I on %I.%I (tenant_id, source_entity, source_id)',
    'ix_' || p_table || '_source', p_schema, p_table);
  execute format('create index if not exists %I on %I.%I (tenant_id, reversal_of)',
    'ix_' || p_table || '_reversal_of', p_schema, p_table);
end $$;

-- The helper must stay out of client hands.
revoke all on function core.apply_ledger_standards(text, text) from public;
