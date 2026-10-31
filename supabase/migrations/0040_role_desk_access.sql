-- Desk access flag on roles (issue #92, slice 2: admin UIs).
--
-- The Role editor needs a per-role "desk access" switch: roles without it
-- (portal-style roles) never open the desk UI, even when they hold rights
-- on an entity. Defaults to true so every existing and seeded role keeps
-- its behavior; the access endpoints validate the flag the same way the
-- engine will enforce it (a later user-types slice wires enforcement and
-- the All/Guest roles). Additive only: one column, no backfill beyond the
-- default, no trigger changes (the 0019 audit trigger on core.role covers
-- the new column like any other update).
set lock_timeout = '5s';

alter table core.role
  add column desk_access boolean not null default true;
