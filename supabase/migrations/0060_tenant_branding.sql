-- Tenant and company brand assets (issue #109, ``ARCHITECTURE.md`` §17.7).
--
-- Logo and favicon uploads live in ``core.tenant_asset``, not in the
-- document attachment flow: brand assets belong to the tenant (or one of
-- its companies) rather than to a document, and the app shell, the theme
-- editor, print letterheads and notification emails all read them through
-- the branding API. ``company_id`` null means tenant-level; otherwise the
-- asset overrides the tenant one for that company's users (same layering
-- as company themes). Additive only: no existing object is touched.

create table core.tenant_asset (
  tenant_id uuid not null
    constraint fk_tenant_asset_tenant_id references core.tenant (id) on delete cascade,
  company_id uuid
    constraint fk_tenant_asset_company_id references core.company (id) on delete cascade,
  kind text not null
    constraint ck_tenant_asset_kind check (kind in ('logo', 'favicon')),
  media_type text not null,
  data bytea not null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

-- One asset per (tenant, kind) at tenant level and one per
-- (tenant, company, kind): NULL company ids are never equal, so the
-- scope uniqueness needs two partial indexes, not one constraint.
create unique index uq_tenant_asset_tenant_kind
  on core.tenant_asset (tenant_id, kind) where company_id is null;
create unique index uq_tenant_asset_company_kind
  on core.tenant_asset (tenant_id, company_id, kind) where company_id is not null;

alter table core.tenant_asset enable row level security;
alter table core.tenant_asset force row level security;
create policy tenant_isolation on core.tenant_asset
  for all to erp_engine
  using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
  with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);

grant select, insert, update, delete on core.tenant_asset to erp_engine;
revoke all on core.tenant_asset from public, anon, authenticated;

-- Manual rollback: drop table core.tenant_asset;
