-- Invitation acceptance requires proven email ownership (issue #215,
-- follow-up to 0041).
--
-- A verified JWT email proves the token signature, not that the address
-- belongs to the holder: with open sign-up and email auto-confirm anyone
-- can hold any address. The API already refuses all invitation work while
-- the Auth configuration is unsafe; this migration adds the second layer:
-- when the invitation was created for an address that already had a
-- identity user (``preexisting_auth_user``), acceptance additionally
-- requires that account's email to be confirmed. Accounts provisioned by
-- the invite itself are unaffected (they postdate the invitation).
set lock_timeout = '5s';

-- True when the invited address already had an identity user at creation.
-- Set once by the API on insert; never flipped by resends or refreshes, so
-- a re-invited provisioned account keeps its original (safe) value.
alter table core.invitation
  add column preexisting_auth_user boolean not null default false;

-- Same guardrail, extended: a pre-existing account accepts only with a
-- confirmed email. Failure uses insufficient_privilege (403), like the
-- wrong-email case — never another tenant's details.
create or replace function core.accept_invitation(
  p_invitation_id uuid, p_user_id uuid, p_email text
)
returns uuid
language plpgsql security definer set search_path = '' as $$
declare
  v_inv core.invitation%ROWTYPE;
  v_role_id uuid;
  v_email_verified boolean;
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
  -- Proven ownership for pre-existing accounts: whoever holds the address
  -- must have confirmed it through the auth sidecar (an attacker who merely
  -- registered the address cannot). Accounts the invite itself provisioned
  -- postdate the invitation and skip this check.
  if v_inv.preexisting_auth_user then
    select u.email_verified into v_email_verified
    from identity."user" u where u.id = p_user_id;
    if v_email_verified is not true then
      raise exception 'this account''s email address is not confirmed'
        using errcode = 'insufficient_privilege';
    end if;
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
