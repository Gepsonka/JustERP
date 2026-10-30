-- Supabase Custom Access Token Hook: tenant_id + roles/scopes claims (ARCHITECTURE.md §15.1).
-- Forward-only (never edit 0001–0004).
--
-- The hook is the one place claims are added: tenant_id, principal_type
-- ("user" or "service"), roles (role names in the active tenant) for people
-- or scopes for service accounts, and platform_admin (true only for users in
-- core.platform_admin). People resolve their effective tenant from
-- core.user.active_tenant_id with a fallback to their only (or most recently
-- granted) tenant; with no memberships the token carries no tenant_id and the
-- API rejects it.
set lock_timeout = '5s';

-- Service accounts: machine callers are ordinary Supabase Auth users plus one
-- row here (§15.1). Provisioned by the database owner through the core, never
-- by engine writes alone: creation goes through the Supabase Admin API plus
-- an owner-level insert, mirroring core.platform_admin.
create table core.service_account (
  id uuid constraint pk_service_account primary key default core.uuid_v7(),
  tenant_id uuid not null constraint fk_service_account_tenant_id references core.tenant (id) on delete cascade,
  auth_user_id uuid not null constraint fk_service_account_auth_user_id references auth.users (id) on delete cascade,
  owner_user_id uuid constraint fk_service_account_owner_user_id references core."user" (id) on delete set null,
  scopes text[] not null default '{}',
  purpose text constraint ck_service_account_purpose_length check (char_length(purpose) <= 200),
  enabled boolean not null default true,
  created_at timestamptz not null default now(),
  last_used_at timestamptz,
  constraint uq_service_account_auth_user_id unique (auth_user_id)
);
create index ix_service_account_tenant_id on core.service_account (tenant_id);
create index ix_service_account_owner_user_id on core.service_account (owner_user_id);

alter table core.service_account enable row level security;
alter table core.service_account force row level security;
create policy tenant_isolation on core.service_account
  for all to erp_engine
  using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
  with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);
grant select, insert, update, delete on core.service_account to erp_engine;
revoke all on core.service_account from public, anon, authenticated;

-- The hook is security definer owned by the migration owner, so its membership
-- reads run with the owner's rights and are unaffected by the forced RLS on the
-- core tables. No table grants are given to supabase_auth_admin: that role may
-- only execute this one function, never read membership tables directly.

-- Private hook schema: not exposed through the Data API, no client grants.
create schema if not exists auth_hooks;
revoke all on schema auth_hooks from public, anon, authenticated;
grant usage on schema auth_hooks to supabase_auth_admin;

-- Hook entry point, registered in supabase/config.toml as
-- pg-functions://postgres/auth_hooks/custom_access_token_hook.
-- Security definer (runs as the migration owner) with a fixed empty
-- search_path; every object is schema-qualified. Executable only by
-- supabase_auth_admin, the role Supabase Auth uses for hook calls.
create or replace function auth_hooks.custom_access_token_hook(event jsonb)
returns jsonb
language plpgsql
stable
security definer
set search_path = ''
as $$
declare
  v_user_id uuid;
  v_claims jsonb;
  v_active_tenant_id uuid;
  v_tenant_id uuid;
  v_scopes text[];
  v_roles jsonb;
  v_is_admin boolean;
begin
  -- Never break login: a malformed event passes through unchanged.
  begin
    v_user_id := (event ->> 'user_id')::uuid;
  exception when invalid_text_representation then
    return event;
  end;
  if v_user_id is null then
    return event;
  end if;
  v_claims := coalesce(event -> 'claims', '{}'::jsonb);

  -- Service accounts carry scopes, not roles (§15.1). Whether the account is
  -- still enabled is checked by the API on every request, not here.
  select s.tenant_id, s.scopes
    into v_tenant_id, v_scopes
    from core.service_account as s
   where s.auth_user_id = v_user_id;
  if found then
    v_claims := jsonb_set(v_claims, '{tenant_id}', to_jsonb(v_tenant_id));
    v_claims := jsonb_set(v_claims, '{principal_type}', '"service"');
    v_claims := jsonb_set(v_claims, '{scopes}', to_jsonb(coalesce(v_scopes, '{}'::text[])));
    v_claims := jsonb_set(v_claims, '{platform_admin}', 'false');
    return jsonb_set(event, '{claims}', v_claims);
  end if;

  -- People: the stored active tenant wins when the membership still holds;
  -- otherwise fall back to the only tenant, or the most recently granted one.
  select u.active_tenant_id
    into v_active_tenant_id
    from core."user" as u
   where u.id = v_user_id;

  if v_active_tenant_id is not null
     and exists (select 1
                   from core.user_role as m
                  where m.user_id = v_user_id
                    and m.tenant_id = v_active_tenant_id) then
    v_tenant_id := v_active_tenant_id;
  else
    select m.tenant_id
      into v_tenant_id
      from core.user_role as m
     where m.user_id = v_user_id
     order by m.granted_at desc, m.tenant_id asc
     limit 1;
  end if;

  select exists (select 1 from core.platform_admin as p where p.user_id = v_user_id)
    into v_is_admin;

  if v_tenant_id is null then
    -- No memberships (or no core.user row yet): token without tenant_id.
    -- The API rejects it; login itself still succeeds.
    v_claims := jsonb_set(v_claims, '{principal_type}', '"user"');
    v_claims := jsonb_set(v_claims, '{roles}', '[]');
    v_claims := jsonb_set(v_claims, '{platform_admin}', to_jsonb(v_is_admin));
    return jsonb_set(event, '{claims}', v_claims);
  end if;

  select coalesce(jsonb_agg(r.name order by r.name), '[]'::jsonb)
    into v_roles
    from core.user_role as m
    join core.role as r on r.id = m.role_id
   where m.user_id = v_user_id
     and m.tenant_id = v_tenant_id;

  v_claims := jsonb_set(v_claims, '{tenant_id}', to_jsonb(v_tenant_id));
  v_claims := jsonb_set(v_claims, '{principal_type}', '"user"');
  v_claims := jsonb_set(v_claims, '{roles}', v_roles);
  v_claims := jsonb_set(v_claims, '{platform_admin}', to_jsonb(v_is_admin));
  return jsonb_set(event, '{claims}', v_claims);
end;
$$;

revoke all on function auth_hooks.custom_access_token_hook(jsonb) from public, anon, authenticated;
grant execute on function auth_hooks.custom_access_token_hook(jsonb) to supabase_auth_admin;
