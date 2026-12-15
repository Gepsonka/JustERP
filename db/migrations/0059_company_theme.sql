-- Company theme overrides (issue #109, ``ARCHITECTURE.md`` §8, §17.7).
--
-- A tenant holds one theme row (``target = 'theme'``, ``kind = 'theme'``,
-- backed by ``uq_customization_theme_per_tenant``); a company inside a
-- multi-company tenant may layer its own brand on top with
-- ``target = 'theme/company/<company uuid>'``. The partial unique index
-- below backs the company ``PUT`` upsert the same way, so two concurrent
-- writes cannot fork a company's row. Additive only: no existing object
-- is touched. Tenant isolation still comes from the engine scoping
-- ``meta.customization`` by tenant_id plus the API's live-company-in-tenant check;
-- any tenant member may read any company's theme (writes need Tenant
-- Admin), which is intended: a company's brand is tenant-internal.

create unique index if not exists uq_customization_theme_company
  on meta.customization (tenant_id, target)
  where kind = 'theme' and target like 'theme/company/%';
