-- Runtime frontend module bundles (issue #67, ARCHITECTURE.md §17.5 Phase 2).
-- Forward-only.
--
-- `meta.frontend_bundle` records the validated bundle the Platform API
-- install/upgrade job (or `erp modules publish-frontend`) stored under
-- the configured bundles directory: one row per module with the bundle
-- version, the entry path, the entry SRI hash, the file list with hashes,
-- the navigation entries merged into `GET /api/v1/meta/navigation`, and
-- the signing key id. Tenant enablement stays in `meta.tenant_module`;
-- the bundle row is platform state, like `meta.installed_module`.
set lock_timeout = '5s';

create table if not exists meta.frontend_bundle (
  module text constraint pk_frontend_bundle primary key,
  version text not null,
  entry text not null,
  integrity text not null,
  files jsonb not null default '[]',
  navigation jsonb not null default '[]',
  key_id text,
  installed_at timestamptz not null default now()
);

comment on table meta.frontend_bundle is
  'Validated runtime frontend bundles (issue #67): files live under the '
  'configured bundles directory, this row records what the serving route '
  'may hand out. One row per module; uninstall deletes the row and the files.';

alter table meta.frontend_bundle enable row level security;
alter table meta.frontend_bundle force row level security;
drop policy if exists engine_all on meta.frontend_bundle;
create policy engine_all on meta.frontend_bundle
  for all to erp_engine using (true) with check (true);

-- Read only for the engine role (tenant requests list and serve bundles): this table decides which
-- JavaScript every tenant loads, so only the platform's owner-level jobs (install, upgrade, uninstall,
-- `erp modules publish-frontend`) write it.
grant select on meta.frontend_bundle to erp_engine;
revoke all on meta.frontend_bundle from public, anon, authenticated;
