-- Import/export transfer jobs: MOVED to the optional `import_export` module
-- (issues #52, #223, ARCHITECTURE.md §9.11 strict absence).
--
-- This migration originally created `core.transfer_job`. That storage now
-- lives in `modules/import_export/migrations/0001_init.sql` (schema
-- `import_export`). The project has no release, so rewriting this file as
-- a no-op is allowed this once (renumbered nothing else); databases
-- provisioned before the move keep the old table as an orphan and must
-- reset (`supabase db reset --local`, then `erp modules install --all`).
select 1;
