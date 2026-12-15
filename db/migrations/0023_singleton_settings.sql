-- Singleton settings entities (issue #37, ARCHITECTURE.md §20).
-- Forward-only (never edit 0001–0022).
--
-- A singleton entity keeps exactly one document per tenant. Enforcement
-- has two halves: ``meta.entity.is_singleton`` records the declaration
-- (set by metadata sync from ``singleton: true`` in the entity YAML), and
-- ``core.make_singleton(schema, table)`` adds the unique index on
-- ``(tenant_id)`` that the settings API's ``INSERT ... ON CONFLICT DO
-- NOTHING`` relies on for idempotent concurrent first reads. Module
-- migrations call the helper right after ``core.create_entity_table``;
-- grants are unchanged (the helper creates an index only).
set lock_timeout = '5s';

alter table meta.entity
  add column if not exists is_singleton boolean not null default false;

comment on column meta.entity.is_singleton is
  'True when the entity keeps exactly one document per tenant (settings singleton, issue #37):'
  ' enforced by a unique index on (tenant_id) from core.make_singleton,'
  ' served through /api/v1/settings/{entity} instead of the generic resource routes.';

create or replace function core.make_singleton(p_schema text, p_table text)
returns void
language plpgsql
as $$
begin
  execute format('create unique index if not exists %I on %I.%I (tenant_id)',
                 'ux_' || p_table || '_singleton_tenant', p_schema, p_table);
end;
$$;

comment on function core.make_singleton(text, text) is
  'Enforce the singleton contract for one entity table (issue #37): a unique index on'
  ' (tenant_id) so each tenant holds exactly one live document. Called by module'
  ' migrations after core.create_entity_table; idempotent via IF NOT EXISTS.';
