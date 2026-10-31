-- User management and invitations (issue #215). Forward-only (never edit 0001–0040).
--
-- Kernel user management on Supabase Auth (ARCHITECTURE.md §15.1): per-tenant
-- membership state (active flag, user type, per-user settings), server-side
-- invitations carrying the tenant plus the initial roles or profiles, the
-- last-administrator backstop for deactivation, and privileged identity
-- helpers (SECURITY DEFINER with a fixed search_path) for the rows the
-- engine role may never read directly (auth.users, auth.sessions,
-- auth.refresh_tokens).
--
-- Design notes (orchestrator decision for #215):
-- * Membership state lives in core.tenant_member, one row per
--   (tenant_id, user_id). Membership itself is still defined by
--   core.user_role rows; tenant_member rows are history (created with the
--   first grant, never deleted) and carry is_active, user_type
--   (system/portal) and the per-user settings (default company, language,
--   time zone). The per-request membership check (erp_core.db) additionally
--   requires is_active, so deactivation takes effect on the next request.
-- * Invitations are server-side rows (core.invitation). Supabase Auth sends
--   the invite email itself (Auth Admin API /invite); the accept call is
--   authenticated by the invitee's JWT and must match the invitation email,
--   so one tenant's invitation ids are useless to another tenant's users.
--   No plaintext token is generated or stored.
-- * GoTrue v2.188 (this stack) exposes no Admin API for listing or
--   revoking one user's sessions, so session listing/revocation runs
--   through the privileged helpers below (auth.sessions is readable, and
--   deleting a user's sessions cascades to their refresh tokens). Short
--   JWT access tokens stay valid until they expire, but the per-request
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

-- History, not lifecycle: every existing membership gets a row, and the
-- trigger below creates one with each future grant. Rows are never deleted
-- (deactivation flips is_active; removal keeps the row as the audit trail).
insert into core.tenant_member (tenant_id, user_id)
select distinct tenant_id, user_id from core.user_role
on conflict do nothing;

create or replace function core.ensure_tenant_member()
returns trigger language plpgsql set search_path = '' as $$
begin
  insert into core.tenant_member (tenant_id, user_id)
  values (NEW.tenant_id, NEW.user_id)
  on conflict do nothing;
  return NEW;
end $$;

create trigger trg_user_role_after_ensure_member
  after insert on core.user_role
  for each row execute function core.ensure_tenant_member();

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
  -- Resolved Supabase user once known (existing user invited to a second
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
-- 3. Last-administrator backstop for deactivation (extends #92's guard).
-- ---------------------------------------------------------------------------
-- Deactivating the last active holder of an admin role (Administrator or the
-- legacy Tenant Admin) would orphan the tenant exactly like deleting the
-- grant, so it fails the same way. Only the engine role is bound (owner
-- writes, migrations and test teardown bypass, like protect_last_administrator).
create or replace function core.protect_last_active_administrator()
returns trigger
language plpgsql set search_path = '' as $$
declare
  v_orphaned_role text;
begin
  if current_user <> 'erp_engine' then
    return NEW;
  end if;
  if NEW.is_active or not OLD.is_active then
    return NEW;
  end if;
  -- Per role lane: every admin role the user holds must keep another active
  -- holder in this tenant.
  select r.name into v_orphaned_role
  from core.role r
  join core.user_role ur on ur.role_id = r.id
  where ur.tenant_id = NEW.tenant_id
    and ur.user_id = NEW.user_id
    and r.name in ('Administrator', 'Tenant Admin')
    and not exists (
      select 1
      from core.user_role ur2
      join core.role r2 on r2.id = ur2.role_id
      left join core.tenant_member m2
        on m2.tenant_id = ur2.tenant_id and m2.user_id = ur2.user_id
      where ur2.tenant_id = NEW.tenant_id
        and r2.name = r.name
        and ur2.user_id <> NEW.user_id
        and coalesce(m2.is_active, true)
    )
  limit 1;
  if v_orphaned_role is not null then
    raise exception 'cannot deactivate the last % holder (tenant %)', v_orphaned_role, NEW.tenant_id
      using errcode = 'check_violation';
  end if;
  return NEW;
end $$;

create trigger trg_tenant_member_protect_last_administrator
  before update of is_active on core.tenant_member
  for each row execute function core.protect_last_active_administrator();

-- #92's grant guard covered the Administrator lane only; fresh tenants use
-- the legacy Tenant Admin role for their owner, so the same lane logic
-- applies to it. Behaviour for Administrator grants is unchanged.
create or replace function core.protect_last_administrator()
returns trigger
language plpgsql set search_path = '' as $$
declare
  v_admin_role text;
  v_admin_left boolean;
begin
  if current_user <> 'erp_engine' then
    if TG_OP = 'DELETE' then return OLD; else return NEW; end if;
  end if;
  select r.name into v_admin_role
  from core.role r
  where r.id = OLD.role_id and r.name in ('Administrator', 'Tenant Admin');
  if v_admin_role is null then
    if TG_OP = 'DELETE' then return OLD; else return NEW; end if;
  end if;
  if not exists (select 1 from core.tenant t where t.id = OLD.tenant_id) then
    if TG_OP = 'DELETE' then return OLD; else return NEW; end if;
  end if;
  select exists (
    select 1
    from core.user_role ur
    join core.role r on r.id = ur.role_id
    where ur.tenant_id = OLD.tenant_id
      and r.name = v_admin_role
      and not (
        ur.user_id = OLD.user_id
        and ur.role_id = OLD.role_id
        and ur.granted_via_profile_id is not distinct from OLD.granted_via_profile_id
      )
  ) into v_admin_left;
  if not v_admin_left then
    raise exception 'cannot remove the last % grant (tenant %)', v_admin_role, OLD.tenant_id
      using errcode = 'check_violation';
  end if;
  if TG_OP = 'DELETE' then return OLD; else return NEW; end if;
end $$;

-- ---------------------------------------------------------------------------
-- 4. Privileged identity helpers (SECURITY DEFINER, fixed search_path).
-- ---------------------------------------------------------------------------
-- The engine role has no grants on auth.* (and never will: RLS there is not
-- tenant-scoped), so directory reads and session revocation go through
-- these helpers. Each one scopes itself: directory reads filter by the
-- caller's app.tenant_id (set by the engine transaction), session helpers
-- touch exactly the user id passed in.

-- Resolve a Supabase user id by email (invite flow: is this address already
-- a user?). Executed by Tenant Admins only, through the users API.
--
-- plpgsql, like every helper below that touches auth.*: SQL-language bodies
-- are validated at creation, so they would hard-fail installation on
-- databases with a minimal Auth schema (the previous-release upgrade flow
-- installs onto a shimmed auth.users). plpgsql defers validation to the
-- first call, when the real schema is always present.
create or replace function core.find_auth_user_id_by_email(p_email text)
returns uuid
language plpgsql security definer set search_path = '' as $$
declare
  v_id uuid;
begin
  select id into v_id from auth.users where lower(email) = lower(p_email) limit 1;
  return v_id;
end $$;

-- Tenant member directory: one row per membership in the caller's tenant,
-- with the contact fields (email, last sign-in) the engine cannot read.
create or replace function core.list_tenant_users()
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
        where ur.tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid
          and ur.user_id = u.id
      ) s
    ), '{}'),
    coalesce((
      select array_agg(s.name order by s.name)
      from (
        select distinct rp.name
        from core.user_role_profile urp
        join core.role_profile rp on rp.id = urp.profile_id
        where urp.tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid
          and urp.user_id = u.id
      ) s
    ), '{}'),
    coalesce((
      select array_agg(s.name order by s.name)
      from (
        select distinct mp.name
        from core.user_module_profile ump
        join core.module_profile mp on mp.id = ump.profile_id
        where ump.tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid
          and ump.user_id = u.id
      ) s
    ), '{}'),
    au.last_sign_in_at,
    m.created_at,
    m.deactivated_at
  from core."user" u
  join auth.users au on au.id = u.id
  left join core.tenant_member m
    on m.tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid
    and m.user_id = u.id
  where exists (
    select 1 from core.user_role ur
    where ur.tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid
      and ur.user_id = u.id
  )
  order by au.email;
end $$;

-- Active sessions for one user (device listing the Admin API cannot
-- provide): empty when signed out everywhere or expired.
create or replace function core.list_user_sessions(p_user_id uuid)
returns table (
  session_id uuid,
  created_at timestamptz,
  refreshed_at timestamptz,
  not_after timestamptz,
  ip inet,
  user_agent text
)
language plpgsql security definer set search_path = '' as $$
begin
  return query
  select s.id, s.created_at, s.refreshed_at at time zone 'UTC', s.not_after, s.ip, s.user_agent
  from auth.sessions s
  where s.user_id = p_user_id
    and (s.not_after is null or s.not_after > now())
  order by s.created_at desc;
end $$;

-- Global sign-out for one user: delete their sessions (refresh tokens
-- cascade via auth.sessions) plus any orphan refresh-token rows, so stolen
-- tokens stop working. Short access JWTs are rejected separately by the
-- per-request membership/is_active check.
create or replace function core.revoke_user_sessions(p_user_id uuid)
returns integer
language plpgsql security definer set search_path = '' as $$
declare
  v_sessions integer;
  v_tokens integer;
begin
  delete from auth.sessions where user_id = p_user_id;
  get diagnostics v_sessions = row_count;
  delete from auth.refresh_tokens where user_id = p_user_id::text;
  get diagnostics v_tokens = row_count;
  return v_sessions + v_tokens;
end $$;

-- Accept an invitation: the caller proves ownership of the invited address
-- with their verified JWT email (p_email). The function sets the tenant
-- context itself (the accepter may not be a member of any tenant yet), so
-- forced RLS and the audit trigger see an attributable tenant.
create or replace function core.accept_invitation(
  p_invitation_id uuid, p_user_id uuid, p_email text
)
returns uuid
language plpgsql security definer set search_path = '' as $$
declare
  v_inv core.invitation%ROWTYPE;
  v_role_id uuid;
begin
  select * into v_inv from core.invitation where id = p_invitation_id;
  if not found then
    raise exception 'unknown invitation'
      using errcode = 'no_data_found';
  end if;
  if lower(v_inv.email) <> lower(p_email) then
    raise exception 'invitation was issued to a different email address'
      using errcode = 'insufficient_privilege';
  end if;
  if v_inv.status = 'revoked' then
    raise exception 'invitation was revoked'
      using errcode = 'check_violation';
  end if;
  if v_inv.status = 'accepted' then
    if v_inv.auth_user_id is not distinct from p_user_id then
      return v_inv.tenant_id;
    end if;
    raise exception 'invitation was already accepted'
      using errcode = 'check_violation';
  end if;
  -- Expiry is computed, never transitioned here: the raise rolls the
  -- caller's transaction back, so a flip would never persist. Readers
  -- (list, resend) treat a past-due pending row as expired.
  if v_inv.status = 'expired' or v_inv.expires_at <= now() then
    raise exception 'invitation has expired'
      using errcode = 'check_violation';
  end if;
  -- Attributable context for RLS and the audit trigger (see above).
  perform set_config('app.tenant_id', v_inv.tenant_id::text, true);
  perform set_config('app.user_id', p_user_id::text, true);
  -- The user row (one per auth account) plus membership state; a
  -- re-invited deactivated user is reactivated by accepting.
  insert into core."user" (id, active_tenant_id) values (p_user_id, v_inv.tenant_id)
  on conflict (id) do update set active_tenant_id = excluded.active_tenant_id;
  insert into core.tenant_member (tenant_id, user_id)
  values (v_inv.tenant_id, p_user_id)
  on conflict (tenant_id, user_id) do update
    set is_active = true, user_type = v_inv.user_type,
        deactivated_at = null, deactivated_by = null;
  -- Initial grants: direct roles first (missing roles are skipped), then
  -- the profiles (their sync triggers add the derived role rows).
  for v_role_id in select unnest(coalesce(v_inv.role_ids, '{}')) loop
    insert into core.user_role (tenant_id, user_id, role_id)
    select v_inv.tenant_id, p_user_id, v_role_id
    where exists (select 1 from core.role r where r.id = v_role_id and r.tenant_id = v_inv.tenant_id)
    on conflict do nothing;
  end loop;
  if v_inv.role_profile_id is not null
    and exists (select 1 from core.role_profile rp
                where rp.id = v_inv.role_profile_id and rp.tenant_id = v_inv.tenant_id) then
    insert into core.user_role_profile (tenant_id, user_id, profile_id)
    values (v_inv.tenant_id, p_user_id, v_inv.role_profile_id)
    on conflict do nothing;
  end if;
  if v_inv.module_profile_id is not null
    and exists (select 1 from core.module_profile mp
                where mp.id = v_inv.module_profile_id and mp.tenant_id = v_inv.tenant_id) then
    insert into core.user_module_profile (tenant_id, user_id, profile_id)
    values (v_inv.tenant_id, p_user_id, v_inv.module_profile_id)
    on conflict do nothing;
  end if;
  -- The join must leave a usable membership: when every invited role was
  -- deleted meanwhile, accepting would strand the user with no access, so
  -- the invitation fails instead and an admin can re-invite.
  if not exists (select 1 from core.user_role
                   where tenant_id = v_inv.tenant_id and user_id = p_user_id) then
    raise exception 'invitation no longer grants any role in this tenant'
      using errcode = 'check_violation';
  end if;
  update core.invitation
  set status = 'accepted', accepted_at = now(), auth_user_id = p_user_id
  where id = v_inv.id;
  return v_inv.tenant_id;
end $$;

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
-- 5. RLS (forced, tenant-scoped, engine-only) + audit.
-- ---------------------------------------------------------------------------
alter table core.tenant_member enable row level security;
alter table core.tenant_member force row level security;
create policy tenant_isolation on core.tenant_member
  for all to erp_engine
  using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
  with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);

alter table core.invitation enable row level security;
alter table core.invitation force row level security;
create policy tenant_isolation on core.invitation
  for all to erp_engine
  using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
  with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);

