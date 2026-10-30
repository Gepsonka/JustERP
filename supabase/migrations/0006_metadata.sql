-- Metadata catalog (ARCHITECTURE.md §7.1, §7.5, §9.5, §9.7). Forward-only.
--
-- Module YAML (entities, fields, views) is synced into these tables on
-- `erp modules install` (tracked per module, see erp_core.metadata.sync).
-- Global module metadata is shared by every tenant, so the catalog tables
-- carry no tenant_id; tenant layering lives in meta.customization and
-- meta.tenant_module, which are tenant-scoped with forced RLS like the core
-- tables. Only the engine touches any of these tables.
set lock_timeout = '5s';

-- Base layer (§7.1): one row per entity defined by module YAML.
-- key is '<module>.<Entity>', e.g. 'core.Company'.
create table meta.entity (
  key text constraint pk_entity primary key,
  module text not null,
  table_name text not null,
  label text not null,
  is_child boolean not null default false,
  is_submittable boolean not null default false,
  naming_rule jsonb,
  title_field text,
  search_fields text[],
  track_changes boolean not null default true,
  definition jsonb not null default '{}',
  is_active boolean not null default true,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
create index ix_entity_module on meta.entity (module);

-- Fields of an entity. module is the module that defined the field and may
-- differ from the entity's module (patches add real columns owned by the
-- patching module, §10.1). Rows are never deleted by sync: when YAML stops
-- declaring a field the row is flagged inactive so tenant customizations
-- that target it can be reported as orphaned instead of lost (§8).
create table meta.field (
  entity_key text not null
    constraint fk_field_entity_key references meta.entity (key) on delete cascade,
  fieldname text not null,
  module text not null,
  fieldtype text not null,
  label text not null,
  storage text not null default 'column'
    constraint ck_field_storage check (storage in ('column', 'custom', 'virtual')),
  options jsonb,
  required boolean not null default false,
  read_only boolean not null default false,
  unique_field boolean not null default false,
  default_val jsonb,
  depends_on text,
  permlevel smallint not null default 0,
  in_list_view boolean not null default false,
  in_filter boolean not null default false,
  is_active boolean not null default true,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint pk_field primary key (entity_key, fieldname)
);
create index ix_field_module on meta.field (module);

