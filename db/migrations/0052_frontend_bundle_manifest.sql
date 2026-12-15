-- Runtime frontend bundles: carry the validated manifest (issue #67).
-- Forward-only.
--
-- `meta.frontend_bundle.manifest` stores the validated `bundle.json`
-- the Platform API install job (or `erp modules publish-frontend`)
-- accepted: shared-dependency versions the shell range-checks, module
-- `depends` for load order, and the Ed25519 signature the loader
-- verifies. The serving route and the tenant list read the file hashes
-- from the dedicated columns; everything else comes from here.
set lock_timeout = '5s';

alter table meta.frontend_bundle
  add column if not exists manifest jsonb not null default '{}';
