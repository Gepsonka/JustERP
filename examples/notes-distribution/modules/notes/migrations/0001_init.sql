-- Notes example module (issue #85): Note entity table.
-- Forward-only: created through core.create_entity_table so standard
-- columns, indexes, tenant key, grants and the audit trigger stay consistent.
create schema if not exists notes;

select core.create_entity_table('notes', 'note', false);

alter table notes.note
  add column title text not null,
  add column body text,
  add column is_pinned boolean not null default false;
