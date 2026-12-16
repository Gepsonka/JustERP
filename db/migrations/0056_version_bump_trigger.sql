-- Version moves on every content change (issue #274, round 5).
--
-- The document `version` is the ETag and the If-Match guard (§11, §12):
-- ANY change to a document's content must bump it. This file used to add
-- a BEFORE UPDATE trigger for that; the rule is a kernel write hook in
-- Python now (`erp_core.kernel.document_guards`, issue #358). What stays
-- is the final definition of the entity and ledger standards.
set lock_timeout = '5s';

-- Entity standards (the 0024 body).
create or replace function core.apply_entity_standards(p_schema text, p_table text, p_is_child boolean default false)
returns void language plpgsql as $$
begin
  execute format('alter table %I.%I add column if not exists deleted_at timestamptz', p_schema, p_table);

  if p_is_child then
    execute format(
      'alter table %I.%I
         add column if not exists parent_id uuid not null,
         add column if not exists parent_field text not null,
         add column if not exists idx integer not null default 0',
      p_schema, p_table);
    execute format('create index if not exists %I on %I.%I (parent_id, parent_field, idx)',
      'ix_' || p_table || '_parent', p_schema, p_table);
  end if;

  -- Single data path (§6.4, §23): only the engine touches business tables.
  execute format('grant usage on schema %I to erp_engine', p_schema);
  execute format('grant select, insert, update, delete on %I.%I to erp_engine', p_schema, p_table);
  execute format('revoke all on %I.%I from public', p_schema, p_table);

  execute format('create index if not exists %I on %I.%I (tenant_id)', 'ix_' || p_table || '_tenant_id', p_schema, p_table);

  -- Keyset paging (§24, ADR 0006): the cursor predicate always scopes the
  -- tenant, so the index leads with tenant_id. Unique, so composite
  -- (tenant_id, <link>) foreign keys can target it (issue #343).
  execute format('create unique index if not exists %I on %I.%I (tenant_id, id)',
    'ix_' || p_table || '_tenant_id_id', p_schema, p_table);
  -- Default sort is modified_at desc (never null: plain desc matches).
  execute format('create index if not exists %I on %I.%I (tenant_id, modified_at desc, id)',
    'ix_' || p_table || '_tenant_id_modified', p_schema, p_table);

  execute format('drop trigger if exists audit_change on %I.%I', p_schema, p_table);
  execute format(
    'create trigger audit_change after insert or update or delete on %I.%I
       for each row execute function audit.log_change()',
    p_schema, p_table);
end;
$$;

-- Ledger entry tables (the 0048 body).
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
