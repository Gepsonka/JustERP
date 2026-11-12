-- Audit brand asset writes (issue #109, §19).
--
-- ``core.tenant_asset`` arrived in 0060; brand uploads are
-- tenant customizations like theme rows, so they get the same
-- ``audit_change`` trigger as ``meta.customization``. Separate file
-- because 0060 is already applied: migrations are forward-only.

drop trigger if exists audit_change on core.tenant_asset;
create trigger audit_change after insert or update or delete on core.tenant_asset
  for each row execute function audit.log_change();