-- Layout definitions (§7.4). key is '<module>.<Entity>.<type-suffix>',
-- e.g. 'core.Company.form'. Every layout element carries a stable id (§9.6).
create table meta.view (
  key text constraint pk_view primary key,
  entity_key text not null
    constraint fk_view_entity_key references meta.entity (key) on delete cascade,
  view_type text not null
    constraint ck_view_type check (view_type in ('form', 'list', 'kanban', 'calendar', 'report')),
  module text not null,
  layout jsonb not null default '[]',
  is_active boolean not null default true,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
create index ix_view_entity_key on meta.view (entity_key);
create index ix_view_module on meta.view (module);

-- Module patches (§8 layer 2, §10.1–§10.2): declarative changes one module
-- makes to another module's metadata. Applied in dependency order at
-- compile time; sync of patch YAML files arrives with a later issue.
create table meta.patch (
  id uuid constraint pk_patch primary key default core.uuid_v7(),
  module text not null,
  target text not null,
  kind text not null
    constraint ck_patch_kind check (kind in ('entity_patch', 'view_patch')),
  payload jsonb not null default '{}',
  is_active boolean not null default true,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
create index ix_patch_module on meta.patch (module);
create index ix_patch_target on meta.patch (target);

-- Tenant customizations (§8 layer 3). Tenant-scoped: forced RLS below.
create table meta.customization (
  id uuid constraint pk_customization primary key default core.uuid_v7(),
  tenant_id uuid not null
    constraint fk_customization_tenant_id references core.tenant (id) on delete cascade,
  target text not null,
  kind text not null
    constraint ck_customization_kind check (kind in (
      'custom_field', 'property_override', 'view_patch', 'naming_override',
      'permission_rule', 'record_rule', 'workflow', 'print_format',
      'report', 'automation', 'theme')),
  payload jsonb not null default '{}',
  created_by uuid
    constraint fk_customization_created_by references core."user" (id) on delete set null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
create index ix_customization_tenant_id on meta.customization (tenant_id);
create index ix_customization_target on meta.customization (target);

-- Database-level module availability (§9.7).
create table meta.installed_module (
  name text constraint pk_installed_module primary key,
  version text not null,
  state text not null default 'installed'
    constraint ck_installed_module_state check (state in ('available', 'installed', 'to_upgrade', 'to_remove')),
  installed_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

-- Per-tenant module activation (§9.7). Tenant-scoped: forced RLS below.
-- Disabling keeps all data; dropping schema is a platform-level uninstall,
-- allowed only when no tenant has the module enabled.
create table meta.tenant_module (
  tenant_id uuid not null
    constraint fk_tenant_module_tenant_id references core.tenant (id) on delete cascade,
  module text not null,
  state text not null default 'disabled'
    constraint ck_tenant_module_state check (state in ('disabled', 'enabled')),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint pk_tenant_module primary key (tenant_id, module)
);
create index ix_tenant_module_module on meta.tenant_module (module);

-- Monotonic metadata version (§7.5): the compiler cache key includes
-- (tenant_id, entity_key, metadata_version). Bumped only when a sync
-- actually changes rows, so a repeat install is a silent no-op.
create table meta.metadata_version (
  id integer constraint pk_metadata_version primary key
    constraint ck_metadata_version_singleton check (id = 1),
  version bigint not null default 0,
  updated_at timestamptz not null default now()
);
insert into meta.metadata_version (id, version) values (1, 0) on conflict do nothing;

create or replace function meta.bump_metadata_version()
returns bigint language plpgsql set search_path = '' as $$
declare v_version bigint;
begin
  update meta.metadata_version
     set version = version + 1, updated_at = now()
   where id = 1
  returning version into v_version;
  return v_version;
end $$;

-- RLS: enabled and forced on every metadata table. Global catalog tables
-- have no tenant to scope by, so the engine policy admits erp_engine
-- unconditionally; tenant tables use the standard tenant isolation policy.
-- Client roles get no grants at all (single write path, §6.4).
alter table meta.entity enable row level security;
alter table meta.entity force row level security;
create policy engine_all on meta.entity
  for all to erp_engine using (true) with check (true);

alter table meta.field enable row level security;
alter table meta.field force row level security;
create policy engine_all on meta.field
  for all to erp_engine using (true) with check (true);

alter table meta.view enable row level security;
alter table meta.view force row level security;
create policy engine_all on meta.view
  for all to erp_engine using (true) with check (true);

alter table meta.patch enable row level security;
alter table meta.patch force row level security;
create policy engine_all on meta.patch
  for all to erp_engine using (true) with check (true);

alter table meta.installed_module enable row level security;
alter table meta.installed_module force row level security;
create policy engine_all on meta.installed_module
  for all to erp_engine using (true) with check (true);

alter table meta.metadata_version enable row level security;
alter table meta.metadata_version force row level security;
create policy engine_all on meta.metadata_version
  for all to erp_engine using (true) with check (true);

alter table meta.customization enable row level security;
alter table meta.customization force row level security;
create policy tenant_isolation on meta.customization
  for all to erp_engine
  using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
  with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);

alter table meta.tenant_module enable row level security;
alter table meta.tenant_module force row level security;
create policy tenant_isolation on meta.tenant_module
  for all to erp_engine
  using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
  with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);

grant select, insert, update, delete on
  meta.entity, meta.field, meta.view, meta.patch,
  meta.customization, meta.installed_module, meta.tenant_module,
  meta.metadata_version to erp_engine;
revoke all on
  meta.entity, meta.field, meta.view, meta.patch,
  meta.customization, meta.installed_module, meta.tenant_module,
  meta.metadata_version from public, anon, authenticated;

revoke all on function meta.bump_metadata_version() from public, anon, authenticated;
grant execute on function meta.bump_metadata_version() to erp_engine;
