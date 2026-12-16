-- Tenant integrity in the schema, not in policies (issue #343).
--
-- Tenant isolation moved from row-level security into the engine, which
-- scopes every statement by tenant_id. The database still guarantees, with
-- constraints only, that a kernel reference can never point at another
-- tenant's row even if application code is wrong: composite
-- (tenant_id, <ref>) foreign keys for the kernel references that had no
-- tenant-consistency trigger yet (the role, profile and share references
-- keep their existing check triggers). Every entity table carries a unique
-- (tenant_id, id) index (core.apply_entity_standards) as the target.
-- Metadata link fields stay plain uuid columns (their target may live in an
-- optional module); the engine validates them in the tenant.
set lock_timeout = '5s';

alter table core.role_profile
  add constraint uq_role_profile_tenant_id_id unique (tenant_id, id);
alter table core.module_profile
  add constraint uq_module_profile_tenant_id_id unique (tenant_id, id);

alter table core.user_role
  drop constraint fk_user_role_granted_via_profile_id,
  add constraint fk_user_role_granted_via_profile_id
    foreign key (tenant_id, granted_via_profile_id)
    references core.role_profile (tenant_id, id) on delete cascade;

alter table core.invitation
  drop constraint fk_invitation_role_profile_id,
  add constraint fk_invitation_role_profile_id
    foreign key (tenant_id, role_profile_id)
    references core.role_profile (tenant_id, id) on delete set null (role_profile_id),
  drop constraint fk_invitation_module_profile_id,
  add constraint fk_invitation_module_profile_id
    foreign key (tenant_id, module_profile_id)
    references core.module_profile (tenant_id, id) on delete set null (module_profile_id);

alter table core.tenant_asset
  drop constraint fk_tenant_asset_company_id,
  add constraint fk_tenant_asset_company_id
    foreign key (tenant_id, company_id)
    references core.company (tenant_id, id) on delete cascade;
