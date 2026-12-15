-- 0030: extend the permission model with the ERPNext rights from issue #92.
--
-- `meta.permission` gains one boolean column per new right: amend, email,
-- report, import, share and set_user_permissions. All default to false, so
-- existing grants are unchanged in meaning (tighten-only semantics in
-- `apply_tenant_permission_rules` are preserved: a tenant still cannot
-- exceed the module grant). The `share` right gates document sharing
-- (slice 1 item 3); amend/email/report/import/set_user_permissions round
-- out the Role Permission Manager matrix. RLS stays forced engine-only;
-- the existing `meta_changed` triggers already cover this table (0021),
-- so no new trigger is needed.
set lock_timeout = '5s';

alter table meta.permission
  add column can_amend boolean not null default false,
  add column can_email boolean not null default false,
  add column can_report boolean not null default false,
  add column can_import boolean not null default false,
  add column can_share boolean not null default false,
  add column can_set_user_permissions boolean not null default false;
