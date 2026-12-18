-- Reporting follow-up (issue #53): index names must stay out of the
-- engine-managed field index shape `ix_<table>_tenant_id_<column>`
-- (`erp_core.metadata.indexes.field_index_name`; enforced by
-- `erp_core.metadata.indexes.ensure_field_index`, which the metadata sync calls for every
-- in-list-view/in-filter/search field).
--
-- 0001 created three indexes in the reserved shape
-- (`ix_report_tenant_id_entity_key`, `ix_report_run_tenant_id_status`,
-- `ix_report_run_tenant_id_created_at`). The first two collide with the
-- sync-owned indexes for the in-filter `entity_key`/`status` fields
-- (which the sync creates and owns); the third only risks a future
-- collision. Drop all three (the sync recreates and owns the ones it
-- needs) and keep the recency lookup under a non-reserved name.
--
-- Forward-only; all statements are idempotent.
set lock_timeout = '5s';

drop index if exists reporting.ix_report_tenant_id_entity_key;

drop index if exists reporting.ix_report_run_tenant_id_status;

drop index if exists reporting.ix_report_run_tenant_id_created_at;

create index if not exists ix_reporting_run_recent
  on reporting.report_run (tenant_id, created_at desc);
