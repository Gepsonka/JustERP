-- Orphan flags for tenant customizations (ARCHITECTURE.md §8, issue #16).
-- Forward-only (never edit 0001–0021).
--
-- When a module upgrade removes or renames a target (entity, field, view)
-- that a tenant customization points at, the customization becomes an
-- orphan: it stays stored, is skipped by the compiler with a recorded
-- warning (never a crash, never silently applied to something else), and
-- is flagged here so ``erp metadata orphans`` and the custom-fields API
-- can list it for an admin to fix or delete. If a later upgrade restores
-- the target, the upgrade hook clears the flag and the customization
-- applies again.
set lock_timeout = '5s';

alter table meta.customization
  add column if not exists is_orphaned boolean not null default false,
  add column if not exists orphan_reason text,
  add column if not exists orphaned_at timestamptz;

create index if not exists ix_customization_orphaned
  on meta.customization (tenant_id, is_orphaned) where is_orphaned;

comment on column meta.customization.is_orphaned is
  'True when the target (entity, field, view) no longer exists: the compiler skips the row with a warning until the target is restored or the row is deleted.';
comment on column meta.customization.orphan_reason is
  'Human-readable reason set when is_orphaned flips true, cleared when it flips back.';
comment on column meta.customization.orphaned_at is
  'When the row was last flagged orphaned; null when the row is live.';

-- Backfill: flag rows whose field or view target is already gone. Entity
-- targets are matched by the same longest-prefix rule as the
-- meta_changed trigger in 0021 (a view target starts with its entity key).
-- Permission/record/naming rows are entity-scoped only and die with the
-- entity, which the upgrade hook handles per tenant going forward.
update meta.customization c
   set is_orphaned = true,
       orphan_reason = 'field ' || (c.payload->>'field') || ' no longer exists on ' || c.target,
       orphaned_at = coalesce(c.orphaned_at, now()),
       updated_at = now()
  from meta.entity e
 where c.kind = 'property_override'
   and (c.payload->>'field') is not null
   and (e.key = c.target or c.target like e.key || '.%')
   and e.is_active
   and not exists (
     select 1 from meta.field f
      where f.entity_key = e.key
        and f.fieldname = c.payload->>'field'
        and f.is_active
   )
   and not c.is_orphaned;

update meta.customization c
   set is_orphaned = true,
       orphan_reason = 'view ' || c.target || ' no longer exists',
       orphaned_at = coalesce(c.orphaned_at, now()),
       updated_at = now()
 where c.kind = 'view_patch'
   and not exists (
     select 1 from meta.view v where v.key = c.target and v.is_active
   )
   and not exists (
     select 1 from meta.view v
      where v.key = (c.payload->>'target') and v.is_active
   )
   and not c.is_orphaned;

-- Entity targets that are gone entirely: every kind on them is orphaned.
-- (Rows for kinds without an entity-shaped target do not exist yet; when
-- writers for theme/report/automation arrive, they must use the entity key
-- as target or extend this rule.)
update meta.customization c
   set is_orphaned = true,
       orphan_reason = 'entity ' || c.target || ' no longer exists',
       orphaned_at = coalesce(c.orphaned_at, now()),
       updated_at = now()
 where not exists (
     select 1 from meta.entity e
      where e.is_active
        and (e.key = c.target or c.target like e.key || '.%')
   )
   and not c.is_orphaned;

-- RLS is unchanged: no policy or grant statements here. The table keeps
-- its forced tenant_isolation policy and engine-only grants from 0006.
