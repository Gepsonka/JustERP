create schema if not exists extensions;
-- Identity lives in the identity schema created by the platform migrations (0069_identity.sql, issue #327):
-- a review database built from scratch needs no auth shim any more. The erp_auth role is created by that
-- migration too (cluster-wide, like erp_engine and erp_worker).
