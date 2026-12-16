-- Role Profiles and Module Profiles (issue #92, slice 1).
-- Forward-only (never edit 0001–0031).
--
-- A Role Profile is a named bundle of roles: assigning it to users keeps
-- their memberships in sync when the bundle changes. Sync is a kernel write
-- hook (erp_core.kernel.access_guards, issue #360), so it holds for every
-- write through the engine's write layer, and every synced row passes
-- through the audit trigger on core.user_role like a direct grant.
--
-- A Module Profile names blocked modules for the users assigned to it.
-- Enforcement is engine-side (navigation filter + grant gate); the tables
-- below only record the assignment.
--
-- ``core.user_role`` gains ``granted_via_profile_id`` provenance so sync
-- can tell its own rows apart from direct grants: dropping a role from a
-- profile removes only the profile-derived rows, never a direct grant of
-- the same role. The old (tenant_id, user_id, role_id) primary key would
-- forbid holding one role both directly and via a profile, so it is
-- replaced by two partial unique indexes (direct grants allow one row per
-- role; profile grants allow one row per role per profile).
--
-- Standard roles (``Administrator``, ``System Manager``) are seeded for
-- every new tenant by a kernel write hook. ``All``/``Guest``, desk access
-- and home workspaces arrive with user types in a later slice.
set lock_timeout = '5s';

-- ---------------------------------------------------------------------------
-- 1. Profile tables.
-- ---------------------------------------------------------------------------
create table core.role_profile (
  id uuid constraint pk_role_profile primary key default core.uuid_v7(),
  tenant_id uuid not null constraint fk_role_profile_tenant_id references core.tenant (id) on delete cascade,
  name text not null constraint ck_role_profile_name_length check (char_length(name) between 1 and 100),
  description text,
  created_at timestamptz not null default now(),
  constraint uq_role_profile_tenant_id_name unique (tenant_id, name)
);

create table core.role_profile_role (
  tenant_id uuid not null constraint fk_role_profile_role_tenant_id references core.tenant (id) on delete cascade,
  profile_id uuid not null constraint fk_role_profile_role_profile_id references core.role_profile (id) on delete cascade,
  role_id uuid not null constraint fk_role_profile_role_role_id references core.role (id) on delete cascade,
  constraint uq_role_profile_role unique (profile_id, role_id)
);
create index ix_role_profile_role_role_id on core.role_profile_role (role_id);

create table core.user_role_profile (
  tenant_id uuid not null constraint fk_user_role_profile_tenant_id references core.tenant (id) on delete cascade,
  user_id uuid not null constraint fk_user_role_profile_user_id references core."user" (id) on delete cascade,
  profile_id uuid not null constraint fk_user_role_profile_profile_id references core.role_profile (id) on delete cascade,
  granted_at timestamptz not null default now(),
  constraint pk_user_role_profile primary key (tenant_id, user_id, profile_id)
);
create index ix_user_role_profile_profile_id on core.user_role_profile (profile_id);

create table core.module_profile (
  id uuid constraint pk_module_profile primary key default core.uuid_v7(),
  tenant_id uuid not null constraint fk_module_profile_tenant_id references core.tenant (id) on delete cascade,
  name text not null constraint ck_module_profile_name_length check (char_length(name) between 1 and 100),
  blocked_modules text[] not null default '{}',
  description text,
  created_at timestamptz not null default now(),
  constraint uq_module_profile_tenant_id_name unique (tenant_id, name)
);

create table core.user_module_profile (
  tenant_id uuid not null constraint fk_user_module_profile_tenant_id references core.tenant (id) on delete cascade,
  user_id uuid not null constraint fk_user_module_profile_user_id references core."user" (id) on delete cascade,
  profile_id uuid not null constraint fk_user_module_profile_profile_id references core.module_profile (id) on delete cascade,
  granted_at timestamptz not null default now(),
  constraint pk_user_module_profile primary key (tenant_id, user_id, profile_id)
);
create index ix_user_module_profile_profile_id on core.user_module_profile (profile_id);

-- ---------------------------------------------------------------------------
-- 2. Provenance on core.user_role (sync rows vs direct grants).
-- ---------------------------------------------------------------------------
alter table core.user_role
  add column granted_via_profile_id uuid
    constraint fk_user_role_granted_via_profile_id references core.role_profile (id) on delete cascade;
alter table core.user_role drop constraint pk_user_role;
-- Partial uniques replace the dropped PK: direct grants allow one row per
-- role (the NULL provenance column never compares equal, so the index is
-- scoped instead); profile grants allow one row per role per profile.
create unique index uq_user_role_direct on core.user_role (tenant_id, user_id, role_id)
  where granted_via_profile_id is null;
create unique index uq_user_role_via_profile on core.user_role (tenant_id, user_id, role_id, granted_via_profile_id)
  where granted_via_profile_id is not null;

-- ---------------------------------------------------------------------------
-- 3. Tenant-match guards and 4. profile -> membership sync: kernel write
--    hooks (erp_core.kernel.access_guards, issue #360).
-- ---------------------------------------------------------------------------

-- ---------------------------------------------------------------------------
-- 5. Standard roles: Administrator + System Manager per tenant.
-- ---------------------------------------------------------------------------
-- Every new tenant gets both roles from a kernel write hook (issue #360);
-- grants stay explicit.

-- ---------------------------------------------------------------------------
-- 6. Administrator guardrails (issue #92 §Audit and safety): kernel write
--    hooks (erp_core.kernel.access_guards, issue #360).
-- ---------------------------------------------------------------------------

-- ---------------------------------------------------------------------------
-- 7. Grants (engine-only) + audit.
-- ---------------------------------------------------------------------------

grant usage on schema core to erp_engine;
grant select, insert, update, delete on
  core.role_profile, core.role_profile_role, core.user_role_profile,
  core.module_profile, core.user_module_profile
  to erp_engine;
revoke all on
  core.role_profile, core.role_profile_role, core.user_role_profile,
  core.module_profile, core.user_module_profile
  from public;


-- The new ALTER on user_role needs no extra grant: erp_engine already holds
-- full DML on the table, and the column inherits it.
drop trigger if exists audit_change on core.role_profile;
create trigger audit_change
  after insert or update or delete on core.role_profile
  for each row execute function audit.log_change();
drop trigger if exists audit_change on core.role_profile_role;
create trigger audit_change
  after insert or update or delete on core.role_profile_role
  for each row execute function audit.log_change();
drop trigger if exists audit_change on core.user_role_profile;
create trigger audit_change
  after insert or update or delete on core.user_role_profile
  for each row execute function audit.log_change();
drop trigger if exists audit_change on core.module_profile;
create trigger audit_change
  after insert or update or delete on core.module_profile
  for each row execute function audit.log_change();
drop trigger if exists audit_change on core.user_module_profile;
create trigger audit_change
  after insert or update or delete on core.user_module_profile
  for each row execute function audit.log_change();
drop trigger if exists audit_change on core.user_permission;
create trigger audit_change
  after insert or update or delete on core.user_permission
  for each row execute function audit.log_change();
