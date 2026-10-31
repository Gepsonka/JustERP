-- Per-user view preferences (issue #16, ARCHITECTURE.md §8 layer 4).
-- One row per (tenant, user, entity, view): column order and visibility,
-- named saved filters, and the default sort. These are NOT part of the
-- compiled tenant metadata or its ETag; the frontend fetches them
-- separately and the API below serves only the caller's own rows.
select core.create_entity_table('core', 'user_view_settings', false);

alter table core.user_view_settings
  add column if not exists user_id uuid,
  add column if not exists entity_key text,
  add column if not exists view_type text check (char_length(view_type) between 1 and 32),
  add column if not exists settings jsonb not null default '{}'
    check (jsonb_typeof(settings) = 'object');

select core.apply_entity_standards('core', 'user_view_settings', false);

-- One preferences row per user, entity and view type.
create unique index if not exists ux_user_view_settings_owner
  on core.user_view_settings (tenant_id, user_id, entity_key, view_type);
