-- Tenant membership listing for the switcher (issue #146).
-- This file used to add self-read policies on `core.user_role` and
-- `core.tenant` for `GET /api/v1/session/tenants`. The policies were
-- removed with row-level security (issue #343): the engine now scopes every
-- query itself, and that endpoint filters by the caller's own memberships.
-- The file is kept so migration numbering stays stable.
set lock_timeout = '5s';
