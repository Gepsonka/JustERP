-- Migration 0031: User Permissions (link-value restrictions, issue #92).
--
-- A row restricts one user to specific records of one linked entity, e.g.
-- Company = Acme: the engine compiles every such row into record-rule
-- filters for each entity with a link field to the restricted entity
-- (lists, get, update, delete, link search, aggregate, exports, print).
--
-- ``apply_to_all`` restricts the user's view on every entity linking to
-- ``entity_key``; otherwise ``entities`` names the queried entities the
-- restriction applies to. ``is_default`` marks the value the create path
-- prefills when a new document leaves the link empty. Per-link-field
-- opt-out lives on the field itself (``ignore_user_permissions`` in the
-- entity YAML or a tenant ``property_override``), not here.
--
-- Rows are tenant-scoped with forced RLS (engine-only, like core.role /
-- core.user_role). No NOTIFY trigger: user permissions are loaded through
-- the per-request PermissionStore, so writes are visible on the next
-- request without cache invalidation.

create table core.user_permission (
  id uuid constraint pk_user_permission primary key default gen_random_uuid(),
  tenant_id uuid not null constraint fk_user_permission_tenant_id
    references core.tenant (id) on delete cascade,
  user_id uuid not null constraint fk_user_permission_user_id
    references core."user" (id) on delete cascade,
  entity_key text not null constraint ck_user_permission_entity_key
    check (entity_key <> ''),
  -- One allowed document of ``entity_key`` (business rows are uuid-keyed).
  value uuid not null,
  apply_to_all boolean not null default true,
  entities text[] not null default '{}',
  is_default boolean not null default false,
  created_by uuid constraint fk_user_permission_created_by
    references core."user" (id) on delete set null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint uq_user_permission unique (tenant_id, user_id, entity_key, value),
  constraint ck_user_permission_scope check (
    (apply_to_all and entities = '{}')
    or (not apply_to_all and cardinality(entities) > 0)
  )
);
create index ix_user_permission_lookup
  on core.user_permission (tenant_id, user_id);

-- RLS: enabled and forced; engine-only tenant isolation.
alter table core.user_permission enable row level security;
alter table core.user_permission force row level security;
create policy tenant_isolation on core.user_permission
  for all to erp_engine
  using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
  with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);

grant select, insert, update, delete on core.user_permission to erp_engine;
revoke all on core.user_permission from public, anon, authenticated;

-- Audit: every grant, change and revocation lands in audit.change_log (§19).
drop trigger if exists audit_change on core.user_permission;
create trigger audit_change after insert or update or delete on core.user_permission
  for each row execute function audit.log_change();
