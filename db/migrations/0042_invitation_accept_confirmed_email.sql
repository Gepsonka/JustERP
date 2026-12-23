-- Invitation acceptance requires proven email ownership (issue #215,
-- follow-up to 0041).
--
-- A verified JWT email proves the token signature, not that the address
-- belongs to the holder: with open sign-up and email auto-confirm anyone
-- can hold any address. The API already refuses all invitation work while
-- the Auth configuration is unsafe; this column adds the second layer:
-- when the invitation was created for an address that already had an
-- identity user (``preexisting_auth_user``), acceptance additionally
-- requires that account's email to be confirmed (checked in Python since
-- issue #362, erp_core.kernel.invitations). Accounts provisioned by the
-- invite itself are unaffected (they postdate the invitation).
set lock_timeout = '5s';

-- True when the invited address already had an identity user at creation.
-- Set once by the API on insert; never flipped by resends or refreshes, so
-- a re-invited provisioned account keeps its original (safe) value.
alter table core.invitation
  add column preexisting_auth_user boolean not null default false;
