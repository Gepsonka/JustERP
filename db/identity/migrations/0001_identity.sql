-- The sign-in service's identity database (issue #362, ADR 0012).
--
-- The BetterAuth sidecar (apps/auth) owns identity: users, sessions,
-- credentials, verification tokens, signing keys and its sign-in rate
-- limits. Since #362 they live in their own database on the same Postgres
-- instance (`<main database>_identity`), applied by `erp db migrate` with
-- this directory's own ledger. Tenancy, roles, memberships and invitations
-- stay in the main database (core.*); the engine reaches identity facts
-- only through the sidecar's internal API, and the sidecar gets its token
-- claims from the engine's internal endpoint.
--
-- The tables are created here, never by the sidecar at runtime; their
-- columns are the output of BetterAuth's own migration generator for the
-- sidecar's options (apps/auth/scripts/generate-schema.ts), with the
-- project's constraint names. apps/auth/tests/schema-drift.test.ts fails
-- when the sidecar's expected schema and this file disagree.
--
-- The one role and grant this project keeps (ADR 0012): the sidecar logs in
-- as `erp_auth`, which may reach the identity tables of this database and
-- nothing else. The application role owns this database and runs these
-- migrations; no backend service connects to it at run time.
set lock_timeout = '5s';

-- ---------------------------------------------------------------------------
-- 1. The sidecar's login role.
-- ---------------------------------------------------------------------------
-- 'postgres' is a LOCAL-DEV default.
-- Deployments set a strong password from their secrets manager:
--   ALTER ROLE erp_auth WITH PASSWORD '<secret from vault>';
do $$
begin
  if not exists (select 1 from pg_roles where rolname = 'erp_auth') then
    create role erp_auth with login password 'postgres' nobypassrls;
  end if;
end $$;

-- Only the sidecar (and the owner) may connect to this database.
do $$
begin
  execute format('revoke connect on database %I from public', current_database());
  execute format('grant connect on database %I to erp_auth', current_database());
end $$;

create schema if not exists identity;
revoke all on schema identity from public;
grant usage on schema identity to erp_auth;
revoke create on schema public from public;

-- ---------------------------------------------------------------------------
-- 2. BetterAuth tables (uuid ids: core.user.id holds the same id).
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

-- Only the sidecar may touch these rows: erp_auth is the only role granted
-- access.
do $$
declare
  v_table text;
begin
  foreach v_table in array array['user', 'session', 'account', 'verification', 'jwks', 'rate_limit']
  loop
    execute format('revoke all on identity.%I from public', v_table);
    execute format('grant select, insert, update, delete on identity.%I to erp_auth', v_table);
  end loop;
end $$;