grant usage on schema core to erp_engine;
grant select, insert, update on core.tenant_member to erp_engine;
grant select, insert, update on core.invitation to erp_engine;
revoke all on core.tenant_member, core.invitation from public, anon, authenticated;

revoke all on function core.ensure_tenant_member() from public, anon, authenticated;
revoke all on function core.protect_last_active_administrator() from public, anon, authenticated;
revoke all on function core.find_auth_user_id_by_email(text) from public, anon, authenticated;
revoke all on function core.list_tenant_users() from public, anon, authenticated;
revoke all on function core.list_user_sessions(uuid) from public, anon, authenticated;
revoke all on function core.revoke_user_sessions(uuid) from public, anon, authenticated;
revoke all on function core.accept_invitation(uuid, uuid, text) from public, anon, authenticated;
revoke all on function core.my_pending_invitations(text) from public, anon, authenticated;
grant execute on function core.ensure_tenant_member() to erp_engine;
grant execute on function core.protect_last_active_administrator() to erp_engine;
grant execute on function core.find_auth_user_id_by_email(text) to erp_engine;
grant execute on function core.list_tenant_users() to erp_engine;
grant execute on function core.list_user_sessions(uuid) to erp_engine;
grant execute on function core.revoke_user_sessions(uuid) to erp_engine;
grant execute on function core.accept_invitation(uuid, uuid, text) to erp_engine;
grant execute on function core.my_pending_invitations(text) to erp_engine;

create trigger audit_change after insert or update or delete on core.tenant_member
  for each row execute function audit.log_change();
create trigger audit_change after insert or update or delete on core.invitation
  for each row execute function audit.log_change();
