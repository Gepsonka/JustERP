-- Version moves on every content change (issue #274, round 5).
--
-- The document `version` is the ETag and the If-Match guard (§11, §12):
-- ANY change to a document's content must bump it. Module hooks that
-- update rows with raw SQL (receipts completing orders, deliveries
-- completing orders) moved content without moving the version, so
-- conditional GETs answered 304 for changed documents and stale If-Match
-- writes could slip through. This guarantee lives in the platform so no
-- module can forget it: a BEFORE UPDATE trigger on every entity table
-- bumps `version` (and stamps `modified_at`) whenever the row's content
-- changed and the statement did not bump the version itself.
--
-- Cooperation with the existing guards:
-- * `lifecycle_immutable` (0012) and the child guard (0013-0015) allow
--   `version`/`modified_at`/`modified_by` ("bookkeeping") freely, so a
--   bump never trips them; they run on the same NEW row and judge the
--   content change exactly as before.
-- * `audit.log_change` (0003) is an AFTER trigger: it sees the bumped
--   row, and it already ignores bookkeeping-only diffs.
-- * Write, lifecycle and child-diff paths bump the version explicitly:
--   the trigger respects that and never double-bumps.
-- * Ledger entry tables are exempt (append-only, 0048): updates there
--   are rejected by `ledger_immutable` either way.
-- Forward-only (never edit earlier migrations).
set lock_timeout = '5s';

-- Bump `version` when content moved without an explicit bump (§11).
create or replace function core.bump_version_on_change()
returns trigger language plpgsql as $$
declare
  v_bookkeeping constant text[] := array['version', 'modified_at', 'modified_by'];
begin
  -- Callers that bump the version themselves own the number.
  if new.version is distinct from old.version then
    return new;
  end if;
  -- Nothing but bookkeeping moved (or nothing at all): leave the version
  -- so ETags stay stable and no-op writes never invalidate caches.
  if (to_jsonb(old) - v_bookkeeping) is distinct from (to_jsonb(new) - v_bookkeeping) then
    new.version := old.version + 1;
    new.modified_at := now();
  end if;
  return new;
end $$;

-- Entity standards with the version trigger (0024 body, plus the bump).
-- New tables carry it through `core.create_entity_table` automatically.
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

  execute format('alter table %I.%I enable row level security', p_schema, p_table);
  execute format('alter table %I.%I force row level security', p_schema, p_table);
  execute format('drop policy if exists tenant_isolation on %I.%I', p_schema, p_table);
  execute format(
    $p$create policy tenant_isolation on %I.%I
         using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
         with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)$p$,
    p_schema, p_table);

  -- Single data path (§6.4, §23): only the engine touches business tables.
  execute format('grant usage on schema %I to erp_engine', p_schema);
  execute format('grant select, insert, update, delete on %I.%I to erp_engine', p_schema, p_table);
  execute format('revoke all on %I.%I from public, anon, authenticated', p_schema, p_table);

  execute format('create index if not exists %I on %I.%I (tenant_id)', 'ix_' || p_table || '_tenant_id', p_schema, p_table);

  -- Keyset paging (§24, ADR 0006): the cursor predicate always scopes the
  -- tenant, so the index leads with tenant_id.
  execute format('create index if not exists %I on %I.%I (tenant_id, id)',
    'ix_' || p_table || '_tenant_id_id', p_schema, p_table);
  -- Default sort is modified_at desc (never null: plain desc matches).
  execute format('create index if not exists %I on %I.%I (tenant_id, modified_at desc, id)',
    'ix_' || p_table || '_tenant_id_modified', p_schema, p_table);

  execute format('drop trigger if exists audit_change on %I.%I', p_schema, p_table);
  execute format(
    'create trigger audit_change after insert or update or delete on %I.%I
       for each row execute function audit.log_change()',
    p_schema, p_table);

  -- Lifecycle guards (0012 parents, 0013 children): kept verbatim so new
  -- tables carry the same backstops as existing ones.
  if p_is_child then
    execute format('drop trigger if exists child_lifecycle_immutable on %I.%I', p_schema, p_table);
    execute format(
      'create trigger child_lifecycle_immutable before insert or update or delete on %I.%I
         for each row execute function core.enforce_child_parent_lifecycle()',
      p_schema, p_table);
  else
    execute format('drop trigger if exists lifecycle_immutable on %I.%I', p_schema, p_table);
    execute format(
      'create trigger lifecycle_immutable before update or delete on %I.%I
         for each row execute function core.enforce_lifecycle_immutable()',
      p_schema, p_table);
  end if;

  -- Version invariant (issue #274): every content change moves `version`,
  -- so ETags and If-Match stay truthful no matter which path wrote the row.
  execute format('drop trigger if exists bump_version on %I.%I', p_schema, p_table);
  execute format(
    'create trigger bump_version before update on %I.%I
       for each row execute function core.bump_version_on_change()',
    p_schema, p_table);
end;
$$;

-- Ledger entry tables stay exempt: append-only rows never legally update,
-- and `ledger_immutable` rejects the write either way.
create or replace function core.apply_ledger_standards(p_schema text, p_table text)
returns void language plpgsql as $$
begin
  -- Standard guarantees first: forced RLS, tenant isolation policy,
  -- engine grants, audit trigger, tenant access-path index.
  perform core.apply_entity_standards(p_schema, p_table, false);

  -- No version invariant on append-only tables (see above).
  execute format('drop trigger if exists bump_version on %I.%I', p_schema, p_table);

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

-- Backfill existing entity tables (fresh installs get the trigger from
-- create_entity_table via apply_entity_standards above). meta.entity rows
-- exist wherever modules are installed; tables for not-installed modules
-- do not exist yet and are covered on install. Ledger tables are skipped
-- outright: they keep only their immutability guard (no lifecycle
-- trigger, no version trigger).
do $$
declare
  r record;
  v_schema text;
  v_table text;
  v_is_ledger boolean;
begin
  for r in select table_name, is_child from meta.entity where is_active loop
    v_schema := split_part(r.table_name, '.', 1);
    v_table := split_part(r.table_name, '.', 2);
    continue when to_regclass(v_schema || '.' || v_table) is null;
    continue when not exists (
      select 1 from information_schema.columns
      where table_schema = v_schema and table_name = v_table and column_name = 'version');
    select exists (
      select 1 from pg_trigger
      where tgrelid = to_regclass(v_schema || '.' || v_table)
        and tgname = 'ledger_immutable' and not tgisinternal)
      into v_is_ledger;
    continue when v_is_ledger;
    perform core.apply_entity_standards(v_schema, v_table, r.is_child);
  end loop;
end;
$$;

-- The trigger helper must stay out of client hands.
revoke all on function core.bump_version_on_change() from public, anon, authenticated;
