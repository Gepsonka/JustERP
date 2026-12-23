-- User management and invitations (issue #215). Forward-only (never edit 0001–0040).
--
-- Kernel user management (ARCHITECTURE.md §15.1): per-tenant membership
-- state (active flag, user type, per-user settings) and server-side
-- invitations carrying the tenant plus the initial roles or profiles. The
-- identity rows (users, sessions) belong to the sign-in service and live in
-- its own database (issue #362).
--
-- Design notes (orchestrator decision for #215):
-- * Membership state lives in core.tenant_member, one row per
--   (tenant_id, user_id). Membership itself is still defined by
--   core.user_role rows; tenant_member rows are history (created with the
--   first grant by a kernel write hook, issue #360; never deleted) and carry is_active, user_type
--   (system/portal) and the per-user settings (default company, language,
--   time zone). The per-request membership check (erp_core.db) additionally
--   requires is_active, so deactivation takes effect on the next request.
-- * Invitations are server-side rows (core.invitation). The auth sidecar
--   sends the invite email itself (internal /invitations); the accept call is
--   authenticated by the invitee's JWT and must match the invitation email,
--   so one tenant's invitation ids are useless to another tenant's users.
--   No plaintext token is generated or stored.
-- * Session listing and revocation go through the sign-in service's
--   internal API (deleting a user's sessions ends every refresh). Short JWT
--   access tokens stay valid until they expire, but the per-request
--   membership/is_active check rejects them immediately.
set lock_timeout = '5s';

-- ---------------------------------------------------------------------------
-- 1. core.tenant_member: per-(tenant, user) membership state and settings.
-- ---------------------------------------------------------------------------
create table core.tenant_member (
  tenant_id uuid not null constraint fk_tenant_member_tenant_id references core.tenant (id) on delete cascade,
  user_id uuid not null constraint fk_tenant_member_user_id references core."user" (id) on delete cascade,
  is_active boolean not null default true,
  user_type text not null default 'system'
    constraint ck_tenant_member_user_type check (user_type in ('system', 'portal')),
  -- Per-user settings (issue #215): the default company is an opaque
  -- reference to the company entity (owned by a module, so no FK here);
  -- language is a BCP-47 tag, time_zone an IANA name (length-checked here,
  -- validated by the API).
  default_company_id uuid,
  language text constraint ck_tenant_member_language_length check (char_length(language) between 2 and 16),
  time_zone text constraint ck_tenant_member_time_zone_length check (char_length(time_zone) between 1 and 64),
  deactivated_at timestamptz,
  deactivated_by uuid constraint fk_tenant_member_deactivated_by references core."user" (id) on delete set null,
  created_at timestamptz not null default now(),
  constraint pk_tenant_member primary key (tenant_id, user_id),
  constraint ck_tenant_member_deactivated_consistent check (
    (is_active and deactivated_at is null) or (not is_active and deactivated_at is not null)
  )
);
create index ix_tenant_member_user_id on core.tenant_member (user_id);

-- History, not lifecycle: the first grant in a tenant creates the row (a
-- kernel write hook, erp_core.kernel.access_guards, issue #360). Rows are
-- never deleted (deactivation flips is_active; removal keeps the row as the
-- audit trail).

-- ---------------------------------------------------------------------------
-- 2. core.invitation: server-side invitation rows.
-- ---------------------------------------------------------------------------
create table core.invitation (
  id uuid constraint pk_invitation primary key default core.uuid_v7(),
  tenant_id uuid not null constraint fk_invitation_tenant_id references core.tenant (id) on delete cascade,
  email text not null constraint ck_invitation_email_length check (char_length(email) between 3 and 320),
  -- Initial grants, resolved at accept time (missing roles are skipped, so
  -- deleting a role never breaks an outstanding invitation).
  role_ids uuid[] not null default '{}',
  role_profile_id uuid constraint fk_invitation_role_profile_id references core.role_profile (id) on delete set null,
  module_profile_id uuid constraint fk_invitation_module_profile_id references core.module_profile (id) on delete set null,
  user_type text not null default 'system'
    constraint ck_invitation_user_type check (user_type in ('system', 'portal')),
  status text not null default 'pending'
    constraint ck_invitation_status check (status in ('pending', 'accepted', 'revoked', 'expired')),
  -- Resolved identity user once known (existing user invited to a second
  -- tenant, or the accepter). Never exposed outside the tenant.
  auth_user_id uuid constraint fk_invitation_auth_user_id references core."user" (id) on delete set null,
  invited_by uuid constraint fk_invitation_invited_by references core."user" (id) on delete set null,
  expires_at timestamptz not null default (now() + interval '7 days'),
  accepted_at timestamptz,
  revoked_at timestamptz,
  created_at timestamptz not null default now(),
  constraint ck_invitation_terminal_timestamps check (
    (status <> 'accepted' or accepted_at is not null)
    and (status <> 'revoked' or revoked_at is not null)
  )
);
create index ix_invitation_tenant_id on core.invitation (tenant_id);
create index ix_invitation_tenant_email on core.invitation (tenant_id, email);
-- One outstanding invitation per (tenant, email): re-inviting refreshes the
-- same row instead of spamming parallel invites.
create unique index uq_invitation_pending_email on core.invitation (tenant_id, email)
  where status = 'pending';

-- ---------------------------------------------------------------------------
-- 3. Last-administrator backstop for deactivation: a kernel write hook
--    (erp_core.kernel.access_guards, issue #360).
-- ---------------------------------------------------------------------------

-- Identity facts (email, last sign-in, sessions) live in the sign-in
-- service's own database since issue #362: the engine reads them through
-- its internal API (erp_core.identity). Accepting an invitation is checked
-- in Python (erp_core.kernel.invitations) and written through the engine's
-- write layer (#360).

-- ---------------------------------------------------------------------------
-- 5. Grants (engine-only) + audit.
-- ---------------------------------------------------------------------------

revoke all on core.tenant_member, core.invitation from public;
