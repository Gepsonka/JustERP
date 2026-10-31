# #92 audit: what exists on master (slice 1 backend)

## Roles / users (checklist: Users, Roles)
- `core.role` (tenant_id, name, description; uq tenant+name), `core.user_role`
  (tenant,user,role + granted_at/by; tenant-match trigger), RLS forced +
  tenant-scoped, audit triggers on both (0019). Tenant create seeds one
  `Tenant Admin` role (tools/erp-cli/src/erp_cli/tenant.py).
- MISSING: standard seeded roles (Administrator, System Manager, All, Guest);
  `metadata/roles.yaml` + sync; `desk_access` flag + home workspace on role;
  user types (system/portal); invite/activate/deactivate, MFA reset,
  last login, sessions (UI slices anyway); per-user settings (company, lang,
  tz); deactivation revoking access (membership check exists per request).

## Role permissions (extends #26)
- EXISTS: `meta.permission` (role x entity x permlevel x if_owner, rights
  read/write/create/delete/submit/cancel/export/print), module defaults from
  `metadata/permissions.yaml` via sync (inactive-not-delete), tenant
  `permission_rule` tighten-only intersection, permlevel 0 master switch,
  `can()`/`granted_permlevels`/`readable|writable_fields`, per-request
  `PermissionStore` cache, NOTIFY `meta_changed` triggers incl. permission
  tables (0021), platform-admin-gets-nothing.
- MISSING: rights amend, email, report, import, share, set_user_permissions
  (needed: `share` gates doc sharing); "reset to module default" action
  (deleting the tenant customization = reset; no endpoint yet).

## Record rules: EXISTS (`meta.record_rule` + tenant `record_rule`, ANDed,
  $user.id/tenant_id/roles, row rights read/write, hidden=404). No per-user
  link-value layer.

## User Permissions: MISSING entirely (no table, no compilation, no
  ignore-opt-out on link fields, no endpoints).

## Role/Module Profiles: MISSING entirely (no tables, no sync of assignment,
  navigation only filters by read grant + enabled modules).

## Document sharing: MISSING entirely (no `core.doc_share`, no list/get
  integration, no share right, no notification hookup to #54).

## Pages/reports/workspaces roles + nav filter: PARTIAL. Navigation filters
  by read grant + enabled modules; no per-entry `roles`, no module-profile
  blocking.

## Permission inspector: MISSING (no endpoint).

## Audit: EXISTS for role/user_role/meta.permission/meta.record_rule/
  meta.customization (0019 triggers -> audit.change_log). MISSING: triggers
  on the new tables (user_permission, profiles, doc_share); guardrails
  (last-Administrator protection; no-grant-above-own-unless-System-Manager).
  Cache: PermissionStore is per-request so no invalidation needed for the
  new per-request-loaded tables; compiled cache untouched by them.

## Slice 1 build order (this dispatch)
1. 0027: extend `meta.permission` rights (+sync, RIGHTS, schemas, docs).
2. 0028: `core.user_permission` + engine compilation + ignore opt-out +
   endpoints + tests.
3. 0029: role profiles + module profiles + enforcement + tests.
4. 0030: `core.doc_share` + enforcement + tests.
5. Inspector endpoint + guardrails + audit triggers + pgTAP.
