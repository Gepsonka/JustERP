-- pgTAP: core.Comment collaboration table (issue #35, ARCHITECTURE.md §20).
-- Runs in a rolled-back transaction: nothing created here reaches the
-- shared database. The core module migration (0003_comment.sql) owns the
-- table; CI installs modules before running pgTAP, so it exists here.
begin;
select plan(20);

-- Table and comment-specific columns ----------------------------------------
select has_table('core', 'comment', 'core.comment exists');
select has_column('core', 'comment', 'reference_entity', 'target entity key column exists');
select has_column('core', 'comment', 'reference_id', 'target document id column exists');
select has_column('core', 'comment', 'body', 'body column exists');
select has_column('core', 'comment', 'mentions', 'mentions column exists');
select has_column('core', 'comment', 'edited_at', 'edited_at column exists');

select has_index('core', 'comment', 'ix_comment_reference',
  'tenant/reference/created lookup index exists');

select ok(
  (select pg_get_constraintdef(oid) like '%char_length(body)%'
     from pg_constraint where conrelid = 'core.comment'::regclass and conname = 'comment_body_check'),
  'body length check (1..10000) exists');
select is(
  (select column_default from information_schema.columns
    where table_schema = 'core' and table_name = 'comment' and column_name = 'mentions'),
  $$'[]'::jsonb$$, 'mentions defaults to an empty list');

-- Tenant isolation, grants, audit --------------------------------------------
select is(
  (select relrowsecurity and relforcerowsecurity from pg_class
    where oid = 'core.comment'::regclass),
  true, 'comment has RLS enabled and forced');
select policies_are('core', 'comment', array['tenant_isolation'],
  'tenant_isolation policy kept');

select table_privs_are('core', 'comment', 'erp_engine',
  array['SELECT', 'INSERT', 'UPDATE', 'DELETE'], 'engine keeps full access on comment');
select table_privs_are('core', 'comment', 'erp_worker',
  array[]::text[], 'worker has no privileges on comment');
select table_privs_are('core', 'comment', 'anon',
  array[]::text[], 'anon has no privileges on comment');
select table_privs_are('core', 'comment', 'authenticated',
  array[]::text[], 'authenticated has no privileges on comment');

select has_trigger('core', 'comment', 'audit_change', 'audit trigger kept');
select has_trigger('core', 'comment', 'lifecycle_immutable', 'lifecycle trigger kept');

-- Metadata: a real entity with a Tenant Admin grant ---------------------------
select ok(
  (select exists(
     select 1 from meta.entity where key = 'core.Comment' and table_name = 'core.comment')),
  'core.Comment is a registered entity');
select is(
  (select count(*) from meta.field where entity_key = 'core.Comment'),
  4::bigint, 'core.Comment carries its four fields');
select ok(
  (select can_read and can_write and can_create and can_delete
     from meta.permission where entity_key = 'core.Comment' and role = 'Tenant Admin'),
  'Tenant Admin holds the full grant on core.Comment');

rollback;
