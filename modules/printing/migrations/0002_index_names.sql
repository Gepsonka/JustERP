-- Print formats follow-up (issue #51): index names must stay out of the
-- engine-managed field index shape `ix_<table>_tenant_id_<column>`
-- (`erp_core.metadata.indexes.field_index_name`; enforced by
-- `erp_core.metadata.indexes.ensure_field_index`, which the metadata sync calls for every
-- in-list-view/in-filter/search field).
--
-- 0001 created `ix_print_job_tenant_id_status` (mine, on
-- `(tenant_id, status)`), which blocks the sync from creating the
-- engine-managed index of the same name for the `status` field: drop it
-- (the sync recreates and owns the name). `ix_print_format_tenant_entity`
-- is redundant with the engine's `(tenant_id, entity_key, id)` index:
-- drop it. `ix_print_job_tenant_id_format_id` covers a non-metadata
-- column (`format_id` is internal, not a YAML field) but uses the
-- reserved shape, so a future field with that name would collide: rename
-- it out of the shape.
--
-- Forward-only; all statements are idempotent.
set lock_timeout = '5s';

drop index if exists printing.ix_print_job_tenant_id_status;

drop index if exists printing.ix_print_format_tenant_entity;

do $$
begin
  if exists (
    select 1 from pg_class c
    join pg_namespace n on n.oid = c.relnamespace
    where n.nspname = 'printing' and c.relname = 'ix_print_job_tenant_id_format_id'
  ) and not exists (
    select 1 from pg_class c
    join pg_namespace n on n.oid = c.relnamespace
    where n.nspname = 'printing' and c.relname = 'ix_print_job_format_lookup'
  ) then
    execute 'alter index printing.ix_print_job_tenant_id_format_id'
      || ' rename to ix_print_job_format_lookup';
  end if;
end $$;
