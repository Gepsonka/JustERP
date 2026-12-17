-- Brand asset identity and metadata columns (issue #109).
--
-- 0060 created `core.tenant_asset` without a primary key, and auditing the
-- row whole would turn a 256 KiB logo into ~512 KiB of hex in every audit
-- row. This follow-up adds `id` (PK), `byte_size` and `sha256` (computed at
-- write time by the API, so no pgcrypto call is needed in hot paths). The
-- engine's kernel audit hook (erp_core.kernel.audit, issue #357) redacts
-- the `data` key, so the audit row keeps media type, size, hash and scope
-- but never the bytes.
-- Forward-only; `if not exists` guards keep it re-runnable.
set lock_timeout = '5s';

alter table core.tenant_asset add column if not exists id uuid not null default core.uuid_v7();

do $$
begin
  if not exists (select 1 from pg_constraint where conname = 'pk_tenant_asset') then
    alter table core.tenant_asset add constraint pk_tenant_asset primary key (id);
  end if;
end $$;

alter table core.tenant_asset
  add column if not exists byte_size integer not null default 0;
alter table core.tenant_asset
  add column if not exists sha256 text not null default '';

-- Backfill from the stored bytes (empty on a fresh install).
update core.tenant_asset
  set byte_size = length(data),
      sha256 = encode(extensions.digest(data, 'sha256'), 'hex')
  where byte_size = 0;

do $$
begin
  if not exists (select 1 from pg_constraint where conname = 'ck_tenant_asset_size') then
    alter table core.tenant_asset
      add constraint ck_tenant_asset_size check (byte_size > 0 and byte_size <= 262144);
  end if;
  if not exists (select 1 from pg_constraint where conname = 'ck_tenant_asset_sha256') then
    alter table core.tenant_asset
      add constraint ck_tenant_asset_sha256 check (sha256 ~ '^[0-9a-f]{64}$');
  end if;
end $$;

-- Manual rollback: drop the added columns and the primary key.
