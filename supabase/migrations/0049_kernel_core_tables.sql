-- Kernel tables and the end of the core module (issue #218, ARCHITECTURE.md §9.11).
-- Forward-only (never edit earlier migrations).
--
-- The kernel (`core` schema: Company, Comment, UserViewSettings) is no
-- longer a module: its tables move here so a fresh install without any
-- module still serves them. `create_entity_table` / `apply_entity_standards`
-- are idempotent, so databases that already ran the old
-- `modules/core/migrations/*` files change nothing.
--
-- The always-enabled backstop (migrations 0025–0026) disappears with the
-- module lifecycle: no `meta.installed_module` or `meta.tenant_module`
-- row for `core`, no trigger. Existing `core` rows are removed.
set lock_timeout = '5s';

-- Kernel entities (were modules/core/migrations/0001–0004) -----------------
select core.create_entity_table('core', 'company', false);

alter table core.company
  add column if not exists company_name text,
  add column if not exists country text;

select core.apply_entity_standards('core', 'company', false);

select core.create_entity_table('core', 'comment', false);

alter table core.comment
  add column if not exists reference_entity text,
  add column if not exists reference_id uuid,
  add column if not exists body text check (char_length(body) between 1 and 10000),
  add column if not exists mentions jsonb not null default '[]',
  add column if not exists edited_at timestamptz;

select core.apply_entity_standards('core', 'comment', false);

create index if not exists ix_comment_reference
  on core.comment (tenant_id, reference_entity, reference_id, created_at desc, id desc);

select core.create_entity_table('core', 'user_view_settings', false);

alter table core.user_view_settings
  add column if not exists user_id uuid,
  add column if not exists entity_key text,
  add column if not exists view_type text check (char_length(view_type) between 1 and 32),
  add column if not exists settings jsonb not null default '{}'
    check (jsonb_typeof(settings) = 'object');

select core.apply_entity_standards('core', 'user_view_settings', false);

create unique index if not exists ux_user_view_settings_owner
  on core.user_view_settings (tenant_id, user_id, entity_key, view_type);

-- End of the core module lifecycle ----------------------------------------
drop trigger if exists trg_tenant_module_core_always_enabled on meta.tenant_module;
drop function if exists meta.prevent_core_disable();

delete from meta.tenant_module where module = 'core';
delete from meta.installed_module where name = 'core';
