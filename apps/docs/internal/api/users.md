---
title: "Users and invitations"
---

# Users and invitations (`ARCHITECTURE.md` §15.1)

Kernel user management lives in the platform, not a module: the tenant
directory, the invitation lifecycle, deactivation, sessions, and the
self-service profile (`apps/api/src/erp_api/users.py`).

## Threat model: the email claim proves nothing

A verified JWT email proves the token signature, not that the address
belongs to the holder. With open sign-up and no email verification on
the auth sidecar (`AUTH_SIGNUP_ENABLED=true` with
`AUTH_REQUIRE_EMAIL_VERIFICATION=false`), anyone can register anyone else's address, receive a session for it, and
— before this fix — accept an invitation issued to that address and join
the tenant with its roles.

Two layers, both fail-closed:

1. **Configuration gate** (`_require_safe_invitations`, cached 60 s
   reads of the sidecar's `GET /internal/v1/config`): invitation
   creation, resend, pending listing, and acceptance all refuse with `409
invitations_unsafe_auth_configuration` unless sign-up is disabled
   (`AUTH_SIGNUP_ENABLED=false`) or email verification is required
   (`AUTH_REQUIRE_EMAIL_VERIFICATION=true`). Unreadable configuration
   refuses too. Both defaults are safe.
2. **Per-invitation ownership** (`preexisting_auth_user` + the confirmed
   check in `erp_core.kernel.invitations.check_invitation_acceptance`): when
   the invited address already had an identity user at creation, acceptance
   additionally requires that account's `email_verified`, as the sidecar
   reports it.
   Accounts provisioned by the invite itself postdate it and skip the
   check; their owner proves the address on the accept-invitation page by
   choosing a password, which also marks it verified.

## Data model

- `core.tenant_member` — one row per (tenant, user): `is_active`,
  `user_type` (`system`/`portal`), per-user settings (`default_company_id`,
  `language`, `time_zone`), deactivation audit (`deactivated_at`,
  `deactivated_by`). Membership itself is still defined by
  `core.user_role` rows; this table is state and history (rows are never
  deleted, and a write hook creates one with every grant). The per-request
  check (`erp_core.db.require_open_membership`) asks with one query whether the
  member is active and the tenant open, so deactivating and
  [suspending](/deployment/suspending-a-company) take effect on the next
  request, without the sign-in service; `core.user` stays global (display
  name, language/time zone live on the membership instead).
- `core.invitation` — tenant, normalized-lowercase email, `role_ids`,
  optional role/module profile, `user_type`, `status`
  (`pending`/`accepted`/`revoked`/`expired`), `auth_user_id` (only once a
  `core.user` row exists — the FK points there), `expires_at` (7 days).
- `core.user.id` is the sidecar's identity user id. The identity user lives
  in the sign-in service's own database
  ([ADR 0012](../adr/0012-identity-database.md)), so there is no foreign key:
  the kernel write hook `require_identity_user`
  (`erp_core.kernel.access_guards`) refuses a `core.user` insert whose id
  the sidecar does not know. Nothing cascades: deleting the identity user in
  the sidecar leaves the kernel rows, which are removed explicitly.
  One pending row per (tenant, email) (`uq_invitation_pending_email`):
  re-inviting refreshes the row. No token is generated or stored; the
  accept call is authenticated by the invitee's verified JWT email.

## Sign-in data (`erp_core.identity`)

Identity data lives in the sign-in service's own database, which no backend
component connects to ([ADR 0012](../adr/0012-identity-database.md)). The
engine reads it through the `IdentityDirectory` (`get_identity_directory()`;
in production `SidecarIdentityDirectory` on the sidecar's internal API, in
tests `erp_core.testing.identity.DatabaseIdentityDirectory`): `user(id)`,
`users(ids)`, `find_user_id_by_email(email)` (case-insensitive),
`list_sessions(user_id)` (active sessions, newest first, never the token)
and `revoke_sessions(user_id)` (the revoked count; 0 for an unknown user).
An answer the engine cannot read (wrong shape, bad id or timestamp, a 404
without `unknown_user`) raises `IntegrationError`, never an empty answer.
The rules that were SQL helpers until issue #362 are Python, each with a
test that fails when the rule is removed:

- `erp_core.kernel.directory.list_tenant_users(conn, tenant_id)` — the
  tenant's directory: users holding a role in that tenant, with that
  tenant's roles and profiles only, `is_active` and `user_type` from the
  membership (defaults true and `system`), email and last sign-in from the
  directory; members without an identity user are left out; ordered by
  email.
- `find_user_id_by_email` — resolve an identity user id by email (formerly
  `core.find_auth_user_id_by_email`).
- `list_sessions` / `revoke_sessions` — the sidecar's `GET
/users/{id}/sessions` and `POST /users/{id}/revoke-sessions`. Access
  tokens stay cryptographically valid until expiry (1 h) but fail the
  per-request check immediately after deactivation.
- `erp_core.kernel.invitations.check_invitation_acceptance` — an unknown
  invitation is not found (404), another email is forbidden (403), a
  revoked or expired one (status, or `expires_at` passed) or one accepted
  by someone else is refused (400), one the caller already accepted
  returns its tenant (a harmless replay), and a pre-existing account needs
  a verified email (403). It writes nothing. The accept route locks the
  invitation, runs these checks, attributes the audit rows to the invitee
  (`audit_actor`, the kernel audit hook), then writes through the engine's
  write layer: the user row, the reactivated membership, the direct grants
  and the profiles (missing roles and profiles are skipped; the
  role-profile assignment syncs its grants through the kernel hook; zero
  effective grants fail the accept with 400), and the accepted status.

An invitee's own pending invitations are read in Python too:
`erp_core.kernel.invitations.pending_invitations` (and
`count_pending_invitations`) return the pending, unexpired rows for one
email, whatever tenant the caller belongs to (formerly
`core.my_pending_invitations`, issue #362).

## Guardrails

- Invitation creation is capped at 20 per tenant per rolling hour (429
  beyond) so the endpoint cannot be used as a mail cannon.

Kernel write hooks (`erp_core.kernel.access_guards`, issue #360) guard
the administrators on every write through the write layer (API, CLI,
platform, worker), whatever the component, with one rule: every admin
role (`Administrator`, `Tenant Admin`) a change touches keeps a grant held
by an active member. Each refusal answers 400 _The last administrator
cannot be deactivated, removed or demoted_. The rule covers:

- deactivating a holder;
- removing a grant, or moving it to another user or role, whether direct
  or derived from a role profile (unassigning the profile, or dropping the
  role from its bundle);
- deleting a role profile or a user, whose foreign keys cascade their
  grants (per tenant, for a user).

These checks lock the tenant's admin role rows before they count, so two
concurrent changes that each leave one administrator serialize and the
second fails. The membership routes take that lock first, before any other
row lock (as does the role-profile configuration kind), so they queue
instead of deadlocking on each other; a deadlock or serialization failure
that still reaches the API answers a retryable 409. The first grant in a
tenant also creates the user's `core.tenant_member` row through a kernel
hook. A role that no active member holds (every holder deactivated) is not
held to the rule: losing another grant does not make it worse.

## Auth sidecar admin client (`erp_api/auth_admin.py`)

One shared httpx client for the sidecar's engine-only internal API
(`AUTH_INTERNAL_URL` + `/internal/v1` on the sidecar's private internal
listener, bearer `AUTH_INTERNAL_SECRET`, never logged; see [Auth sidecar](../auth-sidecar.md)): `invite_user`
(`POST /invitations`, provisions the user and mails the set-password
link; answers 503 and creates nothing without SMTP, and the API then
provisions without email through `create_user` and reports the
invitation as pending but undelivered), `create_user`, `auth_config`,
`get_user`, `update_user`, `delete_user`, `send_recovery_email` (for
force-reset, link to `/reset-password?token=…`) and `revoke_sessions`.
`apps/api/tests/test_sidecar_contract.py` runs this client and the directory
against a real sidecar. Other tests inject a fake via `set_admin_client`; `platform.py` reuses the same
client (its `set_auth_user_creator` seam is unchanged).

Self-service `POST /profile/sign-out-everywhere` revokes all of the
caller's sessions through the sidecar; an admin's sign-out of another user
goes through the identity directory's `revoke_sessions` (the sidecar's `POST
/users/{id}/revoke-sessions`). Deactivating and removing a member don't call the
sidecar at all. They send the job `core.end_sessions` in their own transaction
(`erp_core.kernel.session_end`): the worker ends the sessions the person
had at that moment, unless they still work in another tenant (a suspended one
counts), and tries every minute while the sidecar is
away. The per-request check is what keeps the member out. Profile password
changes need the current password and sign out other devices; email
changes are two-step (a confirmation mail to the current address, then a
verification link to the new one, which applies the change).

## Endpoints

Tenant Admin: `GET /users` (search/status/type), `GET
/users/assignables`, `GET/PATCH/DELETE /users/{id}`, `POST
/users/{id}/deactivate|reactivate|sign-out|force-password-reset`, `GET
/users/{id}/sessions`, `POST /users/invite`, `GET /invitations`,
`POST /invitations/{id}/resend|revoke`. Self-service: `GET/PATCH
/profile`, `POST /profile/sign-out-everywhere`, `GET
/invitations/pending`, `POST /invitations/accept` (verified JWT, no
tenant claim required). Non-admin reads of other members, and every
cross-tenant id, are 403/404; isolation is proved in
`test_isolation.py` and `test_users.py`.
