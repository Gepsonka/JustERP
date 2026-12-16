---
title: "Users and invitations"
---

# Users and invitations (`ARCHITECTURE.md` §15.1)

Kernel user management lives in the platform, not a module: the tenant
directory, the invitation lifecycle, deactivation, sessions, and the
self-service profile (`apps/api/src/erp_api/users.py`, migration `0041`).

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
   check in `core.accept_invitation`): when the invited address already
   had an identity user at creation, acceptance additionally requires
   that account's `identity.user.email_verified` (migration `0042`).
   Accounts provisioned by the invite itself postdate it and skip the
   check; their owner proves the address on the accept-invitation page by
   choosing a password, which also marks it verified.

## Data model

- `core.tenant_member` — one row per (tenant, user): `is_active`,
  `user_type` (`system`/`portal`), per-user settings (`default_company_id`,
  `language`, `time_zone`), deactivation audit (`deactivated_at`,
  `deactivated_by`). Membership itself is still defined by
  `core.user_role` rows; this table is state and history (rows are never
  deleted, and a trigger creates one with every grant). The per-request
  membership check (`erp_core.db`) requires `is_active`, so deactivation
  takes effect on the next request; `core.user` stays global (display
  name, language/time zone live on the membership instead).
- `core.invitation` — tenant, normalized-lowercase email, `role_ids`,
  optional role/module profile, `user_type`, `status`
  (`pending`/`accepted`/`revoked`/`expired`), `auth_user_id` (only once a
  `core.user` row exists — the FK points there), `expires_at` (7 days).
  One pending row per (tenant, email) (`uq_invitation_pending_email`):
  re-inviting refreshes the row. No token is generated or stored; the
  accept call is authenticated by the invitee's verified JWT email.

## Privileged helpers (all `SECURITY DEFINER`, fixed `search_path`)

The engine role has no grants on `identity.*` (the auth sidecar's
tables), so directory reads and session management go through helpers
that scope themselves:

- `core.list_tenant_users(tenant_id)` — directory rows for the caller's tenant
  (passed by the engine), with email and last sign-in from `identity.user` and
  `identity.session`.
- `core.find_auth_user_id_by_email(text)` — resolve an identity user id
  by email.
- `core.list_user_sessions(uuid)` — active rows from `identity.session`.
- `core.revoke_user_sessions(uuid)` — delete every `identity.session` row
  of the user; returns the revoked count. Access tokens stay
  cryptographically valid until expiry (1 h) but fail the per-request
  check immediately after deactivation.
- `core.accept_invitation(uuid, uuid, text)` — validates status, expiry,
  and email match, then creates the user row, reactivates the membership,
  grants roles/profiles (missing roles are skipped; zero effective grants
  fail the accept), and marks the invitation accepted. The writes are
  audited by the kernel audit hook when they go through the write layer.
- `core.my_pending_invitations(text)` — pending rows for one email,
  whatever tenant the caller belongs to.

The helpers that touch `identity.*` are written in plpgsql on purpose:
SQL-language bodies are validated at creation, and the identity tables
are created later, by `0069_identity.sql`; plpgsql defers validation to
the first call.

## Guardrails

- `core.protect_last_active_administrator` — deactivating the last active
  holder of an admin role (`Administrator`, `Tenant Admin`) fails.
- `core.protect_last_administrator` (#92, extended) — removing the last
  grant of either admin lane fails the same way. Only the engine role is
  bound; owner writes bypass.
- Invitation creation is capped at 20 per tenant per rolling hour (429
  beyond) so the endpoint cannot be used as a mail cannon.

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
Tests inject a fake via `set_admin_client`; `platform.py` reuses the same
client (its `set_auth_user_creator` seam is unchanged).

Self-service `POST /profile/sign-out-everywhere` revokes all of the
caller's sessions through the sidecar; admin sign-out and deactivation of
another user go through `core.revoke_user_sessions`. Profile password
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
