-- Permission catalog (ARCHITECTURE.md §15.2–§15.4, issue #26). Forward-only.
--
-- Module defaults live here, shared by every tenant (no tenant column):
-- `meta.permission` grants role rights per entity and permlevel, and
-- `meta.record_rule` holds row filters in the filter DSL (§15.3) with
-- `$user.*` variables, resolved by the engine per request. Tenant layers
-- live in `meta.customization` kinds `permission_rule` / `record_rule`
-- (tenant-scoped, forced RLS) and may only tighten module grants.
-- Only the engine touches these tables.
set lock_timeout = '5s';

-- Role permissions (§15.2 layers 1–2). One row grants a set of rights on
-- an entity at one permlevel to one role; `if_owner` restricts the grant
-- to documents the user owns. `module` is the module that declared the
-- row (synced from `modules/<m>/metadata/permissions.yaml`); rows are
-- never deleted by sync, only flagged inactive.
create table meta.permission (
  id uuid constraint pk_permission primary key default core.uuid_v7(),
  entity_key text not null
    constraint fk_permission_entity_key references meta.entity (key) on delete cascade,
  role text not null,
  permlevel smallint not null default 0
    constraint ck_permission_permlevel check (permlevel >= 0),
  module text not null,
  can_read boolean not null default false,
  can_write boolean not null default false,
  can_create boolean not null default false,
  can_delete boolean not null default false,
  can_submit boolean not null default false,
  can_cancel boolean not null default false,
  can_export boolean not null default false,
  can_print boolean not null default false,
  if_owner boolean not null default false,
  is_active boolean not null default true,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint uq_permission_module_entity_role_level_owner
    unique (module, entity_key, role, permlevel, if_owner)
);
create index ix_permission_entity_key on meta.permission (entity_key);
create index ix_permission_module on meta.permission (module);

-- Record rules (§15.3). Each row ANDs its filter into every query on the
-- entity (lists, reads, writes, search, exports) for the listed roles and
-- rights. `roles` empty means every role. `filter` uses the filter DSL
-- with `$user.id`, `$user.tenant_id` and `$user.roles` variables.
create table meta.record_rule (
  id uuid constraint pk_record_rule primary key default core.uuid_v7(),
  entity_key text not null
    constraint fk_record_rule_entity_key references meta.entity (key) on delete cascade,
  module text not null,
  roles text[] not null default '{}',
  apply_to text[] not null default '{read,write}'
    constraint ck_record_rule_apply_to check (
      apply_to <@ array['read','write','create','delete','submit','cancel','export','print']
    ),
  filter jsonb not null default '{}',
  is_active boolean not null default true,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
create index ix_record_rule_entity_key on meta.record_rule (entity_key);
create index ix_record_rule_module on meta.record_rule (module);

-- RLS: enabled and forced; engine-only like the rest of the catalog.
alter table meta.permission enable row level security;
alter table meta.permission force row level security;
create policy engine_all on meta.permission
  for all to erp_engine using (true) with check (true);

alter table meta.record_rule enable row level security;
alter table meta.record_rule force row level security;
create policy engine_all on meta.record_rule
  for all to erp_engine using (true) with check (true);

grant select, insert, update, delete on meta.permission, meta.record_rule to erp_engine;
revoke all on meta.permission, meta.record_rule from public, anon, authenticated;
