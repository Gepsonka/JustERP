-- Tenant integrity in the schema, not in policies (issue #343).
--
-- Tenant isolation moved from row-level security into the engine, which
-- scopes every statement by tenant_id. The database still guarantees that a
-- row can never point at another tenant's row, even if application code is
-- wrong:
--   1. composite (tenant_id, <ref>) foreign keys for the kernel references
--      that had no tenant-consistency trigger yet (the role, profile and
--      share references keep their existing check triggers);
--   2. core.check_link_tenants(): a generic BEFORE INSERT/UPDATE trigger
--      for metadata link fields (plain uuid columns without a foreign key,
--      because the target may live in an optional module). It refuses a
--      link whose target row belongs to another tenant;
--   3. core.sync_link_tenant_checks(): (re)installs that trigger on every
--      entity table from the link fields in meta.entity definitions. The
--      metadata sync calls it after every module sync, so links into a
--      module installed later are covered on its install.
set lock_timeout = '5s';

-- ---------------------------------------------------------------------------
-- 1. Composite foreign keys.
-- ---------------------------------------------------------------------------
alter table core.role_profile
  add constraint uq_role_profile_tenant_id_id unique (tenant_id, id);
alter table core.module_profile
  add constraint uq_module_profile_tenant_id_id unique (tenant_id, id);

alter table core.user_role
  drop constraint fk_user_role_granted_via_profile_id,
  add constraint fk_user_role_granted_via_profile_id
    foreign key (tenant_id, granted_via_profile_id)
    references core.role_profile (tenant_id, id) on delete cascade;

alter table core.invitation
  drop constraint fk_invitation_role_profile_id,
  add constraint fk_invitation_role_profile_id
    foreign key (tenant_id, role_profile_id)
    references core.role_profile (tenant_id, id) on delete set null (role_profile_id),
  drop constraint fk_invitation_module_profile_id,
  add constraint fk_invitation_module_profile_id
    foreign key (tenant_id, module_profile_id)
    references core.module_profile (tenant_id, id) on delete set null (module_profile_id);

alter table core.tenant_asset
  drop constraint fk_tenant_asset_company_id,
  add constraint fk_tenant_asset_company_id
    foreign key (tenant_id, company_id)
    references core.company (tenant_id, id) on delete cascade;

-- ---------------------------------------------------------------------------
-- 2. Link fields: the target row, when it exists, is the same tenant's.
-- ---------------------------------------------------------------------------
-- TG_ARGV holds (column, target schema, target table) triples. A missing
-- target row is the engine's concern (link validation); a target row of
-- another tenant is never acceptable.
create or replace function core.check_link_tenants()
returns trigger language plpgsql as $$
declare
  v_row jsonb := to_jsonb(new);
  v_old jsonb := case when tg_op = 'UPDATE' then to_jsonb(old) else null end;
  v_value text;
  v_owner uuid;
  i int := 0;
begin
  while i + 2 < tg_nargs loop
    v_value := v_row ->> tg_argv[i];
    if v_value is not null
       and (v_old is null or v_value is distinct from v_old ->> tg_argv[i]) then
      execute format('select tenant_id from %I.%I where id = $1', tg_argv[i + 1], tg_argv[i + 2])
        into v_owner using v_value::uuid;
      if v_owner is not null and v_owner <> new.tenant_id then
        raise exception '%.%.% links to a row of another tenant',
          tg_table_schema, tg_table_name, tg_argv[i]
          using errcode = 'foreign_key_violation';
      end if;
    end if;
    i := i + 3;
  end loop;
  return new;
end $$;

-- ---------------------------------------------------------------------------
-- 3. Install the link check on every entity table with link fields.
-- ---------------------------------------------------------------------------
-- Idempotent: a table whose desired arguments match the installed trigger's
-- (recorded in the trigger comment) is left alone, so a re-sync takes no
-- locks. A trigger whose table lost all its link fields stays but is inert:
-- a column that no longer exists reads as NULL and is never checked.
create or replace function core.sync_link_tenant_checks()
returns integer language plpgsql as $$
declare
  r record;
  v_args text;
  v_current text;
  v_changed integer := 0;
begin
  for r in
    with links as (
      select split_part(e.table_name, '.', 1) as src_schema,
             split_part(e.table_name, '.', 2) as src_table,
             f.value ->> 'name' as col,
             split_part(t.table_name, '.', 1) as dst_schema,
             split_part(t.table_name, '.', 2) as dst_table
      from meta.entity e
      cross join lateral jsonb_array_elements(coalesce(e.definition::jsonb -> 'fields', '[]')) f
      join meta.entity t on t.key = f.value ->> 'target' and t.is_active
      where e.is_active and f.value ->> 'type' = 'link'
    )
    select l.src_schema, l.src_table,
           string_agg(format('%L, %L, %L', l.col, l.dst_schema, l.dst_table), ', '
                      order by l.col) as args
    from links l
    where to_regclass(format('%I.%I', l.src_schema, l.src_table)) is not null
      and to_regclass(format('%I.%I', l.dst_schema, l.dst_table)) is not null
      and exists (
        select 1 from information_schema.columns c
        where c.table_schema = l.src_schema and c.table_name = l.src_table
          and c.column_name = l.col)
      and exists (
        select 1 from information_schema.columns c
        where c.table_schema = l.dst_schema and c.table_name = l.dst_table
          and c.column_name = 'tenant_id')
    group by l.src_schema, l.src_table
  loop
    select obj_description(tg.oid, 'pg_trigger') into v_current
    from pg_trigger tg
    where tg.tgrelid = format('%I.%I', r.src_schema, r.src_table)::regclass
      and tg.tgname = 'link_tenant_check';
    if v_current is distinct from r.args then
      execute format('drop trigger if exists link_tenant_check on %I.%I', r.src_schema, r.src_table);
      execute format(
        'create trigger link_tenant_check before insert or update on %I.%I'
        ' for each row execute function core.check_link_tenants(%s)',
        r.src_schema, r.src_table, r.args);
      execute format('comment on trigger link_tenant_check on %I.%I is %L',
        r.src_schema, r.src_table, r.args);
      v_changed := v_changed + 1;
    end if;
  end loop;
  return v_changed;
end $$;

revoke all on function core.check_link_tenants() from public;
revoke all on function core.sync_link_tenant_checks() from public;
