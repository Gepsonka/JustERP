-- Complete the version-bump backfill for tables created by migrations (issue #274 follow-up).
--
-- This file used to add the `bump_version` trigger to entity tables that
-- 0056 missed on a fresh install. The version rule is a kernel write hook
-- in Python now (`erp_core.kernel.document_guards`, issue #358), registered
-- for every entity table in the catalog, so nothing is left here.
set lock_timeout = '5s';
