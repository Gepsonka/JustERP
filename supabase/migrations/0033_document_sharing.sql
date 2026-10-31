-- Document sharing (issue #92, slice 1): one row grants a user (or every
-- tenant member, when shared_with_user_id is null) access to a single
-- document outside their roles. Read is implied; write/submit/share are
-- flags. Rows are tenant-scoped, engine-only, and audited.

create table core.doc_share (
  id uuid constraint pk_doc_share primary key default gen_random_uuid(),
  tenant_id uuid not null constraint fk_doc_share_tenant_id
    references core.tenant (id) on delete cascade,
  entity_key text not null,
  document_id uuid not null,
  shared_with_user_id uuid null constraint fk_doc_share_user_id
    references core."user" (id) on delete cascade,
  can_write boolean not null default false,
  can_submit boolean not null default false,
  can_share boolean not null default false,
  created_by uuid null constraint fk_doc_share_created_by
    references core."user" (id) on delete set null,
  created_at timestamptz not null default now(),
  constraint uq_doc_share_user unique nulls not distinct
    (tenant_id, entity_key, document_id, shared_with_user_id)
);

create index ix_doc_share_lookup on core.doc_share (tenant_id, entity_key, shared_with_user_id);

-- The shared-with user (and the creator) must belong to the sharing tenant.
create or replace function core.check_doc_share_tenant()
returns trigger
language plpgsql set search_path = '' as $$
declare
  v_user_tenant uuid;
begin
  if NEW.shared_with_user_id is not null then
    select active_tenant_id into v_user_tenant
    from core."user" where id = NEW.shared_with_user_id;
    if v_user_tenant is null or v_user_tenant <> NEW.tenant_id then
      raise exception 'doc_share recipient % is not a member of tenant %',
        NEW.shared_with_user_id, NEW.tenant_id
        using errcode = 'check_violation';
    end if;
  end if;
  if NEW.created_by is not null then
    select active_tenant_id into v_user_tenant
    from core."user" where id = NEW.created_by;
    if v_user_tenant is null or v_user_tenant <> NEW.tenant_id then
      raise exception 'doc_share creator % is not a member of tenant %',
        NEW.created_by, NEW.tenant_id
        using errcode = 'check_violation';
    end if;
  end if;
  return NEW;
end $$;

create trigger trg_doc_share_before_check_tenant
  before insert or update on core.doc_share
  for each row execute function core.check_doc_share_tenant();

-- ---------------------------------------------------------------------------
-- RLS (forced, tenant-scoped, engine-only) + audit.
-- ---------------------------------------------------------------------------
alter table core.doc_share enable row level security;
alter table core.doc_share force row level security;

drop policy if exists tenant_isolation on core.doc_share;
create policy tenant_isolation on core.doc_share
  for all to erp_engine
  using (tenant_id = current_setting('app.tenant_id', true)::uuid)
  with check (tenant_id = current_setting('app.tenant_id', true)::uuid);

grant select, insert, update, delete on core.doc_share to erp_engine;
revoke all on core.doc_share from public, anon, authenticated;
revoke all on function core.check_doc_share_tenant() from public, anon, authenticated;

drop trigger if exists audit_change on core.doc_share;
create trigger audit_change
  after insert or update or delete on core.doc_share
  for each row execute function audit.log_change();
