-- Naming counters (issue #10): per-tenant, per-series document counters.
--
-- `core.naming_counter` holds the last allocated value for each naming
-- series (e.g. 'COMP-.#####'). Allocation is a single atomic upsert inside
-- the request transaction (`ARCHITECTURE.md` §11), so concurrent creates
-- never reuse a name. Tenant-scoped like every business table: scoped by
-- the engine on `tenant_id`, with engine-only grants.

create table core.naming_counter (
  tenant_id uuid not null,
  series_key text not null,
  last_value bigint not null default 1 check (last_value >= 1),
  primary key (tenant_id, series_key)
);

grant usage on schema core to erp_engine;
grant select, insert, update, delete on core.naming_counter to erp_engine;
revoke all on core.naming_counter from public;

create index if not exists ix_naming_counter_tenant_id
  on core.naming_counter (tenant_id);
