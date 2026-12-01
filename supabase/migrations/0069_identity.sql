-- Identity schema for the BetterAuth sidecar (apps/auth, issue #327,
-- ARCHITECTURE.md §15.1).
--
-- The sidecar owns identity: users, sessions, credentials, verification
-- tokens, signing keys and its sign-in rate limits. Tenancy, roles,
-- memberships and invitations stay in the kernel (core.*). The tables are
-- created here, never by the sidecar at runtime; their columns are the
-- output of BetterAuth's own migration generator for the sidecar's
-- options (apps/auth/scripts/generate-schema.ts), with the project's
-- constraint names. apps/auth/tests/schema-drift.test.ts fails when the
-- sidecar's expected schema and this file disagree.
--
-- Roles:
-- * erp_auth (login, used only by the sidecar): grants on identity.* and
--   execute on core.token_claims, nothing else.
-- * erp_engine has no grants on identity.*; kernel code reaches it only
--   through the security-definer helpers of 0041 (directory, sessions).
set lock_timeout = '5s';

-- ---------------------------------------------------------------------------
-- 1. The sidecar's login role.
-- ---------------------------------------------------------------------------
-- 'postgres' is a LOCAL-DEV default, like erp_engine and erp_worker.
-- Deployments set a strong password from their secrets manager:
--   ALTER ROLE erp_auth WITH PASSWORD '<secret from vault>';
do $$
begin
  if not exists (select 1 from pg_roles where rolname = 'erp_auth') then
    create role erp_auth with login password 'postgres' nobypassrls;
  end if;
end $$;

create schema if not exists identity;
revoke all on schema identity from public, anon, authenticated;
grant usage on schema identity to erp_auth;

