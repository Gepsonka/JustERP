-- import_export schema access for the engine role (issues #52, #223).
--
-- 0001 created schema `import_export` and its table with table-level
-- grants, but engine transactions also need USAGE on the schema itself;
-- without it every transfer request fails with "permission denied for
-- schema import_export" (caught by pgTAP 034). Forward-only follow-up:
-- 0001 already ran on development databases via `erp modules install`.
grant usage on schema import_export to erp_engine;
