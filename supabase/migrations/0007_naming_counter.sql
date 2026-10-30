-- Naming counters (issue #10): per-tenant, per-series document counters.
--
-- `core.naming_counter` holds the last allocated value for each naming
-- series (e.g. 'COMP-.#####'). Allocation is a single atomic upsert inside
-- the request transaction (`ARCHITECTURE.md` §11), so concurrent creates
-- never reuse a name. Tenant-scoped like every business table: forced RLS
-- with the standard `tenant_isolation` policy and engine-only grants.

create table core.naming_counter (
  tenant_id uuid not null,
  series_key text not null,
  last_value bigint not null default 1 check (last_value >= 1),
  primary key (tenant_id, series_key)
);

alter table core.naming_counter enable row level security;
alter table core.naming_counter force row level security;
drop policy if exists tenant_isolation on core.naming_counter;
create policy tenant_isolation on core.naming_counter
  using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
  with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);

grant usage on schema core to erp_engine;
grant select, insert, update, delete on core.naming_counter to erp_engine;
revoke all on core.naming_counter from public, anon, authenticated;

create index if not exists ix_naming_counter_tenant_id
  on core.naming_counter (tenant_id);
