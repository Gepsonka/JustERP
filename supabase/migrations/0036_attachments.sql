-- Attachments on RustFS/S3 (issue #34, ARCHITECTURE.md §20).
-- Forward-only (never edit 0001–0026).
--
-- ``core.attachment`` holds one row per file linked to a document. It is
-- tenant-scoped with forced RLS and engine-only: no client role (``anon``,
-- ``authenticated``) holds any grant, so every read and write goes through
-- the engine, which enforces the parent document's permission bundle on
-- every call (§15.4). The storage key is tenant-namespaced with a
-- server-generated component (see ``erp_core.storage.attachment_key``);
-- the API never returns it, only short-lived presigned URLs.
--
-- Lifecycle (``status``): ``pending`` rows are created by the upload
-- request and flipped to ``attached`` by finalize once the object is
-- verified in storage; ``deleted`` rows are soft deletes hard-purged by
-- the ``core.attachment_cleanup`` worker job after a retention window,
-- together with pending uploads that were never finalized and rows whose
-- parent document is gone.
set lock_timeout = '5s';

create table if not exists core.attachment (
  id uuid primary key default core.uuid_v7(),
  tenant_id uuid not null,
  parent_entity text not null,
  -- NULL while the document is being created: the client uploads first
  -- and the document write claims the rows (same transaction). Unclaimed
  -- rows are purged by the cleanup job after the pending TTL.
  parent_id uuid,
  field_name text,
  storage_key text not null,
  filename text not null,
  content_type text not null,
  size_bytes bigint not null check (size_bytes >= 0),
  checksum_sha256 text,
  status text not null default 'pending'
    check (status in ('pending', 'attached', 'deleted')),
  uploaded_by uuid,
  created_at timestamptz not null default now(),
  attached_at timestamptz,
  deleted_at timestamptz
);

comment on table core.attachment is
  'One row per file attached to a document (issue #34): tenant-scoped,'
  ' engine-only, permission checks inherited from the parent document.';
comment on column core.attachment.field_name is
  'Attachment/image field name, NULL for plain section attachments.';
comment on column core.attachment.storage_key is
  'Tenant-namespaced S3 key with a server-generated component; never returned by the API.';
comment on column core.attachment.filename is
  'Original filename sanitized for display and Content-Disposition.';
comment on column core.attachment.checksum_sha256 is
  'SHA-256 of the stored object, verified at finalize.';

alter table core.attachment enable row level security;
alter table core.attachment force row level security;
drop policy if exists tenant_isolation on core.attachment;
create policy tenant_isolation on core.attachment
  using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
  with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);

-- Single data path (§6.4): only the engine touches the table, including
-- the cleanup job, which runs on an engine-role connection.
grant usage on schema core to erp_engine;
grant select, insert, update, delete on core.attachment to erp_engine;
revoke all on core.attachment from public, anon, authenticated;

create index if not exists ix_attachment_tenant_id
  on core.attachment (tenant_id);
create index if not exists ix_attachment_parent
  on core.attachment (tenant_id, parent_entity, parent_id)
  where status = 'attached';
create index if not exists ix_attachment_sweep
  on core.attachment (status, created_at);
create unique index if not exists uq_attachment_storage_key
  on core.attachment (storage_key);
