-- Ledger framework: append-only entry tables with reversal on cancel
-- (ARCHITECTURE.md §20, issue #46). Forward-only.
--
-- * `core.enforce_ledger_immutable()` is a BEFORE UPDATE OR DELETE
--   trigger on every ledger entry table: inserts are the only write.
--   UPDATE and DELETE raise for every role, including `erp_engine` and
--   the table owner (triggers fire regardless of role). Corrections
--   append reversal entries through `erp_core.ledger.reverse_entries`,
--   never UPDATE or DELETE.
-- * `core.apply_ledger_standards` wires a table as a ledger: standard
--   entity guarantees (forced RLS, tenant isolation, engine grants, audit
--   trigger) plus the service-managed link columns
--   (`source_entity`, `source_id`, `reversal_of`, `is_reversal`) and the
--   ledger immutability trigger. The lifecycle trigger is dropped:
--   ledger rows have no docstatus lifecycle (the source document that
--   posted them does).
-- * Cached balance tables (`<table>_balance`) are ordinary entity tables
--   created by the owning module migration: the posting service and the
--   `ledger.rebuild_balances` worker job update them, so they must NOT
--   carry the ledger trigger. The rebuild job only ever writes balance
--   tables, never ledger rows.
set lock_timeout = '5s';

-- Immutability guard for ledger entry tables. Runs as the caller (the
-- engine): it needs no catalog access, so no SECURITY DEFINER is needed.
create or replace function core.enforce_ledger_immutable()
returns trigger language plpgsql as $$
begin
  if tg_op = 'UPDATE' then
    raise exception 'Cannot update %.% ledger entries: ledger tables are append-only',
      tg_table_schema, tg_table_name
      using errcode = 'P0001', hint = 'Append a reversal entry instead of changing rows';
  end if;
  if tg_op = 'DELETE' then
    raise exception 'Cannot delete from %.% ledger entries: ledger tables are append-only',
      tg_table_schema, tg_table_name
      using errcode = 'P0001', hint = 'Append a reversal entry instead of removing rows';
  end if;
  return new;
end $$;

-- Wire an existing entity table as a ledger entry table (§20).
create or replace function core.apply_ledger_standards(p_schema text, p_table text)
returns void language plpgsql as $$
begin
  -- Standard guarantees first: forced RLS, tenant isolation policy,
  -- engine grants, audit trigger, tenant access-path index.
  perform core.apply_entity_standards(p_schema, p_table, false);

  -- Ledger rows have no draft/submitted/cancelled lifecycle.
  execute format('drop trigger if exists lifecycle_immutable on %I.%I', p_schema, p_table);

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

  execute format('drop trigger if exists ledger_immutable on %I.%I', p_schema, p_table);
  execute format(
    'create trigger ledger_immutable before update or delete on %I.%I
       for each row execute function core.enforce_ledger_immutable()',
    p_schema, p_table);
end $$;

-- The guard must stay out of client hands.
revoke all on function core.enforce_ledger_immutable() from public, anon, authenticated;
revoke all on function core.apply_ledger_standards(text, text) from public, anon, authenticated;
