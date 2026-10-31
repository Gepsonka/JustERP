-- Idempotency keys for POST endpoints (issue #104, slice 1).
--
-- ``POST`` create/bulk/action/comment endpoints accept an ``Idempotency-Key``
-- header so retried requests (timeouts, restarts) never double-apply. One row
-- per ``(tenant_id, user_id, key)`` holds the request fingerprint
-- (``sha256(method, path, body)``) plus the stored success response; a replay
-- with the same fingerprint returns the original status/body with an
-- ``Idempotent-Replay: true`` header, a reused key with a different body is
-- rejected (422), and a concurrent duplicate waits on the row lock, then
-- replays (or 409s when the first request is still visibly in flight).
--
-- Retention is 7 days (``expires_at``): expired rows are treated as absent
-- and replaced, and a periodic cleanup deletes them. Only 2xx responses are
-- stored — a 4xx/5xx rolls the claim back with the request transaction, so
-- the client can fix the body and retry the same key. Additive only: no
-- existing object is touched. No audit trigger by design: keys are
-- request-scoped cache rows, and auditing every retry would flood the log.

create table core.idempotency_key (
  tenant_id uuid not null constraint fk_idempotency_tenant_id
    references core.tenant (id) on delete cascade,
  user_id uuid not null constraint fk_idempotency_user_id
    references core."user" (id) on delete cascade,
  key text not null,
  fingerprint text not null,
  status_code integer null,
  response_body jsonb null,
  created_at timestamptz not null default now(),
  expires_at timestamptz not null default now() + interval '7 days',
  constraint pk_idempotency_key primary key (tenant_id, user_id, key),
  constraint ck_idempotency_key_nonblank check (key <> ''),
  constraint ck_idempotency_response_complete check (
    (status_code is null and response_body is null)
    or (status_code is not null and response_body is not null)
  )
);

create index ix_idempotency_expiry on core.idempotency_key (expires_at);

-- ---------------------------------------------------------------------------
-- RLS (forced, tenant-scoped, engine-only). Keys are additionally scoped to
-- the user in the primary key; the API always reads with
-- (tenant_id, user_id, key) so one user's key never replays another's.
-- ---------------------------------------------------------------------------
alter table core.idempotency_key enable row level security;
alter table core.idempotency_key force row level security;

drop policy if exists tenant_isolation on core.idempotency_key;
create policy tenant_isolation on core.idempotency_key
  for all to erp_engine
  using (tenant_id = current_setting('app.tenant_id', true)::uuid)
  with check (tenant_id = current_setting('app.tenant_id', true)::uuid);

grant select, insert, update, delete on core.idempotency_key to erp_engine;
revoke all on core.idempotency_key from public, anon, authenticated;
