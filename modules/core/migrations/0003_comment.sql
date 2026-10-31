-- Core comments for collaboration (issue #35, ARCHITECTURE.md §19, §20).
-- A comment targets any document through reference_entity + reference_id
-- (the same idea as a dynamic_link). Comments are never hard-deleted by
-- users; authors edit their own, authors and Tenant Admins delete.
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