-- ---------------------------------------------------------------------------
-- 2. BetterAuth tables (uuid ids, so core's uuid foreign keys keep working).
-- ---------------------------------------------------------------------------
create table identity."user" (
  id uuid not null default gen_random_uuid() constraint pk_user primary key,
  name text not null,
  email text not null constraint uq_user_email unique,
  email_verified boolean not null,
  image text,
  created_at timestamptz not null default current_timestamp,
  updated_at timestamptz not null default current_timestamp,
  -- Maintained by the sidecar on every new session (user directory).
  last_sign_in_at timestamptz
);

create table identity.session (
  id uuid not null default gen_random_uuid() constraint pk_session primary key,
  expires_at timestamptz not null,
  token text not null constraint uq_session_token unique,
  created_at timestamptz not null default current_timestamp,
  updated_at timestamptz not null,
  ip_address text,
  user_agent text,
  user_id uuid not null constraint fk_session_user_id references identity."user" (id) on delete cascade
);
create index ix_session_user_id on identity.session (user_id);

create table identity.account (
  id uuid not null default gen_random_uuid() constraint pk_account primary key,
  account_id text not null,
  provider_id text not null,
  user_id uuid not null constraint fk_account_user_id references identity."user" (id) on delete cascade,
  access_token text,
  refresh_token text,
  id_token text,
  access_token_expires_at timestamptz,
  refresh_token_expires_at timestamptz,
  scope text,
  password text,
  created_at timestamptz not null default current_timestamp,
  updated_at timestamptz not null
);
create index ix_account_user_id on identity.account (user_id);

create table identity.verification (
  id uuid not null default gen_random_uuid() constraint pk_verification primary key,
  identifier text not null,
  value text not null,
  expires_at timestamptz not null,
  created_at timestamptz not null default current_timestamp,
  updated_at timestamptz not null default current_timestamp
);
create index ix_verification_identifier on identity.verification (identifier);

-- Signing keys of the JWT plugin (private keys encrypted with AUTH_SECRET).
create table identity.jwks (
  id uuid not null default gen_random_uuid() constraint pk_jwks primary key,
  public_key text not null,
  private_key text not null,
  created_at timestamptz not null,
  expires_at timestamptz,
  alg text,
  crv text
);

-- Sign-in rate limits, shared by every sidecar replica.
create table identity.rate_limit (
  id uuid not null default gen_random_uuid() constraint pk_rate_limit primary key,
  key text not null constraint uq_rate_limit_key unique,
  count integer not null,
  last_request bigint not null
);

-- Only the sidecar may touch these rows. RLS is forced as a backstop: a
-- grant given by mistake to another role still sees nothing.
do $$
declare
  v_table text;
begin
  foreach v_table in array array['user', 'session', 'account', 'verification', 'jwks', 'rate_limit']
  loop
    execute format('alter table identity.%I enable row level security', v_table);
    execute format('alter table identity.%I force row level security', v_table);
    execute format(
      'create policy sidecar_only on identity.%I for all to erp_auth using (true) with check (true)',
      v_table
    );
    execute format('revoke all on identity.%I from public, anon, authenticated', v_table);
    execute format('grant select, insert, update, delete on identity.%I to erp_auth', v_table);
  end loop;
end $$;

-- ---------------------------------------------------------------------------
-- 3. Kernel rows reference identity users (deleting an identity user
--    cascades into its memberships, as before).
-- ---------------------------------------------------------------------------
alter table core."user"
  add constraint fk_user_id foreign key (id) references identity."user" (id) on delete cascade;
alter table core.service_account
  add constraint fk_service_account_auth_user_id
  foreign key (auth_user_id) references identity."user" (id) on delete cascade;

-- ---------------------------------------------------------------------------
-- 4. Token claims: the one place claims are decided (§15.1).
-- ---------------------------------------------------------------------------
-- Called by the sidecar's JWT payload callback for every access token:
-- tenant_id, principal_type ("user" or "service"), roles (role names in
-- the active tenant) for people or scopes for service accounts, and
-- platform_admin (true only for users in core.platform_admin). People
-- resolve their effective tenant from core.user.active_tenant_id with a
-- fallback to their only (or most recently granted) tenant; with no
-- memberships the token carries no tenant_id and the API rejects it.
--
-- Security definer owned by the migration owner, so the membership reads
-- are unaffected by the forced RLS on core tables; erp_auth may execute
-- this function only, never read the membership tables directly.
create or replace function core.token_claims(p_user_id uuid)
returns jsonb
language plpgsql
stable
security definer
set search_path = ''
as $$
declare
  v_active_tenant_id uuid;
  v_tenant_id uuid;
  v_scopes text[];
  v_roles jsonb;
  v_is_admin boolean;
begin
  if p_user_id is null then
    return '{}'::jsonb;
  end if;

  -- Service accounts carry scopes, not roles (§15.1). Whether the account is
  -- still enabled is checked by the API on every request, not here.
  select s.tenant_id, s.scopes
    into v_tenant_id, v_scopes
    from core.service_account as s
   where s.auth_user_id = p_user_id;
  if found then
    return jsonb_build_object(
      'tenant_id', v_tenant_id,
      'principal_type', 'service',
      'scopes', to_jsonb(coalesce(v_scopes, '{}'::text[])),
      'platform_admin', false
    );
  end if;

  -- People: the stored active tenant wins when the membership still holds;
  -- otherwise fall back to the only tenant, or the most recently granted one.
  select u.active_tenant_id
    into v_active_tenant_id
    from core."user" as u
   where u.id = p_user_id;

  if v_active_tenant_id is not null
     and exists (select 1
                   from core.user_role as m
                  where m.user_id = p_user_id
                    and m.tenant_id = v_active_tenant_id) then
    v_tenant_id := v_active_tenant_id;
  else
    select m.tenant_id
      into v_tenant_id
      from core.user_role as m
     where m.user_id = p_user_id
     order by m.granted_at desc, m.tenant_id asc
     limit 1;
  end if;

  select exists (select 1 from core.platform_admin as p where p.user_id = p_user_id)
    into v_is_admin;

  if v_tenant_id is null then
    -- No memberships (or no core.user row yet): token without tenant_id.
    -- The API rejects it; sign-in itself still succeeds.
    return jsonb_build_object(
      'principal_type', 'user',
      'roles', '[]'::jsonb,
      'platform_admin', v_is_admin
    );
  end if;

  select coalesce(jsonb_agg(r.name order by r.name), '[]'::jsonb)
    into v_roles
    from core.user_role as m
    join core.role as r on r.id = m.role_id
   where m.user_id = p_user_id
     and m.tenant_id = v_tenant_id;

  return jsonb_build_object(
    'tenant_id', v_tenant_id,
    'principal_type', 'user',
    'roles', v_roles,
    'platform_admin', v_is_admin
  );
end;
$$;

revoke all on function core.token_claims(uuid) from public, anon, authenticated;
grant usage on schema core to erp_auth;
grant execute on function core.token_claims(uuid) to erp_auth;

-- ---------------------------------------------------------------------------
-- 5. Owner-only provisioning helper (tests, seeding, upgrade checks).
-- ---------------------------------------------------------------------------
-- Creates an identity user without credentials and, unless asked otherwise,
-- with an unverified address, as the sidecar's internal API does for an
-- invitation. Executable by the database owner only: real
-- deployments create users through the sidecar, which also sets passwords.
create or replace function identity.provision_user(
  p_id uuid,
  p_email text,
  p_email_verified boolean default false
)
returns uuid
language sql
volatile
set search_path = ''
as $$
  insert into identity."user" (id, name, email, email_verified)
  values (coalesce(p_id, gen_random_uuid()), split_part(lower(p_email), '@', 1), lower(p_email), p_email_verified)
  returning id;
$$;

revoke all on function identity.provision_user(uuid, text, boolean) from public, anon, authenticated;
