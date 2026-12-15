-- Tenant theme (issue #109): one theme row per tenant.
--
-- The theme API stores a single ``meta.customization`` row per tenant
-- (``target = 'theme'``, ``kind = 'theme'``); the partial unique index
-- below backs the ``PUT`` upsert so two concurrent writes cannot fork the
-- row. Additive only: no existing object is touched.

create unique index if not exists uq_customization_theme_per_tenant
  on meta.customization (tenant_id)
  where target = 'theme' and kind = 'theme';
