-- Service accounts (ARCHITECTURE.md §15.1).
--
-- The token claims for people and service accounts (tenant_id,
-- principal_type, roles or scopes, platform_admin) are resolved by
-- core.token_claims, created with the identity schema in 0069_identity.sql.
set lock_timeout = '5s';

-- Service accounts: machine callers are ordinary identity users plus one row
-- here (§15.1). Provisioned by the database owner through the core, never by
-- engine writes alone: creation goes through the auth sidecar plus an
-- owner-level insert, mirroring core.platform_admin. The foreign key to
-- identity."user" is added in 0069_identity.sql.
create table core.service_account (
  id uuid constraint pk_service_account primary key default core.uuid_v7(),
  tenant_id uuid not null constraint fk_service_account_tenant_id references core.tenant (id) on delete cascade,
  auth_user_id uuid not null,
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
