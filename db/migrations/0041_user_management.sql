-- User management and invitations (issue #215). Forward-only (never edit 0001–0040).
--
-- Kernel user management on the identity schema (ARCHITECTURE.md §15.1): per-tenant
-- membership state (active flag, user type, per-user settings), server-side
-- invitations carrying the tenant plus the initial roles or profiles, and
-- privileged identity
-- helpers (SECURITY DEFINER with a fixed search_path) for the rows the
-- engine role may never read directly (identity."user", identity.session).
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
-- * Session listing and revocation inside engine transactions run
--   through the privileged helpers below (identity.session holds the
--   sidecar's sessions; deleting them ends every refresh). Short JWT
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

-- ---------------------------------------------------------------------------
-- 4. Privileged identity helpers (SECURITY DEFINER, fixed search_path).
-- ---------------------------------------------------------------------------
-- The engine role has no grants on identity.* (and never will: the identity
-- tables are not tenant data), so directory reads and session revocation go
-- through these helpers. Each one scopes itself: directory reads filter by
-- the tenant id the engine passes in, session helpers touch exactly the
-- user id passed in.

-- Resolve an identity user id by email (invite flow: is this address
-- already a user?). Executed by Tenant Admins only, through the users API.
--
-- plpgsql, like every helper below that touches identity.*: SQL-language
-- bodies are validated at creation, and the identity tables are created
-- later (0069_identity.sql). plpgsql defers validation to the first call,
-- when the schema is always present.
create or replace function core.find_auth_user_id_by_email(p_email text)
returns uuid
language plpgsql security definer set search_path = '' as $$
declare
  v_id uuid;
begin
  select id into v_id from identity."user" where lower(email) = lower(p_email) limit 1;
  return v_id;
end $$;

-- Tenant member directory: one row per membership in p_tenant_id,
-- with the contact fields (email, last sign-in) the engine cannot read.
create or replace function core.list_tenant_users(p_tenant_id uuid)
returns table (
  user_id uuid,
  email text,
  display_name text,
  is_active boolean,
  user_type text,
  roles text[],
  role_profiles text[],
  module_profiles text[],
  last_sign_in_at timestamptz,
  member_since timestamptz,
  deactivated_at timestamptz
)
language plpgsql security definer set search_path = '' as $$
begin
  return query
  select
    u.id,
    au.email::text,
    u.display_name,
    coalesce(m.is_active, true),
    coalesce(m.user_type, 'system'),
    coalesce((
      select array_agg(s.name order by s.name)
      from (
        select distinct r.name
        from core.user_role ur
        join core.role r on r.id = ur.role_id
        where ur.tenant_id = p_tenant_id
          and ur.user_id = u.id
      ) s
    ), '{}'),
    coalesce((
      select array_agg(s.name order by s.name)
      from (
        select distinct rp.name
        from core.user_role_profile urp
        join core.role_profile rp on rp.id = urp.profile_id
        where urp.tenant_id = p_tenant_id
          and urp.user_id = u.id
      ) s
    ), '{}'),
    coalesce((
      select array_agg(s.name order by s.name)
      from (
        select distinct mp.name
        from core.user_module_profile ump
        join core.module_profile mp on mp.id = ump.profile_id
        where ump.tenant_id = p_tenant_id
          and ump.user_id = u.id
      ) s
    ), '{}'),
    au.last_sign_in_at,
    m.created_at,
    m.deactivated_at
  from core."user" u
  join identity."user" au on au.id = u.id
  left join core.tenant_member m
    on m.tenant_id = p_tenant_id
    and m.user_id = u.id
  where exists (
    select 1 from core.user_role ur
    where ur.tenant_id = p_tenant_id
      and ur.user_id = u.id
  )
  order by au.email;
end $$;

-- Active sessions for one user (device listing for the admin screen):
-- empty when signed out everywhere or expired. The session token itself
-- is never returned.
create or replace function core.list_user_sessions(p_user_id uuid)
returns table (
  session_id uuid,
  created_at timestamptz,
  refreshed_at timestamptz,
  not_after timestamptz,
  ip text,
  user_agent text
)
language plpgsql security definer set search_path = '' as $$
begin
  return query
  select s.id, s.created_at, s.updated_at, s.expires_at, s.ip_address, s.user_agent
  from identity.session s
  where s.user_id = p_user_id
    and s.expires_at > now()
  order by s.created_at desc;
end $$;

-- Global sign-out for one user: delete their sessions, so no new access
-- token can be minted from them. Short access JWTs are rejected separately
-- by the per-request membership/is_active check.
create or replace function core.revoke_user_sessions(p_user_id uuid)
returns integer
language plpgsql security definer set search_path = '' as $$
declare
  v_sessions integer;
begin
  delete from identity.session where user_id = p_user_id;
  get diagnostics v_sessions = row_count;
  return v_sessions;
end $$;

-- Accepting an invitation is checked by core.check_invitation_acceptance
-- (0042) and written by the API through the engine's write layer (#360).

-- Pending invitations for one email address (the accept page lists them for
-- the signed-in user, whatever tenant they currently belong to).
create or replace function core.my_pending_invitations(p_email text)
returns table (
  invitation_id uuid,
  tenant_id uuid,
  tenant_name text,
  tenant_slug text,
  roles text[],
  role_profile_name text,
  user_type text,
  expires_at timestamptz,
  created_at timestamptz
)
language plpgsql security definer set search_path = '' as $$
begin
  return query
  select
    i.id,
    i.tenant_id,
    t.name,
    t.slug,
    coalesce((
      select array_agg(r.name order by r.name)
      from unnest(i.role_ids) as rid
      join core.role r on r.id = rid and r.tenant_id = i.tenant_id
    ), '{}'),
    rp.name,
    i.user_type,
    i.expires_at,
    i.created_at
  from core.invitation i
  join core.tenant t on t.id = i.tenant_id
  left join core.role_profile rp on rp.id = i.role_profile_id
  where lower(i.email) = lower(p_email)
    and i.status = 'pending'
    and i.expires_at > now()
  order by i.created_at desc;
end $$;

-- ---------------------------------------------------------------------------
-- 5. Grants (engine-only) + audit.
-- ---------------------------------------------------------------------------

grant usage on schema core to erp_engine;
grant select, insert, update on core.tenant_member to erp_engine;
grant select, insert, update on core.invitation to erp_engine;
revoke all on core.tenant_member, core.invitation from public;

revoke all on function core.find_auth_user_id_by_email(text) from public;
revoke all on function core.list_tenant_users(uuid) from public;
revoke all on function core.list_user_sessions(uuid) from public;
revoke all on function core.revoke_user_sessions(uuid) from public;
revoke all on function core.my_pending_invitations(text) from public;
grant execute on function core.find_auth_user_id_by_email(text) to erp_engine;
grant execute on function core.list_tenant_users(uuid) to erp_engine;
grant execute on function core.list_user_sessions(uuid) to erp_engine;
grant execute on function core.revoke_user_sessions(uuid) to erp_engine;
grant execute on function core.my_pending_invitations(text) to erp_engine;

create trigger audit_change after insert or update or delete on core.tenant_member
  for each row execute function audit.log_change();
create trigger audit_change after insert or update or delete on core.invitation
  for each row execute function audit.log_change();
