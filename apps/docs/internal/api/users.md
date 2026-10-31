---
title: "Users and invitations"
---

# Users and invitations (`ARCHITECTURE.md` §15.1)

Kernel user management lives in the platform, not a module: the tenant
directory, the invitation lifecycle, deactivation, sessions, and the
self-service profile (`apps/api/src/erp_api/users.py`, migration `0041`).

## Threat model: the email claim proves nothing

A verified JWT email proves the token signature, not that the address
belongs to the holder. With open sign-up and email auto-confirm (`[auth]
`enable_signup = true`` with the default `mailer_autoconfirm = true`),
anyone can register anyone else's address, receive a session for it, and
— before this fix — accept an invitation issued to that address and join
the tenant with its roles.

Two layers, both fail-closed:

1. **Configuration gate** (`_require_safe_invitations`, cached 60 s
   reads of `GET /auth/v1/settings`): invitation creation, resend,
   pending listing, and acceptance all refuse with `409
invitations_unsafe_auth_configuration` unless sign-up is disabled
   (`disable_signup`) or auto-confirm is off (`mailer_autoconfirm`).
   Unreadable settings refuse too. The shipped `supabase/config.toml`
   disables sign-up and requires confirmations.
2. **Per-invitation ownership** (`preexisting_auth_user` + the confirmed
   check in `core.accept_invitation`): when the invited address already
   had a Supabase user at creation, acceptance additionally requires that
   account's `email_confirmed_at`. Accounts provisioned by the invite
   itself postdate it and skip the check (this keeps local development
   without a mailer working).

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

The engine role has no grants on `auth.*`, so directory reads and session
management go through helpers that scope themselves:

- `core.list_tenant_users()` — directory rows for the caller's tenant
  (`app.tenant_id`), with email and `last_sign_in_at` from `auth.users`.
- `core.find_auth_user_id_by_email(text)` — resolve an auth id by email.
- `core.list_user_sessions(uuid)` — active rows from `auth.sessions`
  (the Admin API cannot list them in GoTrue v2.188).
- `core.revoke_user_sessions(uuid)` — delete sessions (refresh tokens
  cascade) plus orphan refresh rows; returns the revoked count. Short JWTs
  stay valid until expiry but fail the per-request check immediately.
- `core.accept_invitation(uuid, uuid, text)` — validates status, expiry,
  and email match, then creates the user row, reactivates the membership,
  grants roles/profiles (missing roles are skipped; zero effective grants
  fail the accept), and marks the invitation accepted. Sets its own tenant
  context so forced RLS and the audit trigger attribute correctly.
- `core.my_pending_invitations(text)` — pending rows for one email,
  whatever tenant the caller belongs to.

The SQL-bodied helpers are written in plpgsql on purpose: SQL-language
bodies are validated at creation and would hard-fail installation on
databases with a minimal Auth schema (the previous-release upgrade flow
installs onto a shimmed `auth.users`).

## Guardrails

- `core.protect_last_active_administrator` — deactivating the last active
  holder of an admin role (`Administrator`, `Tenant Admin`) fails.
- `core.protect_last_administrator` (#92, extended) — removing the last
  grant of either admin lane fails the same way. Only the engine role is
  bound; owner writes bypass.
- Invitation creation is capped at 20 per tenant per rolling hour (429
  beyond) so the endpoint cannot be used as a mail cannon.

## Auth Admin API (`erp_api/supabase_admin.py`)

One shared httpx client (service key never logged): `invite_user`
(`POST /auth/v1/invite`, falls back to provision-only `POST
/admin/users` when mail delivery fails, e.g. no local SMTP),
`create_user`, `get_user`, `delete_user`, `send_recovery_email` (public
`/recover`, for force-reset). Tests inject a fake via `set_admin_client`;
`platform.py` reuses the same client (its `set_auth_user_creator` seam is
unchanged).

`force-password-reset` and global sign-out need no service key for the
caller's own token (`POST /auth/v1/logout?scope=global` with the bearer
token); admin sign-out of another user goes through
`core.revoke_user_sessions`.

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
