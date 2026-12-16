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

-- The acceptance checks, without the writes: the API locks the invitation,
-- runs these checks, then writes the membership through the engine's write
-- layer so the kernel write hooks run on it (issue #360). Only the
-- confirmed-email check needs identity."user", which the engine role cannot
-- read; the function is SECURITY DEFINER for that read alone. Returns the
-- invitation's tenant (also when the caller already accepted it); a
-- pre-existing account accepts only with a confirmed email.
-- Failures use the error codes the API maps: no_data_found (404),
-- insufficient_privilege (403), check_violation (400) — never another
-- tenant's details.
create or replace function core.check_invitation_acceptance(
  p_invitation_id uuid, p_user_id uuid, p_email text
)
returns uuid
language plpgsql security definer set search_path = '' as $$
declare
  v_inv core.invitation%ROWTYPE;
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
  -- Expiry is computed, never transitioned here: readers (list, resend)
  -- treat a past-due pending row as expired.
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
  return v_inv.tenant_id;
end $$;

revoke all on function core.check_invitation_acceptance(uuid, uuid, text) from public;
grant execute on function core.check_invitation_acceptance(uuid, uuid, text) to erp_engine;
