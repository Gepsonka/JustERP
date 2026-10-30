-- Track demo/sample-data seeding per tenant (issue #20).
-- Forward-only (never edit 0001–0006).
--
-- `erp tenant create --with-sample-data` loads each enabled module's
-- demo/*.yaml once per tenant. This table records that it happened so a
-- second run is a no-op. Tenant-scoped with forced RLS like
-- meta.tenant_module; only the engine touches it.
set lock_timeout = '5s';

create table meta.tenant_sample_seed (
  tenant_id uuid not null constraint fk_tenant_sample_seed_tenant_id
    references core.tenant (id) on delete cascade,
  loaded_at timestamptz not null default now(),
  loaded_modules text[] not null default '{}',
  constraint pk_tenant_sample_seed primary key (tenant_id)
);

alter table meta.tenant_sample_seed enable row level security;
alter table meta.tenant_sample_seed force row level security;
create policy tenant_isolation on meta.tenant_sample_seed
  for all to erp_engine
  using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
  with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);

grant select, insert, update, delete on meta.tenant_sample_seed to erp_engine;
revoke all on meta.tenant_sample_seed from public, anon, authenticated;
