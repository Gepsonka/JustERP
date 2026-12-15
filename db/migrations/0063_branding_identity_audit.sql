-- Brand asset identity, metadata columns and redacted audit (issue #109).
--
-- 0060 created `core.tenant_asset` without a primary key, and the generic
-- `audit_change` trigger logs `to_jsonb(row)` whole: a 256 KiB logo becomes
-- ~512 KiB of hex in every audit row. This follow-up:
--   * adds `id` (PK), `byte_size` and `sha256` (computed at write time by
--     the API, so no pgcrypto call is needed in hot paths);
--   * teaches `audit.log_change()` an optional trigger-argument list of
--     keys to redact from the diff (`execute function
--     audit.log_change('data')`); all existing triggers pass no argument
--     and behave exactly as before;
--   * re-points the `core.tenant_asset` trigger at the redacted form, so
--     the audit row keeps media type, size, hash and scope but never the
--     bytes.
-- Forward-only; `if not exists` guards keep it re-runnable.
set lock_timeout = '5s';

alter table core.tenant_asset add column if not exists id uuid not null default core.uuid_v7();

do $$
begin
  if not exists (select 1 from pg_constraint where conname = 'pk_tenant_asset') then
    alter table core.tenant_asset add constraint pk_tenant_asset primary key (id);
  end if;
end $$;

alter table core.tenant_asset
  add column if not exists byte_size integer not null default 0;
alter table core.tenant_asset
  add column if not exists sha256 text not null default '';

-- Backfill from the stored bytes (empty on a fresh install).
update core.tenant_asset
  set byte_size = length(data),
      sha256 = encode(extensions.digest(data, 'sha256'), 'hex')
  where byte_size = 0;

do $$
begin
  if not exists (select 1 from pg_constraint where conname = 'ck_tenant_asset_size') then
    alter table core.tenant_asset
      add constraint ck_tenant_asset_size check (byte_size > 0 and byte_size <= 262144);
  end if;
  if not exists (select 1 from pg_constraint where conname = 'ck_tenant_asset_sha256') then
    alter table core.tenant_asset
      add constraint ck_tenant_asset_sha256 check (sha256 ~ '^[0-9a-f]{64}$');
  end if;
end $$;

-- Teach the shared audit trigger to redact named keys. No-argument calls
-- (every existing trigger) behave exactly as before.
create or replace function audit.log_change()
returns trigger language plpgsql as $$
declare
  v_old jsonb := case when tg_op in ('UPDATE', 'DELETE') then to_jsonb(old) end;
  v_new jsonb := case when tg_op in ('INSERT', 'UPDATE') then to_jsonb(new) end;
  v_diff jsonb;
  v_tenant uuid;
begin
  if tg_op = 'UPDATE' then
    select coalesce(jsonb_object_agg(n.key, jsonb_build_object('old', v_old -> n.key, 'new', n.value)), '{}')
      into v_diff
      from jsonb_each(v_new) n
     where n.key not in ('modified_at', 'modified_by', 'version')
       and (v_old -> n.key) is distinct from n.value;
    -- Redact binary/large columns named as trigger arguments (issue #109):
    -- `execute function audit.log_change('data')` drops the key from the
    -- diff but keeps the row's other columns for forensics. Calls without
    -- arguments behave exactly as before.
    if tg_nargs > 0 then
      v_diff := v_diff - tg_argv;
    end if;
    if v_diff = '{}' then
      return new;
    end if;
  else
    v_diff := coalesce(v_new, v_old);
    if tg_nargs > 0 then
      v_diff := v_diff - tg_argv;
    end if;
  end if;

  -- Tenant-scoped rows carry their own tenant; global catalog rows
  -- (meta.permission, meta.record_rule) borrow the acting tenant so the
  -- forced tenant_isolation policy still holds. Outside any tenant context
  -- (module sync) there is nothing attributable: skip instead of breaking
  -- the write.
  v_tenant := (coalesce(v_new, v_old) ->> 'tenant_id')::uuid;
  if v_tenant is null then
    v_tenant := nullif(current_setting('app.tenant_id', true), '')::uuid;
  end if;
  if v_tenant is null then
    return coalesce(new, old);
  end if;

  -- Rows without a single id column (core.user_role's composite key) keep
  -- a NULL document_id rather than failing the insert.
  insert into audit.change_log (tenant_id, entity, document_id, action, diff, actor)
  values (
    v_tenant,
    tg_table_schema || '.' || tg_table_name,
    (coalesce(v_new, v_old) ->> 'id')::uuid,
    lower(tg_op),
    v_diff,
    nullif(current_setting('app.user_id', true), '')::uuid
  );
  return coalesce(new, old);
end $$;

drop trigger if exists audit_change on core.tenant_asset;
create trigger audit_change after insert or update or delete on core.tenant_asset
  for each row execute function audit.log_change('data');

-- Manual rollback: drop the trigger, restore the unredacted form
-- (`execute function audit.log_change()`), drop the added columns and
-- the primary key.
